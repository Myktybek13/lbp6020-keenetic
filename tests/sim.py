"""CAPT 3.0 LBP6020 simulator on a unix socket. Decodes printed pages back to bitmaps.
Protocol checks follow the driver project's own mock. Usage: Sim(path, **faults)."""
import os, socket, struct, threading, time

class Bits:
    def __init__(s, d, pos): s.d = d; s.p = pos * 8
    def get(s, n):
        v = 0
        for _ in range(n):
            v = v << 1 | ((s.d[s.p >> 3] ^ 0x43) >> (7 - (s.p & 7)) & 1); s.p += 1
        return v

def unpack_band(d, pos, line):
    """Hi-SCoA band -> (bytes, next position)"""
    b = Bits(d, pos); out = bytearray(); mru = []
    org = [line, 0, line - 7, 1, 0, 4]; ext = 0
    while True:
        n = 0
        while n < 6 and b.get(1): n += 1
        if n == 0: cmd = 0
        elif n == 1:                                  # 10xxxx: recent byte
            i = 15 - b.get(4); c = mru.pop(i); mru.insert(0, c); out.append(c); continue
        elif n == 2:
            if b.get(1):                              # 1101 + byte
                c = b.get(8); mru.insert(0, c); del mru[16:]; out.append(c); continue
            cmd = 2
        elif n in (3, 4, 5): cmd = n
        else:                                         # 111111 xx
            k = b.get(2)
            if k == 1: mru.insert(0, 0); del mru[16:]; out.append(0); continue
            if k == 0:
                nb = b.get(2); ext = ((1 << nb) | (~b.get(nb) & ((1 << nb) - 1))) * 128; continue
            assert k == 2, "bad code"
            b.get(2); p = b.p; return bytes(out), (p + (32 - (p - pos * 8) % 32)) // 8
        if b.get(1) == 0:                             # 00 -> 1 , 0 then second bit
            ln = 1 if b.get(1) == 0 else (3 if b.get(1) == 0 else 2)
        else:
            nb = 1
            while nb < 6 and b.get(1): nb += 1
            ln = 0 if nb == 6 else (1 << (nb + 1)) | (~b.get(nb + 1) & ((1 << (nb + 1)) - 1))
        ln += ext; ext = 0; o = org[cmd]; s = len(out) - o; assert o and s >= 0
        while ln > 0:
            c = out[s:s + min(ln, o)]; out += c; s += len(c); ln -= len(c)
        if cmd == 2: org[2], org[0] = org[0], org[2]
        if cmd == 5: org[5], org[3] = org[3], org[5]

