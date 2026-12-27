#!/bin/sh
# Installs or updates the LBP6020 print service. Run on the router, in the Entware shell:
#   opkg update && opkg install curl ca-bundle
#   curl -fsSL https://raw.githubusercontent.com/Myktybek13/lbp6020-keenetic/main/get.sh | sh
# Remove: opkg remove lbp6020
main() {
	PATH=/opt/bin:/opt/sbin:/usr/sbin:/usr/bin:/sbin:/bin
	URL=${LBP_URL:-https://github.com/Myktybek13/lbp6020-keenetic/releases/latest/download}
	command -v opkg > /dev/null || { echo "Entware not found, install it first"; return 1; }
	A=$(opkg print-architecture)
	case "$A" in
		*"arch aarch64-3.10 "*) A=aarch64-3.10 ;;
		*"arch mipsel-3.4 "*) A=mipsel-3.4 ;;
		*) echo "no package for this router:"; echo "$A"; return 1 ;;
	esac
	[ "$(df -k /opt | tail -1 | sed 's/  */ /g' | cut -d' ' -f4)" -gt 4096 ] || { echo "less than 4 MB free in /opt"; return 1; }
	for p in /proc/[0-9]*; do
		case "$(readlink $p/exe 2>/dev/null)" in */captprint) echo "a job is printing, try later"; return 1 ;; esac
	done
	T=/tmp/lbp6020-install; F=lbp6020_$A.ipk
	rm -rf $T; mkdir -p $T || return 1
	echo "downloading $F"
	if curl -fsSL -o $T/$F "$URL/$F" && curl -fsSL -o $T/SHA256SUMS "$URL/SHA256SUMS" &&
		[ "$(sha256sum $T/$F | cut -d' ' -f1)" = "$(grep " $F\$" $T/SHA256SUMS | cut -d' ' -f1)" ]
	then opkg install $T/$F; E=$?
	else echo "download failed or the file is damaged"; E=1; fi
	rm -rf $T; return $E
}
main
