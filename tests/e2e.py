"""End-to-end tests: IPP client -> ippeveprinter -> captprint -> rastertocapt -> simulator."""
import os, re, signal, socket, subprocess, sys, tempfile, time
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, R + "/tests")
import mk, sim
W, H = 4960, 7016; O = os.environ.get("LBP_OUT", R + "/build/out-host"); TOOL = R + "/build/cups-host/tools/ipptool-static"
EXP = [bytes(int(f"{b:08b}"[i] * 2 + f"{b:08b}"[i + 1] * 2 + f"{b:08b}"[i + 2] * 2 + f"{b:08b}"[i + 3] * 2, 2) for i in (0, 4)) for b in range(256)]
def expected(rows):
    o = bytearray(); t = bytes.maketrans(b"\x00\xff", b"10")
    for y in range(6778):
        v = int(rows[y + 118][118:4842].translate(t) + b"0" * 12, 2).to_bytes(592, "big")
        o += b"".join(EXP[b] for b in v)
    return bytes(o)
def expected400(rows):
    """1 bit per dot, 600x400: of every three source lines the last two are merged, darker wins"""
    o = bytearray(); t = bytes.maketrans(b"\x00\xff", b"10")
    for y in range(4520):
        k = 117 + y // 2 * 3; r = rows[k]
        if y & 1: r = bytes(map(min, rows[k + 1], rows[k + 2])) if rows[k + 1] != rows[k + 2] else rows[k + 1]
        o += int(r[118:4842].translate(t) + b"0" * 12, 2).to_bytes(592, "big")
    return bytes(o)
def same(page, rows):
    d0, img = page; fast = d0[13] == 0x81; e = (expected400 if fast else expected)(rows)
    if img == e: return "exact"
    if fast: return f"DIFF fast page, {sum(img[i:i + 592] != e[i:i + 592] for i in range(0, len(e), 592))} lines, {len(img)} of {len(e)} bytes"
    L = 1184; bad = [y for y in range(6778) if img[y * L:y * L + L] != e[y * L:y * L + L]]
    return f"DIFF {len(bad)} lines, first {bad[:5]}"
class Srv:
    def __init__(s, port, d, **f):
        s.d = d; s.port = port; s.sock = d + "/p"; s.sim = sim.Sim(s.sock, **f); os.mkdir(d + "/spool")
        env = dict(os.environ, CAPT_DEVICE=s.sock, CAPT_DRIVER=O + "/rastertocapt")
        s.log = open(d + "/log", "w+")
        s.p = subprocess.Popen([O + "/ippeveprinter", "-vv", "-p", str(port), "-d", d + "/spool", "-D", "file:///dev/null", "-c", O + "/captprint", "-a", R + "/etc/lbp6020.conf", "Test"], env=env, stderr=s.log, stdout=s.log)
        for _ in range(100):  # wait until the server answers
            time.sleep(.1)
            try: socket.create_connection(("127.0.0.1", port), 1).close(); break
            except OSError: pass
    def ipp(s, body, *a):
        t = tempfile.NamedTemporaryFile("w", suffix=".test", dir=s.d, delete=False)
        t.write("{\nGROUP operation-attributes-tag\nATTR charset attributes-charset utf-8\nATTR naturalLanguage attributes-natural-language en\nATTR uri printer-uri $uri\n" + body + "\n}\n"); t.close()
        r = subprocess.run([TOOL, "-tv", *a, f"ipp://127.0.0.1:{s.port}/ipp/print", t.name], capture_output=True, text=True, timeout=50); return r.stdout
    def send(s, f, fmt="image/urf", user="u", copies=1):
        o = s.ipp(f'OPERATION Print-Job\nATTR name requesting-user-name {user}\nATTR mimeMediaType document-format {fmt}\nGROUP job-attributes-tag\nATTR integer copies {copies}\nFILE {f}')
        m = re.search(r"job-id \(integer\) = (\d+)", o); assert m, o[-600:]; return int(m[1])
    def job(s, i):
        o = s.ipp(f"OPERATION Get-Job-Attributes\nATTR integer job-id {i}"); m = re.search(r"job-state \(enum\) = (\S+)", o); return m[1] if m else o[-300:]
    def reasons(s): return re.search(r"printer-state-reasons \(.*?\) = (\S+)", s.ipp("OPERATION Get-Printer-Attributes"))[1]
    def cancel(s, i): return "successful" in s.ipp(f"OPERATION Cancel-Job\nATTR integer job-id {i}\nATTR name requesting-user-name u")
    def wait(s, i, t=45, states=("completed", "canceled", "aborted")):
        e = time.time() + t
        while time.time() < e:
            st = s.job(i)
            if st in states: return st
            time.sleep(.3)
        return "TIMEOUT " + st
    def until(s, f, t=45):
        e = time.time() + t
        while time.time() < e:
            v = f()
            if v: return v
            time.sleep(.3)
        return False