class Sim:
    def __init__(s, path, **f):
        s.path = path; s.f = f; s.raw = []; s.cache = []; s.streamed = 0; s.errors = []; s.log = []; s.cmds = []
        s.sleeping = f.get("sleeping", True); s.offline = True; s.notready = 2; s.wake = 0
        s.eng = f.get("eng", 0); s.paper = f.get("paper", True); s.rejected = False
        s.dec = 5; s.prn = 1; s.out = 0; s.done = 0; s.reserved = 0; s.next = 1; s.open = set(); s.slots = 15
        # failed pickups: misfeed = pages fail this many times in a row; misfeed_page = which page
        # As on the real LBP6020, "no paper" stays latched (reloading does not help) until
        # ClearMisPrint, then the signal returns after signal_delay seconds.
        s.misfeed = f.get("misfeed", 0); s.latch = 0; s.fires = 0
        # q = pages in printer memory: [number, header, data, all data received]; upto = StartPrint number
        # print_time = seconds per sheet; until then the page stays in the printer memory
        s.print_time = f.get("print_time", 0); s.began = 0
        s.q = []; s.rx = 5; s.upto = 0; s.maxq = 0
        s.sessions = 0; s.active = 0; s.stop = False
        if path.startswith("tcp:"):
            s.l = socket.socket(); s.l.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.l.bind(("127.0.0.1", int(path[4:])))
        else:
            if os.path.exists(path): os.unlink(path)
            s.l = socket.socket(socket.AF_UNIX); s.l.bind(path)
        s.l.listen(4)
        threading.Thread(target=s.serve, daemon=True).start()
    def power_off(s):
        os.path.exists(s.path) and os.unlink(s.path); s.l.close(); s.stop = True
        try: s.c.shutdown(socket.SHUT_RDWR)
        except Exception: pass
    def serve(s):
        while not s.stop:
            try: c, _ = s.l.accept()
            except OSError: return
            s.sessions += 1; s.c = c
            if s.active: s.errors.append("two sessions at once")
            s.active += 1
            try: s.session(c)
            except (ConnectionError, OSError): pass
            except Exception as e: s.errors.append(repr(e))
            s.active -= 1; c.close()
    def rd(s, n):
        b = b""
        while len(b) < n:
            d = s.c.recv(n - len(b))
            if not d: raise ConnectionError
            b += d
        return b
    def finish(s, pg): s.raw.append(pg); s.log.append((time.time(), "page"))
    @property
    def pages(s):
        while len(s.cache) < len(s.raw):
            d0, data = s.raw[len(s.cache)]; line, h = struct.unpack_from("<HH", d0, 26); pos = 0; img = b""
            while pos < len(data) and len(img) < line * h:
                b, pos = unpack_band(data, pos, line); img += b
            if len(img) != line * h: s.errors.append(f"short page {len(img)}")
            s.cache.append((d0, img))
        return s.cache
    def session(s, c):
        def reply(cmd, p=b"\0\0"): c.sendall(struct.pack("<HH", cmd, 4 + len(p)) + p)
        while True:
            cmd, ln = struct.unpack("<HH", s.rd(4)); body = s.rd(ln - 4) if ln > 4 else b""; s.cmds.append(cmd)
            need = cmd not in (0xA1A1, 0xA0A8, 0xA0A1, 0xA2A0)
            if cmd == 0xE0A0: s.errors.append("E0A0 is not supported by the LBP6020")
            if need and not s.reserved: s.errors.append(f"unreserved {cmd:04x}")
            if cmd == 0xA1A1: reply(cmd, bytes([0, 0xB, 0xBD, 9, 1, 1, 0xF0, 0xFF, 0x40, 0, 0, 0]))
            elif cmd == 0xA0A8:
                if s.wake:
                    s.wake -= 1
                    if not s.wake: s.sleeping = False
                hw = s.eng != 0; nr = s.sleeping or s.notready > 0 or hw
                if s.notready > 0 and not s.sleeping: s.notready -= 1
                # the next page is decoded only once the current one is being printed
                if s.q and s.q[0][0] > s.dec: s.dec = s.q[0][0]
                if len(s.q) > 1 and s.q[0][0] <= s.upto and s.began and time.time() - s.began > s.print_time / 2: s.dec = max(s.dec, s.q[1][0])
                if s.q and s.q[0][0] <= s.upto and not s.began: s.began = time.time()
                if s.q and s.q[0][0] <= s.upto and not s.q[0][3] and not hw: s.slots = 15  # printing while data still arrives
                if s.q and s.q[0][0] <= s.upto and s.q[0][3] and not hw and time.time() - s.began >= s.print_time:
                    s.began = 0
                    bad = s.misfeed > 0 and len(s.raw) + 1 >= s.f.get("misfeed_page", 1)
                    if s.paper and not bad:
                        pg = s.q.pop(0); s.prn = s.out = s.done = pg[0]; s.dec = max(s.dec, pg[0]); s.finish((pg[1], pg[2]))
                    else: s.latch = float("inf"); s.misfeed -= bad; s.rejected = True; s.q = []; s.upto = 0; s.offline = True  # drops waiting pages (assumption)
                    s.slots = 15
                x = bytearray(88)
                x[0] = (0 if s.reserved else 1) | (2 if nr else 0) | (0x10 if s.offline or hw else 0) | 0x20
                x[1] = 0xBC; x[4] = s.slots; x[9] = 0x40 if s.rejected else 0; x[10] = 0x80 if s.paper and time.time() >= s.latch else 0
                s.fault_layout(x)
                struct.pack_into("<H", x, 12, s.eng | (0x8000 if s.sleeping else 0))
                struct.pack_into("<HHHH", x, 14, s.dec, s.prn, s.out, s.done)
                struct.pack_into("<H", x, 34, s.rx); struct.pack_into("<H", x, 28, s.reserved or (min(s.open) if s.open else 0)); reply(cmd, bytes(x))
            elif cmd == 0xA0A1: reply(cmd, bytes(8))
            elif cmd == 0xA2A0:
                j = struct.unpack_from("<H", body)[0]
                if j == 0 and len(s.open) < 7: j = s.next; s.next += 1; s.open.add(j); ok = True
                else: ok = j in s.open
                if ok: s.reserved = j
                reply(cmd, struct.pack("<HH", 0 if ok else 0x85, j if ok else 0))
            elif cmd == 0xE0BA:
                if s.sleeping: s.wake = 2; s.notready = 1
                reply(cmd)
            elif cmd == 0xE0A4: s.notready = 2; s.slots = 15; s.q = []; s.upto = 0; s.began = 0; reply(cmd)
            elif cmd == 0xE1A1:
                if body[16] in (3, 4, 5): s.open.discard(struct.unpack_from("<H", body, 18)[0]); s.log.append((time.time(), f"close{body[16]}"))
                reply(cmd)
            elif cmd == 0xE0A3: s.latch = time.time() + s.f.get("signal_delay", 2) if s.rejected else s.latch; s.rejected = False; reply(cmd)
            elif cmd == 0xE0A9: s.reserved = 0; reply(cmd)
            elif cmd == 0xE0A6: s.offline = True; reply(cmd)
            elif cmd == 0xE0A5:
                if s.sleeping: s.errors.append("GoOnline asleep")
                if not s.eng: s.offline = False
                s.dec = s.prn = s.out = s.done = s.rx = struct.unpack_from("<H", body, 4)[0]; reply(cmd)
            elif cmd == 0xD0A9:
                if s.sleeping or s.offline or s.eng: s.errors.append("page data while not ready")
                p = 0
                while p < len(body):
                    sc, sl = struct.unpack_from("<HH", body, p)
                    if sc == 0xD0A0: s.rx += 1; s.q.append([s.rx, body[p + 4:p + sl], bytearray(), False]); s.maxq = max(s.maxq, len(s.q))
                    p += sl
            elif cmd == 0xC0A0:
                if s.slots <= 0: s.errors.append("buffer overrun")
                s.slots -= 1; s.q[-1][2].extend(body) if s.q else None
                if s.f.get("off_mid_page") and not s.f.get("_off") : s.f["_off"] = 1; threading.Thread(target=s.power_off).start()
            elif cmd == 0xC0A4:
                if s.q: s.q[-1][3] = True
            elif cmd == 0xE0A7: s.upto = struct.unpack_from("<H", body)[0]; s.fires += 1; s.early = getattr(s, "early", 0) + (s.upto > s.dec); s.streamed += bool(s.q) and not s.q[-1][3]; reply(cmd)
            else: reply(cmd)
    def fault_layout(s, x): pass
