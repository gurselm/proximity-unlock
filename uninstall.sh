#!/bin/sh
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
systemctl disable --now proximity-login.service 2>/dev/null || true
rm -f /etc/systemd/system/proximity-login.service
systemctl daemon-reload
if [ -f /etc/pam.d/plasmalogin.pre-proximity ]; then
    mv /etc/pam.d/plasmalogin.pre-proximity /etc/pam.d/plasmalogin
elif grep -q proximity-login /etc/pam.d/plasmalogin 2>/dev/null; then
    rm /etc/pam.d/plasmalogin   # vendor /usr/lib/pam.d/plasmalogin applies again
fi
rm -rf /usr/local/lib/proximity-login /run/proximity-login /usr/local/bin/proximity-login
echo "Removed (kept /etc/proximity-login.conf)."
