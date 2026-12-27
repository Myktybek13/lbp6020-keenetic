#!/bin/sh
# Removes the LBP6020 print service from the router. Run on the computer: ./uninstall.sh
cd "$(dirname "$0")"
./kn 'if [ -f /opt/lib/opkg/info/lbp6020.control ]; then exec /opt/bin/opkg remove lbp6020; fi
	I=/opt/etc/init.d/S80lbp6020
	[ ! -x $I ] || $I stop || exit 1
	rm -f $I /tmp/avahi/services/LBP6020.service
	rm -rf /opt/lib/lbp6020 /opt/lib/lbp6020.new /opt/lib/lbp6020.old /tmp/lbp6020
	echo "removed; Entware, SSH and router settings are unchanged"'
