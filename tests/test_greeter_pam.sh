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
run remove; [ -z "$(find "$T" -name 'etc*')" ]; check "remove: vendor file applies again, nothing left behind" $?

# edits made after installing
run add; echo 'session required pam_mine.so' >> "$T/etc"; run update; run update
grep -q pam_mine.so "$T/etc" && grep -q pam-check.sh "$T/etc"; check "later edit: kept by an update" $?
run remove; grep -q pam_mine.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"; check "later edit: kept by remove" $?
reset; run add; echo 'session required pam_mine.so' >> "$T/etc"; run remove
grep -q pam_mine.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"; check "later edit: kept by remove without an update" $?
reset; run add; sed -i '1a AUTH required pam_u2f.so' "$T/etc"; run update
[ $? -ne 0 ] && grep -q pam_u2f.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"
check "second factor added later: it stays, the check goes" $?
reset; run add; sed -i '/pam-check.sh/s/^/#/' "$T/etc"; cp "$T/etc" "$T/mine"; run update; cmp -s "$T/etc" "$T/mine"
check "check commented out by hand: update leaves it off" $?

# the user's own file, same auth rules, one session rule of their own
reset; { sed 's/  */ /g' "$T/vendor"; echo 'session required pam_mine.so'; } > "$T/etc"; cp "$T/etc" "$T/mine"
run add; grep -q pam-check.sh "$T/etc" && grep -q pam_mine.so "$T/etc"; check "own file: check added, own rule kept" $?
run add; run update; grep -q pam_mine.so "$T/etc"; check "own file: still kept after reinstalling" $?
run remove; cmp -s "$T/etc" "$T/mine" && [ ! -e "$T/etc.pre-proximity" ]; check "own file: restored exactly" $?

# the user's own auth rules (second factor) must not be bypassed
reset; { cat "$T/vendor"; echo 'auth required pam_u2f.so'; } > "$T/etc"; cp "$T/etc" "$T/mine"
run add; [ $? -ne 0 ] && cmp -s "$T/etc" "$T/mine" && [ ! -e "$T/etc.pre-proximity" ]; check "own auth rules: refused, file untouched" $?
# an older installer put the check on the vendor file and saved the user's own
mv "$T/etc" "$T/etc.pre-proximity"
sed '/^auth .*system-login/i # proximity-unlock: password-less login\nauth        requisite   pam_nologin.so\nauth        [success=done default=ignore]  pam_exec.so quiet /usr/local/lib/proximity-unlock/pam-check.sh' "$T/vendor" > "$T/etc"
run update; [ $? -ne 0 ] && cmp -s "$T/etc" "$T/mine" && grep -q "has been removed" "$T/out"
check "old install over own auth rules: the user's file is back" $?
OWN='auth required pam_u2f.so'
old_install() {   # $1: a rule in the user's saved file, or nothing
    reset; cp "$T/vendor.orig" "$T/vendor"
    if [ -n "$1" ]; then { cat "$T/vendor"; echo "$1"; } > "$T/etc.pre-proximity"; cp "$T/etc.pre-proximity" "$T/mine"; fi
    sed '/^auth .*system-login/i # proximity-unlock: password-less login\nauth        requisite   pam_nologin.so\nauth        [success=done default=ignore]  pam_exec.so quiet /usr/local/lib/proximity-unlock/pam-check.sh' "$T/vendor" > "$T/etc"
}
for how in vendor live auth; do for cmd in update remove; do
    old_install "$OWN"
    case $how in
        vendor) echo '-session optional pam_new.so' >> "$T/vendor" ;;
        live) echo 'session optional pam_mine.so' >> "$T/etc" ;;
        auth) echo 'auth optional pam_new.so' >> "$T/vendor" ;;
    esac
    run $cmd; cmp -s "$T/etc" "$T/mine"; check "old install over own second factor, changed since ($how): $cmd restores it" $?
