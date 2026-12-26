"""Test pages: URF / PWG encoders."""
import struct
def enc(rows, urf):
    o = bytearray(); i = 0
    while i < len(rows):
        n = 1
        while i + n < len(rows) and n < 256 and rows[i + n] == rows[i]: n += 1
        o.append(n - 1); r = rows[i]; p = 0
        while p < len(r):
            k = 1
            while k < 128 and p + k < len(r) and r[p + k] == r[p]: k += 1
            if k > 1: o += bytes([k - 1, r[p]]); p += k
            else:
                q = p + 1
                while q < len(r) and q - p < 128 and (q + 1 >= len(r) or r[q] != r[q + 1]): q += 1
                if q - p == 1: o += bytes([0, r[p]])
                else: o += bytes([257 - (q - p)]) + r[p:q]
                p = q
        i += n
    return bytes(o)
def urf(pages, w, h, dpi=600):
    o = b"UNIRAST\0" + struct.pack(">I", len(pages))
    for r in pages: o += bytes([8, 0, 1, 4]) + bytes(8) + struct.pack(">III", w, h, dpi) + bytes(8) + enc(r, True)
    return o
def pwg(pages, w, h, dpi=600):
    o = b"RaS2"
    for r in pages:
        H = bytearray(1796); H[0:9] = b"PwgRaster"; struct.pack_into(">II", H, 276, dpi, dpi)
        struct.pack_into(">IIIIIII", H, 372, w, h, 0, 8, 8, w, 0); struct.pack_into(">I", H, 400, 18); struct.pack_into(">I", H, 420, 1)
        o += bytes(H) + enc(r, False)
    return o
def pattern(w, h, seed):
    """Black/white page: frame on the printable edge, diagonal, random blocks."""
    import random
    rnd = random.Random(seed); rows = [bytearray(b"\xff" * w) for _ in range(h)]
    for y in range(118, h - 118):
        r = rows[y]
        if y < 124 or y >= 6890: r[118:4842] = b"\0" * 4724
        r[118:124] = b"\0" * 6; r[4836:4842] = b"\0" * 6
        x = 200 + (y * 4500 // h); r[x:x + 5] = b"\0" * 5
    for _ in range(60):
        x = rnd.randrange(150, w - 600); y = rnd.randrange(150, h - 300); L = rnd.randrange(3, 400)
        for yy in range(y, y + rnd.randrange(2, 80)): rows[yy][x:x + L] = b"\0" * L
    return [bytes(r) for r in rows]
def noise(w, h, lines=1700):
    """Incompressible black/white noise: more data than the printer can buffer."""
    import random
    rnd = random.Random(9); t = bytes(255 * (i & 1) for i in range(256))
    return [rnd.randbytes(w).translate(t) if 300 <= y < 300 + lines else b"\xff" * w for y in range(h)]
