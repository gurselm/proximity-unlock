#!/bin/sh
# Tests pam-check.sh (the greeter's password-less login check) on a copy whose
# paths point into a temp dir. Runs as a normal user, touches nothing real.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d "${TMPDIR:-/tmp}/proximity-pam-test.XXXXXX")
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/run" "$T/home/.config/proximity-unlock"
printf '[proximity]\nuser = tester\n' > "$T/conf"

# Same script, but: temp paths, state owned by us instead of root, no syslog.
sed -e "s|^CONF=.*|CONF=$T/conf|" \
    -e "s|^RUN=.*|RUN=$T/run|" \
    -e "s|/etc/proximity-unlock.disabled|$T/kill|" \
    -e "s|^home=.*|home=$T/home|" \
    -e "s|= 0 \] \|\| exit 1|= $(id -u) ] \|\| exit 1|" \
    -e "s|^logger .*|true|" \
    "$HERE/../pam-check.sh" > "$T/check.sh"
if grep -qE '/etc/|/run/|^logger| = 0 \]' "$T/check.sh"; then
    echo "FAIL could not retarget pam-check.sh (did its paths change?)"; exit 1
fi

fails=0 passes=0
expect() {  # expect <0|1> <name> [VAR=value ...]
    want=$1 name=$2; shift 2
    env -i PATH="$PATH" PAM_USER=tester PAM_RHOST= PAM_SERVICE=plasmalogin "$@" sh "$T/check.sh"
    got=$([ $? -eq 0 ] && echo 0 || echo 1)
    if [ "$got" = "$want" ]; then passes=$((passes + 1)); echo "PASS $name"
    else fails=$((fails + 1)); echo "FAIL $name (exit $got, wanted $want)"; fi
}
state() { echo "$1 $2 ${3:-ok}" > "$T/run/state"; }
now=$(date +%s)

expect 1 "no state file -> password"
state allowed "$now";            expect 0 "allowed + fresh -> login"
[ -s "$T/run/pam-login" ] && { passes=$((passes + 1)); echo "PASS login stamps pam-login"; } \
                         || { fails=$((fails + 1)); echo "FAIL login stamps pam-login"; }
state allowed $((now - 30));     expect 1 "allowed but stale (daemon dead) -> password"
state allowed $((now + 600));    expect 1 "time in the future (clock set back) -> password"
state allowed "";                expect 1 "no time -> password"
state allowed soon;              expect 1 "time is not a number -> password"
state denied "$now" away;        expect 1 "denied -> password"
state allowed "$now";            expect 1 "other user -> password" PAM_USER=someone
state allowed "$now";            expect 1 "remote login -> password" PAM_RHOST=10.0.0.5
touch "$T/kill";                 expect 1 "system kill switch -> password"; rm "$T/kill"
touch "$T/home/.config/proximity-unlock/disabled"
                                 expect 1 "user kill switch -> password"
rm "$T/home/.config/proximity-unlock/disabled"
                                 expect 0 "kill switch removed -> login"

echo "pam: $passes passed, $fails failed"
[ "$fails" -eq 0 ]
