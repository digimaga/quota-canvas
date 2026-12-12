#!/bin/bash
# Run `quota-canvas run` at login and keep it running (LaunchAgent, no sudo).
# Headless: ./scripts/install-agent.sh --no-screen
# Uninstall: ./scripts/install-agent.sh [--no-screen] --uninstall
set -euo pipefail

LABEL=com.digimaga.quota-canvas
headless=false
uninstall=false
for arg in "$@"; do
    case "$arg" in
        --no-screen) headless=true ;;
        --uninstall) uninstall=true ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done
if "$headless"; then LABEL="$LABEL-headless"; fi
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
LOGDIR="$HOME/Library/Logs/quota-canvas"

# A missing service is different from an error querying launchd.
stop_agent() {
    local status
    if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
        if ! launchctl bootout "gui/$(id -u)/$LABEL"; then
            echo "failed to stop $LABEL; definition retained" >&2
            return 1
        fi
        was_loaded=true
    else
        status=$?
        if [[ $status -ne 113 ]]; then
            echo "failed to query $LABEL (launchctl print: $status)" >&2
            return 1
        fi
        was_loaded=false
    fi
}

if "$uninstall"; then
    stop_agent
    rm -f "$PLIST"
    echo "removed $LABEL"
    exit 0
fi

mkdir -p "$LOGDIR" "$(dirname "$PLIST")"
xml_escape() {
    printf '%s' "$1" | sed -e 's/\&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}
repo_xml="$(xml_escape "$REPO")"
log_xml="$(xml_escape "$LOGDIR")"
temp_plist="$(mktemp "$(dirname "$PLIST")/.${LABEL}.XXXXXX")"
backup_plist=""
trap 'rm -f "$temp_plist"; if [[ -n "$backup_plist" ]]; then rm -f "$backup_plist"; fi' EXIT
headless_arg=""
out_log=out.log
err_log=err.log
if "$headless"; then
    headless_arg='<string>--no-screen</string>'
    out_log=headless.out.log
    err_log=headless.err.log
fi
cat > "$temp_plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$repo_xml/.venv/bin/quota-canvas</string>
        $headless_arg
        <string>run</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ThrottleInterval</key><integer>30</integer>
    <key>StandardOutPath</key><string>$log_xml/$out_log</string>
    <key>StandardErrorPath</key><string>$log_xml/$err_log</string>
</dict>
</plist>
EOF
plutil -lint "$temp_plist"
if [[ -e "$PLIST" ]]; then
    backup_plist="$(mktemp "$(dirname "$PLIST")/.${LABEL}.backup.XXXXXX")"
    cp -p "$PLIST" "$backup_plist"
fi
stop_agent
restore_agent() {
    if [[ -n "$backup_plist" ]]; then
        if ! mv -f "$backup_plist" "$PLIST"; then
            echo "recovery failed: old definition retained at $backup_plist" >&2
            backup_plist=""
            return 1
        fi
        backup_plist=""
        if "$was_loaded" && ! launchctl bootstrap "gui/$(id -u)" "$PLIST"; then
            echo "recovery failed: could not register old definition for $LABEL" >&2
            return 1
        fi
    else
        rm -f "$PLIST"
        if "$was_loaded"; then
            echo "recovery failed: no old definition for $LABEL" >&2
            return 1
        fi
    fi
}
if ! mv -f "$temp_plist" "$PLIST"; then
    echo "failed to place new definition for $LABEL" >&2
    restore_agent || true
    exit 1
fi
if ! launchctl bootstrap "gui/$(id -u)" "$PLIST"; then
    echo "failed to register new definition for $LABEL" >&2
    restore_agent || true
    exit 1
fi
echo "installed $LABEL (logs: $LOGDIR)"
