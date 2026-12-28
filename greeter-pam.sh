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
part=$ETC.proximity-part
trap 'rm -f "$live" "$tmp" "$part"' EXIT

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
# Second factors that everything using the shared rules asks for. The check
# would skip those too.
shared_factor() {
    for f in system-login system-auth; do
        for d in "$(dirname "$ETC")" "$(dirname "$VENDOR")"; do
            if [ -f "$d/$f" ]; then
                if grep -qiE '^[[:blank:]]*-?auth[[:blank:]]+(required|requisite|\[[^]]*\])[[:blank:]]+[^#]*pam_(u2f|google_authenticator|oath|yubico|duo)\.so' "$d/$f"; then
                    echo "$d/$f"
                    return
                fi
                break   # /etc overrides the vendor's
            fi
        done
    done
}
# Never leaves half a file, e.g. on a full disk.
put() { cp "$1" "$part"; chmod 644 "$part"; mv "$part" "$2"; }
# Copies to a name that's still free, so no earlier copy is lost.
keep_copy() {
    n=1
    while [ -e "$ETC.before-proximity-$n" ]; do n=$((n + 1)); done
    cp -p "$1" "$part"
    mv "$part" "$ETC.before-proximity-$n"
    from=$1; if [ "$from" = "$live" ]; then from=$ETC; fi
    echo "Login screen: a copy of $from is kept as $ETC.before-proximity-$n"
}
# An earlier file of yours that isn't used any more must not come back later.
retire_saved() {
    [ -f "$SAVED" ] || return 0
    cmp -s "$SAVED" "$live" || keep_copy "$SAVED"
    rm -f "$SAVED"
}
# Makes $src the active file again, without the check.
put_back() {
    keep_lost
    if [ "$src" = "$SAVED" ]; then mv "$SAVED" "$ETC"
    elif [ "$src" = "$VENDOR" ] && [ -f "$VENDOR" ]; then rm -f "$ETC"
    else   # also when the vendor's file is gone: without any file nobody can log in
        if [ -z "$refuse" ]; then retire_saved; fi   # else it stays, so "add" goes on refusing
        chmod 644 "$live"; mv "$live" "$ETC"
    fi
    rm -f "$BASE"
}
same_auth() { [ "$(auth_rules "$1")" = "$(auth_rules "$2")" ]; }
# Whether $1 has a line that's in none of the other files.
has_own_lines() {
    f=$1; shift
    cat "$@" | grep -qvxFf /dev/stdin "$f"
}
# Rules that can keep someone out ("-" only means: no log if the module is missing).
login_rules() { sed -e 's/#.*//' "$1" | awk 'tolower($1) ~ /^-?(auth|account|@include)$/ && tolower($2) != "optional" { $1 = $1; print }'; }
# Prints those of $1 that are in none of the other files.
own_login() {
    f=$1; shift
    for o in "$@"; do login_rules "$o"; done > "$tmp"
    login_rules "$f" | grep -vxFf "$tmp" || true
}
# Installers before X.proximity-base always put the check on the vendor's file
# of that day, whatever yours was. Sets $src for such an install, and $lost if
# the active file isn't used and may have edits of yours.
# What's active now is never weakened: login rules only the active file has
# win. With rules only in the other one too, the check goes ($refuse).
old_install() {
    also=; if [ -f "$VENDOR" ]; then also=$VENDOR; fi
    if [ -f "$SAVED" ] && [ -z "$(auth_rules "$SAVED")" ]; then
        src=$live
        echo "Login screen: $SAVED has no auth rules (cut off?), so it's not used."
    elif [ -f "$SAVED" ]; then
        src=$SAVED
        if [ -n "$(own_login "$live" "$SAVED" $also)" ]; then
            src=$live
            if own_login "$SAVED" "$live" $also | grep -qiE '^-?(auth|@include)'; then refuse=yes; fi
        elif [ "$1" != remove ] && [ -n "$also" ] && same_auth "$SAVED" "$VENDOR" && has_own_lines "$live" "$VENDOR" "$SAVED"; then
            src=$live
        fi
        if [ "$src" = "$live" ]; then
            echo "Login screen: $ETC has lines of its own, so it's used, not your earlier $SAVED."
            echo "Login screen: rules that are only in that earlier file are NOT active."
        fi
    elif [ -n "$also" ] && same_auth "$live" "$VENDOR" && ! has_own_lines "$live" "$VENDOR"; then
        src=$VENDOR
    else
        src=$live
        if [ -n "$also" ] && [ "$1" != remove ]; then
            echo "Login screen: $ETC has lines that $VENDOR doesn't, so it's treated as your own file."
            echo "Login screen: if you never edited it, delete it and run install.sh --greeter again."
        fi
    fi
    if [ "$src" != "$live" ] && ! cmp -s "$live" "$src" && ! cmp -s "$live" "$VENDOR"; then lost=yes; fi
}
keep_lost() {
    [ -n "$lost" ] || return 0
    keep_copy "$live"
    echo "Login screen: that's the file active until now; edits you made to it are only in that copy."
    lost=
}

