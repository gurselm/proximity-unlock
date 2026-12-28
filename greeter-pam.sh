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
# An earlier file of yours that isn't used any more must not come back later.
retire_saved() {
    [ -f "$SAVED" ] || return 0
    cmp -s "$SAVED" "$live" || keep_copy "$SAVED"
    rm -f "$SAVED"
}
# Makes $src the active file again, without the check.
put_back() {
    if [ "$src" = "$SAVED" ]; then mv "$SAVED" "$ETC"
    elif [ "$src" = "$VENDOR" ] && [ -f "$VENDOR" ]; then rm -f "$ETC"
    else   # also when the vendor's file is gone: without any file nobody can log in
        retire_saved
        chmod 644 "$live"; mv "$live" "$ETC"
    fi
    rm -f "$BASE"
}
same_auth() { [ "$(auth_rules "$1")" = "$(auth_rules "$2")" ]; }
# Installers before X.proximity-base always put the check on the vendor's file
# of that day, whatever yours was. Sets $src for such an install.
old_install() {
    if [ -f "$SAVED" ]; then
        src=$SAVED
        [ -f "$VENDOR" ] || return 0
        # Rules you added to the active file since count, unless the saved one has its own.
        if same_auth "$SAVED" "$VENDOR" && ! same_auth "$live" "$VENDOR"; then src=$live
        elif ! cmp -s "$live" "$VENDOR"; then keep_copy "$live"; fi
    elif [ -f "$VENDOR" ] && same_auth "$live" "$VENDOR" && ! grep -qvxFf "$VENDOR" "$live"; then
        src=$VENDOR   # nothing in it that the vendor's file doesn't have
    else
        src=$live
        echo "Login screen: $ETC has lines that $VENDOR doesn't, so it's treated as your own file."
        echo "Login screen: if you never edited it, delete it and run install.sh --greeter again."
    fi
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
    if active && [ ! -f "$BASE" ]; then old_install
    elif active && cmp -s "$live" "$BASE"; then   # not edited since
        if [ -f "$SAVED" ]; then src=$SAVED; fi
    else
        src=$live
    fi
fi

if [ "$1" = remove ]; then
    if [ "$src" = "$live" ]; then echo "Login screen: $ETC was edited, so it stays, without the check"
    elif [ "$src" = "$VENDOR" ] && [ ! -f "$VENDOR" ]; then echo "Login screen: $VENDOR is gone, so $ETC stays, without the check"; fi
    put_back
    echo "Greeter PAM override removed"
    exit 0
fi

unchanged() {
    echo "Login screen: $1; nothing changed."
    if active; then echo "Login screen: the password-less login there is still ON, as it was. To take it out: install.sh --no-greeter"; fi
    exit 1
}
[ -f "$VENDOR" ] || unchanged "$VENDOR not found"
# The check lets you in without running the rules after it. With rules of your
# own (a second factor, a lockout) that would skip them, so not on those.
if [ "$src" != "$VENDOR" ] && ! same_auth "$src" "$VENDOR"; then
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
grep -q pam-check.sh "$tmp" || unchanged "no 'auth include system-login' in $src"
chmod 644 "$tmp"
if [ "$src" = "$live" ]; then   # your own file: what "remove" puts back
    if [ -f "$SAVED" ] && ! cmp -s "$SAVED" "$live"; then keep_copy "$SAVED"; fi
    cp "$live" "$SAVED"
    chmod 644 "$SAVED"
elif [ "$src" = "$VENDOR" ]; then retire_saved
fi
cp "$src" "$BASE"
chmod 644 "$BASE"
mv "$tmp" "$ETC"
echo "Greeter PAM override written to $ETC"
