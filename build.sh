#!/bin/sh
# Builds everything into build/out-host (this computer, for tests) build/out-mips and build/out-arm (routers).
# One target only: ./build.sh host | mips | arm
# Run ./setup.sh once before this.
set -e
cd "$(dirname "$0")"; ROOT=$PWD
export ZIG_GLOBAL_CACHE_DIR=$ROOT/build/zig-cache ZIG_LOCAL_CACHE_DIR=$ROOT/build/zig-cache
rm -rf build/drv; mkdir -p build/drv; cp -R driver/src driver/include build/drv/
patch -s -p1 -d build/drv < patches/driver-paper.patch
D=build/drv/src
SRC="$D/rastertocapt.c $D/capt-command.c $D/capt-status.c $D/generic-ops.c $D/hiscoa-common.c $D/hiscoa-compress.c $D/paper.c $D/printer.c $D/prn_lbp2900.c compat/cups_compat.c"
one() { # name, compiler, flags
	O=build/out-$1; mkdir -p "$O"
	cp cups/tools/ippeveprinter.c "build/cups-$1/tools/ippeveprinter.c"
	patch -s -p1 -d "build/cups-$1" < patches/ippeveprinter-queue.patch
	W="-Wall -Wextra -Wno-deprecated-declarations -Wno-unused-function"
	$2 $3 $W -DCAPT_DEBUG -I$D -Idriver/include $SRC -o "$O/rastertocapt" & A=$!
	$2 $3 $W -Idriver/include src/captprint.c -lm -o "$O/captprint" & B=$!
	$2 $3 -w -D_GNU_SOURCE -D_CUPS_SOURCE -I"build/cups-$1" -I"build/cups-$1/cups" "build/cups-$1/tools/ippeveprinter.c" "build/cups-$1/cups/libcups.a" $4 -o "$O/ippeveprinter" & C=$!
	wait $A; wait $B; wait $C
}
case "${1:-all}" in host|all) one host cc "-O2 -D_DARWIN_C_SOURCE" "$(sed -n 's/^COMMONLIBS[[:space:]]*=//p' build/cups-host/Makedefs) -lz" ;; esac
case "${1:-all}" in mips|all) one mips "$ROOT/build/zcc" "-Os -s -static -no-pie compat/mips_pipe.c" "-lpthread -lm" ;; esac
case "${1:-all}" in arm|all) one arm "$ROOT/build/zcc-arm" "-Os -s -static -no-pie" "-lpthread -lm" ;; esac
