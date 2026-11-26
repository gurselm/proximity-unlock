#!/bin/sh
# Runs all tests. No root, no Bluetooth: hardware, sessions and clocks are faked.
# Usage: tests/run.sh [-v]   (-v prints every check, not just failures)
cd "$(dirname "$0")" || exit 1
verbose=no; [ "${1:-}" = -v ] && verbose=yes
total=0 failed=0
for t in test_*.py test_*.sh; do
    case "$t" in *.py) cmd="python3 -I $t" ;; *) cmd="sh $t" ;; esac
    out=$($cmd 2>&1); rc=$?
    pass=$(printf '%s\n' "$out" | grep -c '^PASS')
    fail=$(printf '%s\n' "$out" | grep -c '^FAIL')
    total=$((total + pass + fail))
    if [ $rc -ne 0 ] || [ "$fail" -gt 0 ]; then
        failed=$((failed + 1))
        echo "FAILED $t ($pass passed, $fail failed, exit $rc)"
        printf '%s\n' "$out" | grep -E '^FAIL|Error|Traceback' | sed 's/^/    /'
    else
        echo "ok     $t ($pass checks)"
    fi
    [ $verbose = yes ] && printf '%s\n' "$out" | grep -E '^(PASS|FAIL)' | sed 's/^/    /'
done
echo "$total checks, $failed failing file(s)"
[ $failed -eq 0 ]
