#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
"$ROOT/scripts/check-localizations.py"
"$ROOT/scripts/check-ui-regressions.py"
sources=()
while IFS= read -r file; do sources+=("$file"); done < <(find "$ROOT/Sources/QuotaCanvasApp" -name '*.swift' ! -name QuotaCanvasApp.swift -print)
# SwiftUI の @State などはマクロで、実装（libSwiftUIMacros）は SDK の platform 側にある。
# swift build は自動で探すが、swiftc を直接呼ぶときは場所を渡さないと見つからない。
plugin_args=()
platform_dir="$(xcrun --sdk macosx --show-sdk-platform-path 2>/dev/null || true)"
plugin_dir="$platform_dir/Developer/usr/lib/swift/host/plugins"
if [ -n "$platform_dir" ] && [ -d "$plugin_dir" ]; then plugin_args=(-plugin-path "$plugin_dir"); fi
swiftc -module-cache-path "$TMP_DIR/module-cache" ${plugin_args[@]+"${plugin_args[@]}"} -parse-as-library -swift-version 5 "${sources[@]}" "$ROOT/scripts/RegressionTests.swift" -o "$TMP_DIR/regression-tests" -framework AppKit -framework ServiceManagement -framework UserNotifications -framework WebKit
QUOTA_CANVAS_TEST_REPO="$ROOT/.." "$TMP_DIR/regression-tests"
