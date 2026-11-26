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

# Migrate an install made under the project's old name (proximity-login).
OLD=proximity-login
if [ -e /etc/systemd/system/$OLD.service ]; then
    echo "Migrating from the old name ($OLD)..."
    systemctl disable --now $OLD.service 2>/dev/null || true
    rm -f /etc/systemd/system/$OLD.service
    systemctl daemon-reload
fi
if [ -f /etc/$OLD.conf ] && [ ! -f /etc/proximity-unlock.conf ]; then
    mv /etc/$OLD.conf /etc/proximity-unlock.conf
fi
if [ -e /etc/$OLD.disabled ]; then
    mv /etc/$OLD.disabled /etc/proximity-unlock.disabled
fi
if [ -f /run/$OLD/last-password ] && [ ! -f /run/proximity-unlock/last-password ]; then
    install -d -m 755 /run/proximity-unlock   # keep "password used since boot"
    cp -p /run/$OLD/last-password /run/proximity-unlock/last-password
fi
HOME_DIR=$(getent passwd "$USER_NAME" | cut -d: -f6)
if [ -n "$HOME_DIR" ] && [ -e "$HOME_DIR/.config/$OLD/disabled" ]; then
    runuser -u "$USER_NAME" -- mkdir -p "$HOME_DIR/.config/proximity-unlock"
    runuser -u "$USER_NAME" -- mv "$HOME_DIR/.config/$OLD/disabled" "$HOME_DIR/.config/proximity-unlock/disabled"
    rmdir "$HOME_DIR/.config/$OLD" 2>/dev/null || true
fi
rm -rf /usr/local/lib/$OLD /usr/local/bin/$OLD /run/$OLD

bluetoothctl info "$MAC" | grep -q 'Paired: yes' || echo "WARNING: $MAC is not paired yet (bluetoothctl pair $MAC)"

install -Dm755 proximityd.py /usr/local/lib/proximity-unlock/proximityd.py
install -Dm755 pam-check.sh  /usr/local/lib/proximity-unlock/pam-check.sh
install -Dm755 proximity-unlock /usr/local/bin/proximity-unlock
install -Dm755 le-pair-helper.py /usr/local/lib/proximity-unlock/le-pair-helper.py
if [ -f /etc/proximity-unlock.conf ] && ! grep -q '^distance' /etc/proximity-unlock.conf; then
    mv /etc/proximity-unlock.conf /etc/proximity-unlock.conf.old   # older config format
    echo "Old config moved to /etc/proximity-unlock.conf.old"
fi
if [ ! -f /etc/proximity-unlock.conf ]; then
    sed -e "s/^device = .*/device = $MAC/" -e "s/^user *=.*/user = $USER_NAME/" \
        proximity-unlock.conf > /etc/proximity-unlock.conf
    chmod 644 /etc/proximity-unlock.conf
else
    sed -i -e "s/^device = .*/device = $MAC/" -e "s/^psm = 3$/psm = 1/" /etc/proximity-unlock.conf
    if [ "$USER_SET" = yes ]; then
        sed -i "s/^user *=.*/user = $USER_NAME/" /etc/proximity-unlock.conf
    fi
fi
if [ -n "$WATCH" ]; then
    if grep -q '^watch_device' /etc/proximity-unlock.conf; then
        sed -i "s/^watch_device.*/watch_device = $WATCH/" /etc/proximity-unlock.conf
    else
        printf '\n# Apple Watch as a second distance source (identity still from the iPhone)\nwatch_device = %s\n' "$WATCH" >> /etc/proximity-unlock.conf
    fi
    bluetoothctl info "$WATCH" | grep -q 'Bonded: yes' || echo "WARNING: watch $WATCH has no bond yet (python3 le-pair-helper.py --watch)"
fi
install -Dm644 proximity-unlock.service /etc/systemd/system/proximity-unlock.service
systemctl daemon-reload
systemctl enable proximity-unlock.service
systemctl restart proximity-unlock.service

if [ "$GREETER" = yes ]; then
    # /etc/pam.d/X overrides /usr/lib/pam.d/X. Copy the vendor file and add our
    # check before the password stack. On failure it falls through to password.
    if [ -f /etc/pam.d/plasmalogin ] && ! grep -qE 'proximity-(unlock|login)' /etc/pam.d/plasmalogin; then
        cp /etc/pam.d/plasmalogin /etc/pam.d/plasmalogin.pre-proximity
    fi
    awk '
        !done && /^auth[ \t]+include[ \t]+system-login/ {
            print "# proximity-unlock: password-less login while the paired Bluetooth device is near"
            print "auth        requisite   pam_nologin.so"
            print "auth        [success=done default=ignore]  pam_exec.so quiet /usr/local/lib/proximity-unlock/pam-check.sh"
            done=1
        }
        { print }
    ' /usr/lib/pam.d/plasmalogin > /etc/pam.d/plasmalogin.new
    grep -q pam-check.sh /etc/pam.d/plasmalogin.new || { echo "could not patch PAM file"; rm /etc/pam.d/plasmalogin.new; exit 1; }
    mv /etc/pam.d/plasmalogin.new /etc/pam.d/plasmalogin
    echo "Greeter PAM override written to /etc/pam.d/plasmalogin"
elif grep -qE 'proximity-(unlock|login)' /etc/pam.d/plasmalogin 2>/dev/null; then
    # Greeter part not wanted (any more): put the original back.
    if [ -f /etc/pam.d/plasmalogin.pre-proximity ]; then
        mv /etc/pam.d/plasmalogin.pre-proximity /etc/pam.d/plasmalogin
    else
        rm /etc/pam.d/plasmalogin   # vendor /usr/lib/pam.d/plasmalogin applies again
    fi
    echo "Greeter PAM override removed"
fi

cat <<EOF
Installed.
  1. proximity-unlock calibrate     # pick rssi_threshold, edit /etc/proximity-unlock.conf
  2. sudo systemctl restart proximity-unlock
  3. Lock and unlock once with your password (proximity stays off until you do)
  proximity-unlock status | disable | enable | logs
EOF
