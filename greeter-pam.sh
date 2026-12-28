#!/bin/sh
# Adds or removes the login-screen check. Used by install.sh and uninstall.sh.
# Usage: greeter-pam.sh add|update|remove [ETC_FILE VENDOR_FILE]
#   add     install the check
#   update  refresh it, only if it's active
#   remove  take it out again
# /etc/pam.d/X overrides /usr/lib/pam.d/X. Beside it:
#   X.pre-proximity     your own file from before the check, if you had one
#   X.proximity-base    what the check was added to, to notice later edits
set -eu
ETC=${2:-/etc/pam.d/plasmalogin}
VENDOR=${3:-/usr/lib/pam.d/plasmalogin}
SAVED=$ETC.pre-proximity
BASE=$ETC.proximity-base
live=$ETC.proximity-live
tmp=$ETC.proximity-new
trap 'rm -f "$live" "$tmp"' EXIT

active() { [ -f "$ETC" ] && grep -qE '^[^#]*pam_exec.*proximity-(unlock|login)/pam-check\.sh' "$ETC"; }
# The file without the lines this script adds.
strip() {
    awk '
        /^# proximity-(unlock|login):/ { mark = 1; next }
        mark && /^auth[ \t]+requisite[ \t]+pam_nologin\.so[ \t]*$/ { mark = 0; next }
        /pam_exec.*proximity-(unlock|login)\/pam-check\.sh/ { mark = 0; next }
        { mark = 0; print }
    ' "$1"
}
auth_rules() { sed -e 's/#.*//' "$1" | awk 'tolower($1) ~ /^-?(auth|@include)$/ { $1 = $1; print }'; }
# Copies to a name that's still free, so no earlier copy is lost.
keep_copy() {
    n=1
    while [ -e "$ETC.before-proximity-$n" ]; do n=$((n + 1)); done
    cp -p "$1" "$ETC.before-proximity-$n"
    echo "Login screen: a copy of $1 is kept as $ETC.before-proximity-$n"
}
# Makes $src the active file again, without the check.
put_back() {
    if [ "$src" = "$VENDOR" ]; then rm -f "$ETC"
    elif [ "$src" = "$SAVED" ]; then mv "$SAVED" "$ETC"
    else chmod 644 "$live"; mv "$live" "$ETC"; fi
    rm -f "$BASE"
}

case "${1:-}" in
add) ;;
update|remove) active || exit 0 ;;
*) echo "usage: $0 add|update|remove"; exit 2 ;;
esac

# What the check belongs on: the vendor's file or your own.
src=$VENDOR
if [ -f "$ETC" ]; then
    strip "$ETC" > "$live"
    if [ -f "$BASE" ]; then was=$BASE; else was=$VENDOR; fi
    if active && [ -f "$was" ] && cmp -s "$live" "$was"; then   # not edited since
        if [ -f "$SAVED" ]; then src=$SAVED; fi
    else
        src=$live
    fi
fi

if [ "$1" = remove ]; then
    if [ "$src" = "$live" ]; then echo "Login screen: $ETC was edited, so it stays, without the check"; fi
    put_back
    echo "Greeter PAM override removed"
    exit 0
fi

[ -f "$VENDOR" ] || { echo "Login screen: $VENDOR not found; nothing changed."; exit 1; }
# The check lets you in without running the rules after it. With rules of your
# own (a second factor, a lockout) that would skip them, so not on those.
if [ "$src" != "$VENDOR" ] && [ "$(auth_rules "$src")" != "$(auth_rules "$VENDOR")" ]; then
    echo "Login screen: your $ETC has its own auth rules, which a password-less login would skip."
    if active; then
        put_back
        echo "Login screen: the check was active there and has been removed; your rules apply again."
    else
        echo "Login screen: not changing it. The lock-screen part works without this."
    fi
    exit 1
fi

awk '
    !done && /^auth[ \t]+include[ \t]+system-login/ {
        print "# proximity-unlock: password-less login while the paired Bluetooth device is near"
        print "auth        requisite   pam_nologin.so"
        print "auth        [success=done default=ignore]  pam_exec.so quiet /usr/local/lib/proximity-unlock/pam-check.sh"
        done=1
    }
    { print }
' "$src" > "$tmp"
grep -q pam-check.sh "$tmp" || { echo "Login screen: no 'auth include system-login' in $src; nothing changed."; exit 1; }
chmod 644 "$tmp"
if [ "$src" = "$live" ]; then   # your own file: what "remove" puts back
    if [ -f "$SAVED" ] && ! cmp -s "$SAVED" "$live"; then keep_copy "$SAVED"; fi
    cp "$live" "$SAVED"
    chmod 644 "$SAVED"
fi
cp "$src" "$BASE"
chmod 644 "$BASE"
mv "$tmp" "$ETC"
echo "Greeter PAM override written to $ETC"
