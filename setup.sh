#!/bin/sh
# Downloads the pinned sources and compiler and prepares the CUPS trees (this computer, MIPS, ARM). Run once: ./setup.sh
set -e
cd "$(dirname "$0")"; ROOT=$PWD
case "$ROOT" in *" "*) echo "the path must not contain spaces"; exit 1 ;; esac
DRIVER=0416a5075edeca126272ae35160ac6b730b9626a
CUPS=e888cb5424610033d0a5b1f761d35fea82a8ea90 # v2.4.21
ZIG=0.16.0
case "$(uname -s)-$(uname -m)" in
	Darwin-arm64) P=aarch64-macos S=b23d70deaa879b5c2d486ed3316f7eaa53e84acf6fc9cc747de152450d401489 ;;
	Darwin-x86_64) P=x86_64-macos S=0387557ed1877bc6a2e1802c8391953baddba76081876301c522f52977b52ba7 ;;
	Linux-x86_64) P=x86_64-linux S=70e49664a74374b48b51e6f3fdfbf437f6395d42509050588bd49abe52ba3d00 ;;
	Linux-aarch64) P=aarch64-linux S=ea4b09bfb22ec6f6c6ceac57ab63efb6b46e17ab08d21f69f3a48b38e1534f17 ;;
	*) echo "unsupported computer"; exit 1 ;;
esac
fetch() { # folder, repository, commit
	[ -d "$1" ] && return
	git init -q "$1.tmp"; git -C "$1.tmp" fetch -q --depth 1 "$2" "$3"; git -C "$1.tmp" checkout -q FETCH_HEAD
	[ "$(git -C "$1.tmp" rev-parse HEAD)" = "$3" ]; mv "$1.tmp" "$1"
}
fetch driver https://github.com/pavelmaksimov/captdriver-lbp6020 $DRIVER
fetch cups https://github.com/OpenPrinting/cups $CUPS
if [ ! -x toolchain/zig ]; then
	mkdir -p build toolchain
	curl -fL -o build/zig.tar.xz "https://ziglang.org/download/$ZIG/zig-$P-$ZIG.tar.xz"
	X=$( (shasum -a 256 build/zig.tar.xz 2>/dev/null || sha256sum build/zig.tar.xz) | cut -d' ' -f1)
	[ "$X" = "$S" ] || { echo "compiler checksum mismatch"; exit 1; }
	tar -xJf build/zig.tar.xz -C toolchain --strip-components 1; rm build/zig.tar.xz
fi
mkdir -p build/run
export ZIG_GLOBAL_CACHE_DIR=$ROOT/build/zig-cache ZIG_LOCAL_CACHE_DIR=$ROOT/build/zig-cache
wrap() { printf '#!/bin/sh\nexec %s/toolchain/zig %s "$@"\n' "$ROOT" "$2" > "build/$1"; chmod 755 "build/$1"; }
# char is unsigned on ARM by default; keep it signed as on MIPS and on the computers used for tests
wrap zcc "cc -target mipsel-linux-musleabi -mcpu=mips32r2"; wrap zcc-arm "cc -target aarch64-linux-musl -fsigned-char"; wrap zar ar; wrap zranlib ranlib
OPT="--disable-shared --enable-static --with-tls=no --with-dnssd=no --disable-dbus --disable-libusb --disable-gssapi --disable-pam --with-components=core"
tree() { # name, configure arguments
	n=$1; shift; [ -f "build/cups-$n/.ready" ] && return
	rm -rf "build/cups-$n"; cp -R cups "build/cups-$n"
	(cd "build/cups-$n" && ./configure "$@" $OPT && make -C cups libcups.a) > "build/cups-$n.log" 2>&1 || { tail -20 "build/cups-$n.log"; return 1; }
}
tree host & A=$!
(export CC=$ROOT/build/zcc CXX=$ROOT/build/zcc AR=$ROOT/build/zar RANLIB=$ROOT/build/zranlib; tree mips --host=mipsel-linux-musl) & B=$!
(export CC=$ROOT/build/zcc-arm CXX=$ROOT/build/zcc-arm AR=$ROOT/build/zar RANLIB=$ROOT/build/zranlib; tree arm --host=aarch64-linux-musl) & C=$!
wait $A; wait $B; wait $C
(cd build/cups-host/tools && make ipptool-static) > build/ipptool.log 2>&1 || { tail -20 build/ipptool.log; exit 1; }
touch build/cups-host/.ready build/cups-mips/.ready build/cups-arm/.ready
echo "ready, now run ./build.sh"
