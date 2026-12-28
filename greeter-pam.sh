#!/bin/sh
# Adds or removes the login-screen check. Used by install.sh and uninstall.sh.
# Usage: greeter-pam.sh add|update|remove [ETC_FILE VENDOR_FILE]
#   add     install the check
#   update  refresh it, only if it's already installed
#   remove  put back what was there before
# /etc/pam.d/X overrides /usr/lib/pam.d/X.
set -eu
ETC=${2:-/etc/pam.d/plasmalogin}
VENDOR=${3:-/usr/lib/pam.d/plasmalogin}
SAVED=$ETC.pre-proximity
OURS='proximity-(unlock|login)'

ours() { [ -f "$ETC" ] && grep -qE "$OURS" "$ETC"; }
auth_rules() { sed -e 's/#.*//' "$1" | awk '$1 ~ /^-?(auth|@include)$/ { $1 = $1; print }'; }

case "${1:-}" in
remove)
    ours || exit 0
    if [ -f "$SAVED" ]; then mv "$SAVED" "$ETC"; else rm "$ETC"; fi  # rm: the vendor file applies again
    echo "Greeter PAM override removed"
    exit 0 ;;
update) ours || exit 0 ;;
add) ;;
*) echo "usage: $0 add|update|remove"; exit 2 ;;
esac

# Start from the user's own file if there is one, else from the vendor file.
if ours; then
    if [ -f "$SAVED" ]; then base=$SAVED; else base=$VENDOR; fi
elif [ -f "$ETC" ]; then base=$ETC
else base=$VENDOR; fi
[ -f "$base" ] || { echo "Login screen: $base not found; nothing changed."; exit 1; }

# The check lets you in without running the rules after it. With rules of your
# own (a second factor, a lockout) that would skip them, so leave those alone.
if [ "$base" != "$VENDOR" ] && [ "$(auth_rules "$base")" != "$(auth_rules "$VENDOR")" ]; then
    echo "Login screen: $base has its own auth rules, which a password-less login would skip."
    echo "Not changing it. The lock-screen part works without this."
    exit 1
fi

tmp=$ETC.proximity-new
trap 'rm -f "$tmp"' EXIT
awk '
    !done && /^auth[ \t]+include[ \t]+system-login/ {
        print "# proximity-unlock: password-less login while the paired Bluetooth device is near"
        print "auth        requisite   pam_nologin.so"
        print "auth        [success=done default=ignore]  pam_exec.so quiet /usr/local/lib/proximity-unlock/pam-check.sh"
        done=1
    }
    { print }
' "$base" > "$tmp"
grep -q pam-check.sh "$tmp" || { echo "Login screen: no 'auth include system-login' in $base; nothing changed."; exit 1; }
chmod 644 "$tmp"
if [ "$base" = "$ETC" ]; then cp -p "$ETC" "$SAVED"
elif [ -f "$ETC" ] && ! cmp -s "$ETC" "$tmp"; then
    # Changed since we wrote it: a vendor update, or edits of yours. Keep a copy.
    cp -p "$ETC" "$ETC.before-proximity-update"
    echo "Login screen: the previous $ETC is kept as $ETC.before-proximity-update"
fi
mv "$tmp" "$ETC"
echo "Greeter PAM override written to $ETC"
