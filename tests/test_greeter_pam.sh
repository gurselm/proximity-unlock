#!/bin/sh
# Tests greeter-pam.sh on files in a temp dir. No root, touches nothing real.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/proximity-pam-test.XXXXXX")
trap 'rm -rf "$T"' EXIT
fails=0
check() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; fails=1; fi; }
run() { sh "$HERE/../greeter-pam.sh" "$1" "$T/etc" "$T/vendor" >"$T/out" 2>&1; }
reset() { rm -f "$T"/etc*; }
printf '#%%PAM-1.0\nauth        include     system-login\n-auth       optional    pam_kwallet5.so\nsession     include     system-login\n' > "$T/vendor"
cp "$T/vendor" "$T/vendor.orig"

run update; [ ! -e "$T/etc" ]; check "update without an earlier opt-in adds nothing" $?
run add; grep -q pam-check.sh "$T/etc"; check "add: check installed" $?
[ "$(grep -n pam-check.sh "$T/etc" | cut -d: -f1)" -lt "$(grep -n 'include.*system-login' "$T/etc" | head -1 | cut -d: -f1)" ]
check "add: check comes before the password rules" $?
cp "$T/etc" "$T/first"; run add; run update; cmp -s "$T/etc" "$T/first"; check "adding again changes nothing" $?
echo 'session optional pam_new.so' >> "$T/vendor"; run update; grep -q pam_new.so "$T/etc"
check "update picks up a changed vendor file" $?
cp "$T/vendor.orig" "$T/vendor"; run update
echo '# my later edit' >> "$T/etc"; cp "$T/etc" "$T/edited"; run update
cmp -s "$T/edited" "$T/etc.before-proximity-update" && grep -q "is kept as" "$T/out"
check "edits made after installing are kept in a copy" $?
run remove; [ ! -e "$T/etc" ]; check "remove: vendor file applies again" $?

# the user's own file, same auth rules, one session rule of their own
reset; { sed 's/  */ /g' "$T/vendor"; echo 'session required pam_mine.so'; } > "$T/etc"; cp "$T/etc" "$T/mine"
run add; grep -q pam-check.sh "$T/etc" && grep -q pam_mine.so "$T/etc"; check "own file: check added, own rule kept" $?
run add; run update; grep -q pam_mine.so "$T/etc"; check "own file: still kept after reinstalling" $?
run remove; cmp -s "$T/etc" "$T/mine" && [ ! -e "$T/etc.pre-proximity" ]; check "own file: restored exactly" $?

# the user's own auth rules (second factor) must not be bypassed
reset; { cat "$T/vendor"; echo 'auth required pam_u2f.so'; } > "$T/etc"; cp "$T/etc" "$T/mine"
run add; [ $? -ne 0 ] && cmp -s "$T/etc" "$T/mine" && [ ! -e "$T/etc.pre-proximity" ]; check "own auth rules: refused, file untouched" $?
run remove; cmp -s "$T/etc" "$T/mine"; check "remove leaves a file without our check alone" $?
reset; printf 'auth required pam_unix.so\n' > "$T/vendor"; run add; [ $? -ne 0 ] && [ ! -e "$T/etc" ]
check "unknown vendor layout: refused, nothing written" $?
[ -z "$(ls "$T" | grep proximity-new)" ]; check "no temp files left" $?
grep -q '^GREETER=update' "$HERE/../install.sh"; check "install.sh: login screen is opt-in" $?
exit $fails
