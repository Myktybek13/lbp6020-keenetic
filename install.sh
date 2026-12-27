#!/bin/sh
# Installs or updates the LBP6020 print service on the router. Run on the computer: ./install.sh
# Changes only /opt/lib/lbp6020 and /opt/etc/init.d/S80lbp6020 on the router.
set -e
cd "$(dirname "$0")"
P=build/pkg; rm -rf $P; mkdir -p $P
cp build/out-mips/ippeveprinter build/out-mips/captprint build/out-mips/rastertocapt router/lbp6020d etc/lbp6020.conf etc/lbp6020.service.in $P/
cp router/S80lbp6020 $P/S80lbp6020
chmod 755 $P/ippeveprinter $P/captprint $P/rastertocapt $P/lbp6020d $P/S80lbp6020; chmod 644 $P/lbp6020.conf $P/lbp6020.service.in
sum() { md5 -q "$1" 2>/dev/null || md5sum "$1" | cut -d' ' -f1; }
(cd $P && for f in *; do echo "$(sum $f)  $f"; done) > build/pkg.md5; cp build/pkg.md5 $P/md5

./kn 'case $(uname -m) in mips*) ;; *) echo "wrong CPU: $(uname -m)"; exit 1 ;; esac
	/opt/bin/opkg print-architecture | grep -q mipsel || { echo "this build is only for mipsel Entware"; exit 1; }
	[ ! -f /opt/lib/opkg/info/lbp6020.control ] || { echo "installed as a package, first run on the router: opkg remove lbp6020"; exit 1; }
	[ -x /opt/etc/init.d/rc.unslung ] || { echo "Entware not found"; exit 1; }
	[ $(df -k /opt | tail -1 | sed "s/  */ /g" | cut -d" " -f4) -gt 4096 ] || { echo "less than 4 MB free in /opt"; exit 1; }
	for p in /proc/[0-9]*; do case "$(readlink $p/exe 2>/dev/null)" in */captprint) echo "a job is printing, try later"; exit 1 ;; esac; done
	rm -rf /opt/lib/lbp6020.new; mkdir -p /opt/lib/lbp6020.new'
COPYFILE_DISABLE=1 tar -C $P -cf - . | ./kn 'tar -C /opt/lib/lbp6020.new -xf -'
./kn 'set -e; D=/opt/lib/lbp6020; I=/opt/etc/init.d/S80lbp6020
	cd $D.new; md5sum -c md5 > /dev/null || { echo "copy is damaged"; exit 1; }
	chown -R root:root $D.new; chmod 755 $D.new
	# The name keeps the printer identifier constant, so keep it on updates.
	[ -s $D/hostname ] && cp $D/hostname hostname || tr A-Z a-z < /proc/sys/kernel/hostname > hostname
	cd /; [ ! -x $I ] || $I stop
	rm -rf $D.old; [ ! -d $D ] || mv $D $D.old
	mv $D.new $D; mv $D/S80lbp6020 $I
	$I start; i=0
	while [ $i -lt 15 ] && ! grep -q "^printer-uuid=" /tmp/lbp6020/log 2>/dev/null; do sleep 1; i=$((i+1)); done
	if grep -q "^printer-uuid=" /tmp/lbp6020/log && netstat -ltn | grep -q ":631 "; then
		rm -rf $D.old; $I status; echo "installed"
	else
		cat /tmp/lbp6020/log; echo "FAILED to start"
		if [ -d $D.old ]; then $I stop; rm -rf $D; mv $D.old $D; $I start; echo "previous version restored"; fi
		exit 1
	fi'
