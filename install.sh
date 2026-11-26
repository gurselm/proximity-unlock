#!/bin/sh
# Usage: sudo ./install.sh AA:BB:CC:DD:EE:FF [--watch WATCH_MAC] [--user NAME] [--no-greeter]
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
USAGE="usage: sudo $0 MAC [--watch WATCH_MAC] [--user NAME] [--no-greeter]"
MAC_RE='^([0-9A-F]{2}:){5}[0-9A-F]{2}$'
MAC=$(echo "${1:-}" | tr a-f A-F); [ $# -gt 0 ] && shift
echo "$MAC" | grep -Eq "$MAC_RE" || { echo "$USAGE"; exit 1; }
GREETER=yes; WATCH=; USER_NAME=${SUDO_USER:-}; USER_SET=no
while [ $# -gt 0 ]; do
    case "$1" in
        --no-greeter) GREETER=no ;;
        --user) USER_NAME=${2:-}; USER_SET=yes; shift ;;
        --watch) WATCH=$(echo "${2:-}" | tr a-f A-F); shift
                 echo "$WATCH" | grep -Eq "$MAC_RE" || { echo "$USAGE"; exit 1; } ;;
        *) echo "$USAGE"; exit 1 ;;
    esac
    shift
done
if [ -z "$USER_NAME" ] || [ "$USER_NAME" = root ]; then
    echo "Which user should proximity unlock? Run via sudo from that user, or pass --user NAME."; exit 1
fi
id "$USER_NAME" >/dev/null 2>&1 || { echo "no such user: $USER_NAME"; exit 1; }
cd "$(dirname "$0")"

bluetoothctl info "$MAC" | grep -q 'Paired: yes' || echo "WARNING: $MAC is not paired yet (bluetoothctl pair $MAC)"

install -Dm755 proximityd.py /usr/local/lib/proximity-login/proximityd.py
install -Dm755 pam-check.sh  /usr/local/lib/proximity-login/pam-check.sh
install -Dm755 proximity-login /usr/local/bin/proximity-login
install -Dm755 le-pair-helper.py /usr/local/lib/proximity-login/le-pair-helper.py
if [ -f /etc/proximity-login.conf ] && ! grep -q '^distance' /etc/proximity-login.conf; then
    mv /etc/proximity-login.conf /etc/proximity-login.conf.old   # older config format
    echo "Old config moved to /etc/proximity-login.conf.old"
fi
if [ ! -f /etc/proximity-login.conf ]; then
    sed -e "s/^device = .*/device = $MAC/" -e "s/^user *=.*/user = $USER_NAME/" \
        proximity-login.conf > /etc/proximity-login.conf
    chmod 644 /etc/proximity-login.conf
else
    sed -i -e "s/^device = .*/device = $MAC/" -e "s/^psm = 3$/psm = 1/" /etc/proximity-login.conf
    if [ "$USER_SET" = yes ]; then
        sed -i "s/^user *=.*/user = $USER_NAME/" /etc/proximity-login.conf
    fi
fi
if [ -n "$WATCH" ]; then
    if grep -q '^watch_device' /etc/proximity-login.conf; then
        sed -i "s/^watch_device.*/watch_device = $WATCH/" /etc/proximity-login.conf
    else
        printf '\n# Apple Watch as a second distance source (identity still from the iPhone)\nwatch_device = %s\n' "$WATCH" >> /etc/proximity-login.conf
    fi
    bluetoothctl info "$WATCH" | grep -q 'Bonded: yes' || echo "WARNING: watch $WATCH has no bond yet (python3 le-pair-helper.py --watch)"
fi
install -Dm644 proximity-login.service /etc/systemd/system/proximity-login.service
systemctl daemon-reload
systemctl enable proximity-login.service
systemctl restart proximity-login.service

if [ "$GREETER" = yes ]; then
    # /etc/pam.d/X overrides /usr/lib/pam.d/X. Copy the vendor file and add our
    # check before the password stack. On failure it falls through to password.
    if [ -f /etc/pam.d/plasmalogin ] && ! grep -q proximity-login /etc/pam.d/plasmalogin; then
        cp /etc/pam.d/plasmalogin /etc/pam.d/plasmalogin.pre-proximity
    fi
    awk '
        !done && /^auth[ \t]+include[ \t]+system-login/ {
            print "# proximity-login: password-less login while the paired Bluetooth device is near"
            print "auth        requisite   pam_nologin.so"
            print "auth        [success=done default=ignore]  pam_exec.so quiet /usr/local/lib/proximity-login/pam-check.sh"
            done=1
        }
        { print }
    ' /usr/lib/pam.d/plasmalogin > /etc/pam.d/plasmalogin.new
    grep -q pam-check.sh /etc/pam.d/plasmalogin.new || { echo "could not patch PAM file"; rm /etc/pam.d/plasmalogin.new; exit 1; }
    mv /etc/pam.d/plasmalogin.new /etc/pam.d/plasmalogin
    echo "Greeter PAM override written to /etc/pam.d/plasmalogin"
fi

cat <<EOF
Installed.
  1. proximity-login calibrate     # pick rssi_threshold, edit /etc/proximity-login.conf
  2. sudo systemctl restart proximity-login
  3. Lock and unlock once with your password (proximity stays off until you do)
  proximity-login status | disable | enable | logs
EOF