done; done
old_install 'session optional pam_first.so'; echo "$OWN" >> "$T/etc"; run update
grep -q pam_u2f.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"; check "old install, second factor added to the active file: it stays, the check goes" $?
old_install ''; echo "$OWN" >> "$T/etc"; run update
grep -q pam_u2f.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"; check "same without a saved file" $?
old_install ''; echo '-session optional pam_new.so' >> "$T/vendor"; run update; grep -q pam_new.so "$T/etc" && grep -q pam-check.sh "$T/etc"
check "old install: a changed vendor file is picked up" $?
echo '-session optional pam_new2.so' >> "$T/vendor"; run update; grep -q pam_new2.so "$T/etc"; check "...and the next change too" $?
run remove; [ -z "$(find "$T" -name 'etc*' ! -name '*.before-proximity-*')" ]; check "...and remove leaves only the copy" $?
old_install ''; echo 'session optional pam_mine.so' >> "$T/etc"; run update; grep -q pam_mine.so "$T/etc" && grep -q "treated as your own" "$T/out"
check "old install, unknown line in the active file: kept, and said so" $?
old_install 'session optional pam_first.so'; echo 'account required pam_access.so' >> "$T/etc"; run update
grep -q pam_access.so "$T/etc" && grep -q pam-check.sh "$T/etc" && grep -q pam_first.so "$T"/etc.before-proximity-1 && grep -q "lines of its own" "$T/out"
check "old install with a saved file: a later edit of the active file stays active" $?
old_install 'session optional pam_first.so'; run update; grep -q pam_first.so "$T/etc" && grep -q pam-check.sh "$T/etc"
check "old install with a saved file, not edited: the saved one is used again" $?
old_install 'session optional pam_first.so'; echo "$OWN" >> "$T/etc"; mv "$T/vendor" "$T/v"; run remove; mv "$T/v" "$T/vendor"
grep -q pam_u2f.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"; check "same without a vendor file: a second factor added later stays" $?
old_install "$OWN"; mv "$T/vendor" "$T/v"; run remove; mv "$T/v" "$T/vendor"; cmp -s "$T/etc" "$T/mine"
check "...and one in the saved file comes back" $?
old_install ''; sed -i '/^session/d' "$T/etc"; echo '# x' >> "$T/vendor"; run update; grep -q "only in that copy" "$T/out" && [ -f "$T/etc.before-proximity-1" ]
check "old install, a line deleted from the active file: a copy is kept" $?
cp "$T/vendor.orig" "$T/vendor"
reset; { cat "$T/vendor"; echo 'account required pam_access.so'; } > "$T/etc"; cp "$T/etc" "$T/mine"; run add; rm "$T/etc.pre-proximity"; run update
grep -q pam_access.so "$T/etc" && grep -q pam-check.sh "$T/etc"; check "own file, its saved copy deleted: still kept by an update" $?
rm "$T/etc.pre-proximity"; run remove; cmp -s "$T/etc" "$T/mine"; check "...and by remove" $?
reset; run add; sed -i 's/pam_kwallet5/pam_kwallet6/' "$T/vendor"; run update; grep -q pam_kwallet6 "$T/etc" && ! grep -q pam_kwallet5 "$T/etc"
check "a line changed in the vendor file is picked up" $?
cp "$T/vendor.orig" "$T/vendor"

reset; run add; mv "$T/vendor" "$T/v"; run remove; [ -f "$T/etc" ] && ! grep -q pam-check.sh "$T/etc" && grep -q system-login "$T/etc"
check "vendor file gone: remove never leaves you without a PAM file" $?
for cmd in add update; do
    old_install "$OWN"; rm "$T/vendor"; run $cmd; [ $? -ne 0 ] && cmp -s "$T/etc" "$T/mine"
    check "vendor file gone, second factor in the saved file: $cmd takes the check out" $?
    old_install ''; echo "$OWN" >> "$T/etc"; rm "$T/vendor"; run $cmd; [ $? -ne 0 ] && grep -q pam_u2f.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"
    check "vendor file gone, second factor in the active file: $cmd takes the check out" $?
    reset; cp "$T/vendor.orig" "$T/vendor"; run add; echo "$OWN" >> "$T/etc"; rm "$T/vendor"; run $cmd; [ $? -ne 0 ] && grep -q pam_u2f.so "$T/etc" && ! grep -q pam-check.sh "$T/etc"
    check "same on a new install: $cmd" $?