def put(d, n, b): open(d + "/" + n, "wb").write(b); return d + "/" + n
def main(name, port, d):
    A, B = mk.pattern(W, H, 1), mk.pattern(W, H, 2); ck = []
    def ok(c, what): ck.append((bool(c), what))
    if name == "basic":
        s = Srv(port, d); a = put(d, "a.urf", mk.urf([A, B], W, H)); b = put(d, "b.pwg", mk.pwg([B], W, H))
        i = s.send(a); j = s.send(b, "image/pwg-raster"); ok(s.job(j) in ("pending", "processing"), "second job queued, not refused")
        ok(s.wait(i) == "completed", "urf 2 pages"); ok(s.wait(j) == "completed", "pwg job"); P = s.sim.pages
        ok(len(P) == 3, f"3 pages: {len(P)}"); [ok(same(p, r) == "exact", f"page {n}: {same(p, r)}") for n, (p, r) in enumerate(zip(P, (A, B, B)))]
        import struct; ok(struct.unpack_from("<HHHHHH", P[0][0], 22) == (118, 78, 592, 4520, 4960, 4676), "fast page geometry as in Canon"); ok(struct.unpack_from("<HHHHHH", P[2][0], 22) == (118, 118, 1184, 6778, 4960, 7014), "single page geometry"); ok(not os.listdir(d + "/spool"), "spool emptied")
    if name == "copies":
        s = Srv(port, d, sleeping=False); i = s.send(put(d, "a.urf", mk.urf([A, B], W, H)), copies=2); ok(s.wait(i) == "completed", "done")
        ok([same(p, r) for p, r in zip(s.sim.pages, (A, B, A, B))] == ["exact"] * 4, "order A B A B")
    if name == "cancel":
        s = Srv(port, d, paper=False); f = put(d, "a.urf", mk.urf([A], W, H)); i = s.send(f); j = s.send(f); k = s.send(put(d, "b.urf", mk.urf([B], W, H)))
        ok(s.until(lambda: "media-empty" in s.reasons()), "media-empty shown"); ok(s.cancel(j) and s.job(j) == "canceled", "cancel waiting job"); ok(s.cancel(i), "cancel accepted")
        ok(s.wait(i) == "canceled", "cancel printing job"); s.sim.paper = True; ok(s.wait(k) == "completed", "next job prints"); ok(len(s.sim.pages) == 1 and same(s.sim.pages[0], B) == "exact", "only third job printed")
    if name == "paper":
        s = Srv(port, d, paper=False); i = s.send(put(d, "a.urf", mk.urf([A], W, H))); ok(s.until(lambda: "media-empty" in s.reasons()), "media-empty shown"); s.sim.paper = True
        ok(s.wait(i) == "completed", "resumes after refill"); ok(len(s.sim.pages) == 1 and same(s.sim.pages[0], A) == "exact", "one exact page"); ok(s.reasons() == "none", "reason cleared")
    if name in ("misfeed", "misfeed5"):
        n = 5 if name == "misfeed5" else 2; s = Srv(port, d, misfeed=n, misfeed_page=2 if n == 2 else 1, signal_delay=1 if n == 5 else 10); seen = set(); i = s.send(put(d, "a.urf", mk.urf([A, B], W, H)))
        ok(s.until(lambda: seen.add(s.reasons()) or s.job(i) == "completed", 60), "prints without the user"); ok(not any("media-empty" in r for r in seen), f"no false media-empty: {seen}")
        ok([same(p, r) for p, r in zip(s.sim.pages, (A, B))] == ["exact"] * 2 and len(s.sim.pages) == 2, "each page once, exact"); ok(s.sim.fires == n + 2, f"feeds {s.sim.fires}")
    if name == "misfeed_all":
        os.environ["CAPT_FEED_PAUSE"] = "6"; s = Srv(port, d, misfeed=99, signal_delay=1); i = s.send(put(d, "a.urf", mk.urf([A], W, H))); ok(s.until(lambda: "media-empty" in s.reasons(), 50), "media-empty after retries")
        ok(s.sim.fires == 6, f"1 try + 5 retries: {s.sim.fires}"); time.sleep(3); ok(s.sim.fires == 6, "pauses"); s.sim.misfeed = 1; ok(s.wait(i) == "completed", "prints after reload"); ok(s.sim.fires == 8, f"one feed per pause: {s.sim.fires}")
        ok(len(s.sim.pages) == 1 and same(s.sim.pages[0], A) == "exact", "one exact page"); ok(s.reasons() == "none", "reason cleared")
    if name == "giveup":
        os.environ.update(CAPT_FEED_PAUSE="3", CAPT_PAPER_WAIT="8"); s = Srv(port, d, misfeed=99, signal_delay=1); i = s.send(put(d, "a.urf", mk.urf([A], W, H))); ok(s.wait(i, 60) == "aborted", "gives up"); n = s.sim.fires; ok(6 < n < 10, f"feeds {n}")
        s.sim.misfeed = 0; k = s.send(put(d, "b.urf", mk.urf([B], W, H))); ok(s.wait(k) == "completed" and len(s.sim.pages) == 1 and same(s.sim.pages[0], B) == "exact", "next job prints"); ok(s.sim.fires == n + 1, "feeding stopped")
    if name == "misfeed_cancel":
        s = Srv(port, d, misfeed=99); i = s.send(put(d, "a.urf", mk.urf([A], W, H))); ok(s.until(lambda: s.sim.fires >= 2), "retrying"); ok(s.cancel(i), "cancel accepted"); ok(s.wait(i) == "canceled", "canceled"); n = s.sim.fires; time.sleep(4)
        ok(s.sim.fires == n, "feeding stopped"); s.sim.misfeed = 0; k = s.send(put(d, "b.urf", mk.urf([B], W, H))); ok(s.wait(k) == "completed" and len(s.sim.pages) == 1 and same(s.sim.pages[0], B) == "exact", "next job prints")
    if name == "door":
        s = Srv(port, d, eng=0x4000); i = s.send(put(d, "a.urf", mk.urf([A], W, H))); ok(s.until(lambda: "cover-open" in s.reasons()), "cover-open shown"); s.sim.eng = 0
        ok(s.wait(i) == "completed", "resumes after close"); ok(len(s.sim.pages) == 1 and same(s.sim.pages[0], A) == "exact", "one exact page")
    if name == "power":
        s = Srv(port, d); s.sim.power_off(); i = s.send(put(d, "a.urf", mk.urf([A, B], W, H))); time.sleep(2); ok(s.job(i) == "processing", "waits while off")
        s1 = s.sim = sim.Sim(s.sock, off_mid_page=True); ok(s.until(lambda: s1.stop), "lost power mid-page"); s.sim = sim.Sim(s.sock)
        ok(s.wait(i) == "completed", "finishes after power on"); ok([same(p, r) for p, r in zip(s1.pages + s.sim.pages, (A, B))] == ["exact"] * 2 and len(s1.pages + s.sim.pages) == 2, "each page once"); s.sim.errors += s1.errors
    if name == "bad":
        s = Srv(port, d); u = mk.urf([A], W, H); i = s.send(put(d, "t.urf", u[:len(u) // 2])); ok(s.wait(i) == "aborted", "truncated file"); j = s.send(put(d, "g", b"garbage" * 99)); ok(s.wait(j) == "aborted", "garbage")
        ok(not s.sim.cmds, "nothing reached the printer"); k = s.send(put(d, "a.urf", u)); ok(s.wait(k) == "completed", "next good job prints")
    if name == "heavy":
        N = mk.noise(W, H); s = Srv(port, d); i = s.send(put(d, "n.urf", mk.urf([N, A], W, H))); ok(s.wait(i) == "completed", "done"); ok(s.sim.streamed, "printed while streaming")
        ok([same(p, r) for p, r in zip(s.sim.pages, (N, A))] == ["exact"] * 2, "exact pages")
    if name in ("queue", "queue_misfeed", "queue_power", "queue_cancel"):
        C, D_, E_ = (mk.pattern(W, H, n) for n in (3, 4, 5)); all5 = (A, B, C, D_, E_); f = put(d, "q.urf", mk.urf(all5, W, H)); T = 2
        if name == "queue_misfeed": s = Srv(port, d, print_time=T, misfeed=2, misfeed_page=3, signal_delay=2)
        else: s = Srv(port, d, print_time=T)
        s1 = s.sim; i = s.send(f); got = lambda: s1.raw + (s.sim.raw if s.sim is not s1 else [])
        if name == "queue_power":
            ok(s.until(lambda: len(s1.raw) == 2 and len(s1.q) >= 2), "two sheets out, more inside"); time.sleep(.6); s1.power_off(); time.sleep(1); s.sim = sim.Sim(s.sock, print_time=T)
        if name == "queue_cancel":
            ok(s.until(lambda: len(s1.raw) == 1 and len(s1.q) >= 2), "one sheet out, more inside"); ok(s.cancel(i), "cancel accepted"); ok(s.wait(i) == "canceled", "canceled"); n = len(s1.raw); ok(n <= 2, f"sheets {n}"); ok(not s1.q, "printer memory cleared")
            k = s.send(put(d, "b.urf", mk.urf([B], W, H))); ok(s.wait(k) == "completed" and len(s1.raw) == n + 1 and same(s1.pages[-1], B) == "exact", "next job prints")
        else:
            ok(s.wait(i, 60) == "completed", "done"); P = s1.pages + (s.sim.pages if s.sim is not s1 else [])
            ok([same(p, r) for p, r in zip(P, all5)] == ["exact"] * 5 and len(P) == 5, f"each page once, in order: {len(P)}"); ok(2 <= s1.maxq <= 3, f"pages inside {s1.maxq}"); ok(not getattr(s1, "early", 0), "StartPrint only for decoded pages")
        if s.sim is not s1: s.sim.errors += s1.errors
    if name in ("gray", "gray_fast"):
        os.environ["CAPT_VRES"] = "400" if name == "gray_fast" else "600"; L, hh, bits = (592, 4520, 4724) if name == "gray_fast" else (1184, 6778, 9448)
        g = [bytes([v] * 2480) for v in (255, 192, 128, 64, 0) for _ in range(702)][:3508]; s = Srv(port, d); i = s.send(put(d, "g.urf", mk.urf([g], 2480, 3508, 300))); ok(s.wait(i) == "completed", "300 dpi gray")
        img = s.sim.pages[0][1]; dens = [sum(bin(x).count("1") for x in img[L * y0:L * (y0 + 64)]) / (64 * bits) for y0 in (hh * k // 100 for k in (9, 30, 50, 71, 93))]; print("  coverage", [f"{x:.2f}" for x in dens]); ok(dens[0] == 0 and dens[4] == 1 and dens == sorted(dens), "tones rise from 0 to 1")
    ok(not s.sim.errors, f"protocol errors: {s.sim.errors}"); s.p.send_signal(signal.SIGTERM); ok(s.p.wait(5) is not None, "server stops")
    bad = [w for c, w in ck if not c]; print("PASS" if not bad else "FAIL", name, f"{len(ck) - len(bad)}/{len(ck)}", *bad, sep=" | ")
    if bad: s.log.seek(0); print("\n".join(l for l in s.log.read().splitlines() if "Command" in l)[-1800:])
if __name__ == "__main__":
    import faulthandler; faulthandler.dump_traceback_later(70, exit=True)
    with tempfile.TemporaryDirectory(dir="/tmp") as d: main(sys.argv[1], int(sys.argv[2]), d)
