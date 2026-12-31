#!/bin/bash
set -e
cd "$(dirname "${BASH_SOURCE[0]}")/.."

log_dir=$(mktemp -d "${TMPDIR:-/tmp}/quota-canvas-tests.XXXXXXXX")
trap 'rm -rf -- "$log_dir"' EXIT

# Give each check its own process group so cancellation reaches its subprocesses.
set -m
pids=()
suites=()

interrupt() {
    trap '' HUP INT TERM
    for pid in "${pids[@]}"; do
        kill -TERM -- "-$pid" 2>/dev/null || true
    done
    wait || true
    exit "$1"
}

trap 'interrupt 129' HUP
trap 'interrupt 130' INT
trap 'interrupt 143' TERM

start() {
    local suite=$1
    shift
    "$@" </dev/null >"$log_dir/$suite.log" 2>&1 &
    pids+=("$!")
    suites+=("$suite")
}

# Keep the slow CLI process tests on one lane, with a single list for both invocations.
cli_tests=(tests/test_claude_status_touch.py tests/test_claude_fallback.py tests/test_grok_usage_fallback.py)
start Python .venv/bin/python -m pytest -q -p no:cacheprovider --ignore=integrations/orca "${cli_tests[@]/#/--ignore=}"
start PythonPty .venv/bin/python -m pytest -q -p no:cacheprovider "${cli_tests[@]}"
start Orca .venv/bin/python -m pytest -q -p no:cacheprovider integrations/orca
start Node node --test --test-reporter=tap integrations/pi/*.test.ts integrations/opencode/*.test.js
start Swift bash app/scripts/test.sh

result=0
for i in "${!pids[@]}"; do
    suite=${suites[$i]}
    log="$log_dir/$suite.log"
    if wait "${pids[$i]}"; then
        printf '[%s] passed\n' "$suite"
        case $suite in
            Python|PythonPty|Orca) tail -n 1 "$log" ;;
            Node) sed -nE '/^# (tests|pass|skipped) [0-9]+$/p' "$log" ;;
            Swift) sed -nE '/^(Localization keys match|View wiring checks|Regression checks):/p' "$log" ;;
        esac
    else
        printf '[%s] failed (exit %s)\n' "$suite" "$?" >&2
        cat "$log" >&2
        result=1
    fi
done
exit "$result"