done
for gone in no yes; do   # your file was written by hand, the vendor's changed a line since
    old_install 'account required pam_access.so'; sed -i '/^session/d' "$T/etc.pre-proximity"; cp "$T/etc.pre-proximity" "$T/mine"
    if [ $gone = yes ]; then rm "$T/vendor"; else sed -i 's/^session .*/session include system-new/' "$T/vendor"; fi
    run remove; cmp -s "$T/etc" "$T/mine"; check "old install: remove brings your own file back (vendor file gone: $gone)" $?
done
cp "$T/vendor.orig" "$T/vendor"
# login rules added to the active file of an old install are never dropped
for rule in "$OWN" 'account required pam_access.so'; do for saved in 'session optional pam_first.so' 'auth optional pam_faildelay.so' 'auth required pam_oath.so'; do
for cmd in add update remove; do for gone in no yes; do
    old_install "$saved"; echo "$rule" >> "$T/etc"; if [ $gone = yes ]; then rm "$T/vendor"; fi
    run $cmd; ok=1; grep -qF "$rule" "$T/etc" && grep -q "NOT active" "$T/out" && grep -qF "$saved" "$T"/etc.*pro* "$T/etc" && ok=0
    case "$cmd$rule$saved" in *u2f*|*oath*|remove*) if grep -q pam-check.sh "$T/etc"; then ok=1; fi ;; esac
    check "old install, '$rule' added, '$saved' saved, vendor gone: $gone: $cmd keeps it" $ok
done; done; done; done
old_install "$OWN"; echo 'account required pam_access.so' >> "$T/etc"; run update; run add; [ $? -ne 0 ] && ! grep -q pam-check.sh "$T/etc"
check "second factor only in the saved file: adding again is refused too" $?
rm "$T/etc.pre-proximity"; run add; grep -q pam-check.sh "$T/etc"; check "...until you delete that file" $?
for cmd in update remove; do   # never edited: only the vendor's file changed, or yours is quite different
    old_install "$OWN"; sed -i '/kwallet/d' "$T/etc.pre-proximity"; cp "$T/etc.pre-proximity" "$T/mine"; sed -i 's/kwallet5/kwallet6/' "$T/vendor"
    run $cmd; cmp -s "$T/etc" "$T/mine"; check "old install, an optional vendor rule changed since: $cmd brings your second factor back" $?
    old_install ''; printf 'auth required pam_unix.so\n%s\n' "$OWN" > "$T/etc.pre-proximity"; cp "$T/etc.pre-proximity" "$T/mine"
    run $cmd; cmp -s "$T/etc" "$T/mine"; check "old install, your file written by hand: $cmd brings it back" $?
done
for rule in '-auth required pam_u2f.so' '-account required pam_access.so'; do
    old_install 'session optional pam_first.so'; echo "$rule" >> "$T/etc"; run remove; grep -qF -e "$rule" "$T/etc"; check "old install, '$rule' added: remove keeps it" $?