case "${1:-}" in
add) ;;
update|remove) active || exit 0 ;;
*) echo "usage: $0 add|update|remove"; exit 2 ;;
esac

# What the check belongs on: the vendor's file or your own.
src=$VENDOR; lost=; refuse=
if [ -f "$ETC" ]; then
    strip "$ETC" > "$live"
    if active && [ ! -f "$BASE" ]; then old_install "$1"
    elif active && cmp -s "$live" "$BASE"; then   # not edited since
        if [ -f "$SAVED" ]; then src=$SAVED
        elif grep -q '^# proximity-unlock:.*your own file' "$ETC"; then src=$live; fi
    else
        src=$live
    fi
fi

if [ "$1" = remove ]; then
    if [ "$src" = "$live" ]; then echo "Login screen: $ETC was edited, so it stays, without the check"
    elif [ "$src" = "$VENDOR" ] && [ ! -f "$VENDOR" ]; then echo "Login screen: $VENDOR is gone, so $ETC stays, without the check"; fi
    if [ -n "$refuse" ]; then echo "Login screen: $SAVED is your file from before, with auth rules that aren't active. To use it: mv $SAVED $ETC"; fi
    put_back
    echo "Greeter PAM override removed"
    exit 0
fi

unchanged() {
    echo "Login screen: $1; nothing changed."
    if active; then echo "Login screen: the password-less login there is still ON, as it was. To take it out: install.sh --no-greeter"; fi
    exit 1
}
if [ ! -f "$VENDOR" ]; then
    # Nothing to compare your login rules with, so the check can't stay either.
    if active; then
        put_back
        echo "Login screen: $VENDOR not found, so the password-less login there has been taken out."
        exit 1
    fi
    unchanged "$VENDOR not found"
fi
# The check lets you in without running the rules after it. With rules of your
# own (a second factor, a lockout) that would skip them, so not on those.
# A file of yours that an old install replaced, with auth rules that aren't active.
if ! active && [ -f "$SAVED" ] && ! same_auth "$SAVED" "$VENDOR"; then refuse=yes; fi
why=; factor=$(shared_factor)
if [ -n "$factor" ]; then why="$factor asks for a second factor"
elif [ -n "$refuse" ]; then why="$SAVED, your earlier file, has login rules of its own (delete it if you don't need them)"
elif [ "$src" != "$VENDOR" ] && ! same_auth "$src" "$VENDOR"; then why="your $ETC has its own auth rules"; fi
if [ -n "$why" ]; then
    echo "Login screen: $why."
    echo "Login screen: a password-less login would skip that."
    if active; then
        put_back
        echo "Login screen: the check was active there and has been removed. The password is asked for again."
    else
        echo "Login screen: not changing it. The lock-screen part works without this."
    fi
    exit 1
fi

own=; if [ "$src" != "$VENDOR" ]; then own=" (added to your own file)"; fi
awk -v own="$own" '
    !done && /^auth[ \t]+include[ \t]+system-login/ {
        print "# proximity-unlock: password-less login while the paired Bluetooth device is near" own
        print "auth        requisite   pam_nologin.so"
        print "auth        [success=done default=ignore]  pam_exec.so quiet /usr/local/lib/proximity-unlock/pam-check.sh"
        done=1
    }
    { print }
' "$src" > "$tmp"
grep -q pam-check.sh "$tmp" || unchanged "no 'auth include system-login' in $src"
chmod 644 "$tmp"
keep_lost
if [ "$src" = "$live" ]; then   # your own file: what "remove" puts back
    if [ -f "$SAVED" ] && ! cmp -s "$SAVED" "$live"; then keep_copy "$SAVED"; fi
    put "$live" "$SAVED"   # before $BASE: without it this file would pass for the vendor's
elif [ "$src" = "$VENDOR" ]; then retire_saved
fi
put "$src" "$BASE"
mv "$tmp" "$ETC"
echo "Greeter PAM override written to $ETC"
