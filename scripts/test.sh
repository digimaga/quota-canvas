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

# Single lists keep explicit targets and exclusions in sync for each split.
pytest_cmd=(.venv/bin/python -m pytest -q -p no:cacheprovider)
python_split_tests=(
    tests/test_gemini.py
    tests/test_codex_app_server.py
    tests/test_local.py
    tests/test_platform_support.py
    tests/test_refresh.py
    scripts/tests/test_scripts.py
)
pty_tests=(tests/test_claude_status_touch.py)
pty_rest_tests=(tests/test_claude_fallback.py tests/test_grok_usage_fallback.py)
orca_gate_tests=integrations/orca/test_orca_agent_gate.py::RuntimeGateTests
start Python "${pytest_cmd[@]}" --ignore=integrations/orca "${python_split_tests[@]/#/--ignore=}" "${pty_tests[@]/#/--ignore=}" "${pty_rest_tests[@]/#/--ignore=}"
start PythonSplit "${pytest_cmd[@]}" "${python_split_tests[@]}"
start PythonPty "${pytest_cmd[@]}" "${pty_tests[@]}"
start PythonPtyRest "${pytest_cmd[@]}" "${pty_rest_tests[@]}"
start Orca "${pytest_cmd[@]}" integrations/orca --deselect="${orca_gate_tests}::"
start OrcaGate "${pytest_cmd[@]}" "${orca_gate_tests}"
start Node node --test --test-reporter=tap integrations/pi/*.test.ts integrations/opencode/*.test.js
start Swift bash app/scripts/test.sh

result=0
for i in "${!pids[@]}"; do
    suite=${suites[$i]}
    log="$log_dir/$suite.log"
    if wait "${pids[$i]}"; then
        printf '[%s] passed\n' "$suite"
        case $suite in
            Python*|Orca*) tail -n 1 "$log" ;;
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