done
old_install '-auth required pam_u2f.so'; echo 'account required pam_access.so' >> "$T/etc"; run update; run add; [ $? -ne 0 ] && ! grep -q pam-check.sh "$T/etc"
check "'-auth required' only in the saved file: refused" $?
old_install 'account required pam_time.so'; echo 'account required pam_access.so' >> "$T/etc"; run update
grep -q pam_access.so "$T/etc" && grep -q pam-check.sh "$T/etc" && grep -q "NOT active" "$T/out"; check "account rules in both files: no refusal, as the check doesn't skip those" $?
old_install "$OWN"; echo 'account required pam_access.so' >> "$T/etc"; run remove; grep -q "To use it: mv" "$T/out" && [ -f "$T/etc.pre-proximity" ]
check "remove says how to get an earlier second factor back" $?
old_install ''; rm "$T/vendor"; run update; ! grep -q "delete it" "$T/out" && [ -f "$T/etc" ]; check "vendor file gone: no advice to delete the only file" $?
old_install 'session optional pam_first.so'; printf '#%%PAM-1.0\n# cut' > "$T/etc.pre-proximity"; run remove; grep -q system-login "$T/etc" && ! grep -q pam-check.sh "$T/etc"
check "saved file cut off: never put in place" $?
# the disk fills up while writing any one file: running again must end well
mkdir "$T/bin"
printf '#!/bin/sh\nfor to; do :; done\nif [ "$(cat "%s/left")" = 0 ]; then echo x > "%s/left"; head -c 40 "$1" > "$to"; exit 1; fi\nl=$(cat "%s/left"); [ "$l" = x ] || echo $((l-1)) > "%s/left"\nexec %s "$@"\n' "$T" "$T" "$T" "$T" "$(command -v cp)" > "$T/bin/cp"
chmod +x "$T/bin/cp"; bad=0; hit=0
for n in 0 1 2; do for cmd in update remove; do
    old_install ''; echo 'session optional pam_mine.so' >> "$T/etc"
    echo $n > "$T/left"; PATH=$T/bin:$PATH run update; if [ "$(cat "$T/left")" = x ]; then hit=$((hit+1)); fi
    run $cmd; grep -q 'auth.*system-login' "$T/etc" && grep -q pam_mine.so "$T/etc" || bad=1
done; done
[ $bad = 0 ] && [ $hit -ge 4 ]; check "disk full while writing: no cut-off file ever gets active" $?
cp "$T/vendor.orig" "$T/vendor"
for f in system-login system-auth; do
    reset; run add; echo 'auth required pam_u2f.so cue' > "$T/$f"; run update; [ $? -ne 0 ] && [ ! -e "$T/etc" ]; r=$?
    run add; [ $? -ne 0 ] && [ ! -e "$T/etc" ] && [ $r = 0 ]; check "second factor in $f: refused, and an active check is taken out" $?
    printf '#auth required pam_u2f.so\nauth sufficient pam_u2f.so\nauth required pam_unix.so\n' > "$T/$f"; run add; check "...but not for one that's off or optional" $?
    rm "$T/$f"
done
reset; { cat "$T/vendor"; echo 'session required pam_old.so'; } > "$T/etc"; run add; rm "$T/etc"; run add; run update; ! grep -q pam_old.so "$T/etc" && grep -q pam_old.so "$T"/etc.before-proximity-*
check "a file you deleted doesn't come back with an update" $?
reset; run add; sed -i 's/include     system-login/substack system-login/' "$T/vendor"; run update; [ $? -ne 0 ] && grep -q "still ON" "$T/out"
check "not refreshed but still active: says so" $?
cp "$T/vendor.orig" "$T/vendor"
reset; { cat "$T/vendor"; echo "$OWN"; } > "$T/etc"
echo '# see proximity-login' >> "$T/etc"; cp "$T/etc" "$T/mine"
run remove; cmp -s "$T/etc" "$T/mine"; check "remove leaves a file without our check alone" $?
reset; printf 'auth required pam_unix.so\n' > "$T/vendor"; run add; [ $? -ne 0 ] && [ ! -e "$T/etc" ]
check "unknown vendor layout: refused, nothing written" $?
[ ! -e "$T/etc.proximity-new" ] && [ ! -e "$T/etc.proximity-live" ]; check "no temp files left" $?
grep -q '^GREETER=update' "$HERE/../install.sh"; check "install.sh: login screen is opt-in" $?
exit $fails
