#!/usr/bin/env python3
"""Packs build/out-mips and build/out-arm into Entware packages: ./package.py [version]
The result depends only on the input files, so anyone can rebuild and compare it."""
import gzip, hashlib, io, os, sys, tarfile
os.chdir(os.path.dirname(os.path.abspath(__file__)))
VERSION = (sys.argv[1] if len(sys.argv) > 1 else "0.0.0").lstrip("v") + "-1"
TIME = int(os.environ.get("SOURCE_DATE_EPOCH", "1767225600"))
LIB, DOC = "opt/lib/lbp6020/", "opt/share/doc/lbp6020/"

def targz(files):
    """files: {path: (data, mode)}; owner root, fixed time, parent folders included"""
    raw = io.BytesIO(); seen = set()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as t:
        def add(name, mode, data=None):
            i = tarfile.TarInfo(name); i.mode = mode; i.mtime = TIME; i.uname = i.gname = "root"
            if data is None: i.type = tarfile.DIRTYPE; t.addfile(i)
            else: i.size = len(data); t.addfile(i, io.BytesIO(data))
        for path, (data, mode) in files.items():
            parts = path.split("/")[:-1]
            for n in range(1, len(parts) + 1):
                d = "/".join(parts[:n])
                if d not in seen: seen.add(d); add("./" + d, 0o755)
            add("./" + path, mode, data)
    return gzip.compress(raw.getvalue(), 9, mtime=0)

def read(p):
    with open(p, "rb") as f: return f.read()

os.makedirs("build/packages", exist_ok=True); sums = []
for out, arch, machine in (("mips", "mipsel-3.4", 8), ("arm", "aarch64-3.10", 183)):
    data = {}
    for n in ("captprint", "ippeveprinter", "rastertocapt"):
        b = read(f"build/out-{out}/{n}")
        if b[:6] != b"\x7fELF" + bytes([1 if out == "mips" else 2, 1]) or int.from_bytes(b[18:20], "little") != machine:
            sys.exit(f"build/out-{out}/{n} is for another processor")
        data[LIB + n] = (b, 0o755)
    data[LIB + "lbp6020d"] = (read("router/lbp6020d"), 0o755)
    for n in ("lbp6020.conf", "lbp6020.service.in"): data[LIB + n] = (read("etc/" + n), 0o644)
    data["opt/etc/init.d/S80lbp6020"] = (read("router/S80lbp6020"), 0o755)
    for n, p in (("LICENSE", "LICENSE"), ("NOTICE.md", "NOTICE.md"), ("CUPS-LICENSE", "cups/LICENSE"), ("CUPS-NOTICE", "cups/NOTICE"), ("musl-COPYRIGHT", "toolchain/lib/libc/musl/COPYRIGHT")):
        data[DOC + n] = (read(p), 0o644)
    size = sum(len(d) for d, _ in data.values())
    control = f"""Package: lbp6020
Version: {VERSION}
Architecture: {arch}
Installed-Size: {size}
Section: net
License: GPL-3.0-only
URL: https://github.com/Myktybek13/lbp6020-keenetic
Description:  Canon LBP6020 (USB) as an AirPrint/IPP network printer.
"""
    ctl = {"control": (control.encode(), 0o644)}
    for n in ("preinst", "postinst", "prerm", "postrm"): ctl[n] = (read("pkg/" + n), 0o755)
    ipk = targz({"debian-binary": (b"2.0\n", 0o644), "data.tar.gz": (targz(data), 0o644), "control.tar.gz": (targz(ctl), 0o644)})
    name = f"lbp6020_{arch}.ipk"  # no version, so that the "latest release" address stays the same
    with open("build/packages/" + name, "wb") as f: f.write(ipk)
    sums.append(f"{hashlib.sha256(ipk).hexdigest()}  {name}\n"); print(f"{name}: {len(ipk)} bytes, {size} installed")
with open("build/packages/SHA256SUMS", "w") as f: f.writelines(sums)
