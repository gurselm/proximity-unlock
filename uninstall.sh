#!/bin/sh
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
for name in proximity-unlock proximity-login; do   # current and old name
    systemctl disable --now $name.service 2>/dev/null || true
    rm -f /etc/systemd/system/$name.service
done
systemctl daemon-reload
if [ -f /etc/pam.d/plasmalogin.pre-proximity ]; then
    mv /etc/pam.d/plasmalogin.pre-proximity /etc/pam.d/plasmalogin
elif grep -qE 'proximity-(unlock|login)' /etc/pam.d/plasmalogin 2>/dev/null; then
    rm /etc/pam.d/plasmalogin   # vendor /usr/lib/pam.d/plasmalogin applies again
fi
rm -rf /usr/local/lib/proximity-unlock /run/proximity-unlock /usr/local/bin/proximity-unlock \
       /usr/local/lib/proximity-login /run/proximity-login /usr/local/bin/proximity-login
echo "Removed (kept /etc/proximity-unlock.conf)."
