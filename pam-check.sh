#!/bin/sh
# Called by pam_exec (as root) from the plasmalogin greeter's auth stack.
# Exit 0 = allow login without a password. Anything else falls through to the
# normal password prompt.
CONF=/etc/proximity-unlock.conf
RUN=/run/proximity-unlock
STATE=$RUN/state
MAX_AGE=10

[ -r "$CONF" ] && [ -r "$STATE" ] || exit 1
allowed_user=$(sed -n 's/^[[:space:]]*user[[:space:]]*=[[:space:]]*//p' "$CONF" | head -n1 | tr -d '[:space:]')
[ -n "$allowed_user" ] && [ "$PAM_USER" = "$allowed_user" ] || exit 1
[ -z "$PAM_RHOST" ] || exit 1

# Kill switches (checked here too, so they act instantly).
[ -e /etc/proximity-unlock.disabled ] && exit 1
home=$(getent passwd "$PAM_USER" | cut -d: -f6)
[ -n "$home" ] && [ -e "$home/.config/proximity-unlock/disabled" ] && exit 1

# The daemon decides (secure link + RSSI + password policy); state must be
# root-owned and fresh, otherwise the daemon isn't running -> deny.
[ "$(stat -c %u "$STATE")" = 0 ] || exit 1
read -r status ts _ < "$STATE" || exit 1
now=$(date +%s)
case "$ts" in ''|*[!0-9]*) exit 1 ;; esac
age=$((now - ts))   # negative: the clock was set back, so the age is unknown
[ "$status" = allowed ] && [ "$age" -ge 0 ] && [ "$age" -le $MAX_AGE ] || exit 1

echo "$now" > "$RUN/pam-login.tmp" && mv "$RUN/pam-login.tmp" "$RUN/pam-login"
logger -t proximity-unlock "password-less login for $PAM_USER via Bluetooth proximity ($PAM_SERVICE)"
exit 0
