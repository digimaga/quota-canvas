#!/bin/bash
# Builds QuotaCanvasApp in release mode and assembles build/QuotaCanvas.app
# (menu-bar only app, ad-hoc signed). Requires only the Command Line Tools.
# Does not install or launch anything.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$(cd "$ROOT/.." && pwd)"
engine=true
case "${1:-}" in
    '') ;;
    --no-engine) engine=false ;;
    *) echo "Usage: $0 [--no-engine]" >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { echo "Usage: $0 [--no-engine]" >&2; exit 2; }
cd "$ROOT"

build_swift() {
    # Map source paths to "." so the binary does not embed the builder's home directory.
    local flags=(-c release -Xswiftc -file-prefix-map -Xswiftc "$ROOT=.")
    swift build "${flags[@]}"
    swift build "${flags[@]}" --show-bin-path > "$STAGE/swift-bin-path"
}

build_engine() {
    local ENGINE="$STAGE/engine"
    CACHE="$ROOT/build/cache"
    mkdir -p "$CACHE"

    # Download once and verify both new and cached archives before use.
    fetch_archive() {
        local name="$1" url="$2" digest="$3" temp="$STAGE/$1.download"
        if [ ! -f "$CACHE/$name" ]; then
            curl -fL --retry 3 "$url" -o "$temp"
            echo "$digest  $temp" | shasum -a 256 -c -
            mv "$temp" "$CACHE/$name"
        fi
        echo "$digest  $CACHE/$name" | shasum -a 256 -c -
    }

    # Python runtime: pinned standalone CPython for Apple Silicon.
    VERSION=3.13.17
    RELEASE=20261021
    ARCHIVE="cpython-${VERSION}+${RELEASE}-aarch64-apple-darwin-install_only.tar.gz"
    SHA256=9c985cbf327425873469896ce748c7134b6deca8edb81e93c589ad2fc5aff445
    fetch_archive "$ARCHIVE" "https://github.com/astral-sh/python-build-standalone/releases/download/$RELEASE/$ARCHIVE" "$SHA256"
    mkdir -p "$ENGINE"
    tar -xzf "$CACHE/$ARCHIVE" -C "$ENGINE"
    PYTHON="$ENGINE/python/bin/python3"

    # Install the engine and its dependencies into the bundled Python.
    BUILD_SRC="$STAGE/engine-source"
    mkdir "$BUILD_SRC"
    cp "$REPO/pyproject.toml" "$BUILD_SRC/"
    cp -R "$REPO/src" "$BUILD_SRC/src"
    find "$BUILD_SRC/src" -type d \( -name __pycache__ -o -name '*.egg-info' \) -prune -exec rm -rf {} +
    "$PYTHON" -I -m pip install --no-cache-dir --no-compile --only-binary=:all: --require-hashes -r "$REPO/requirements/app-lock.txt"
    "$PYTHON" -I -m pip install --no-cache-dir --no-compile --only-binary=:all: --require-hashes -r "$REPO/requirements/app-build-lock.txt"
    "$PYTHON" -I "$ROOT/scripts/check-engine-deps.py" "$BUILD_SRC/pyproject.toml" "$REPO/requirements/app-build-lock.txt" --build
    "$PYTHON" -I -m pip check
    "$PYTHON" -I -m pip install --no-cache-dir --no-compile --no-build-isolation --no-deps "$BUILD_SRC"
    "$PYTHON" -I -m pip uninstall -y setuptools wheel packaging
    "$PYTHON" -I "$ROOT/scripts/check-engine-deps.py" "$BUILD_SRC/pyproject.toml" "$REPO/requirements/app-lock.txt"
    "$PYTHON" -I -m pip check
    rm -rf "$BUILD_SRC"
    rm -f "$ENGINE/python/lib/python3.13/site-packages/turzx-"*.dist-info/direct_url.json

    # Build libusb from its verified release for macOS 14 and arm64.
    LIBUSB_VERSION=1.0.30
    LIBUSB_ARCHIVE="libusb-$LIBUSB_VERSION.tar.bz2"
    LIBUSB_SHA256=fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf
    fetch_archive "$LIBUSB_ARCHIVE" "https://github.com/libusb/libusb/releases/download/v$LIBUSB_VERSION/$LIBUSB_ARCHIVE" "$LIBUSB_SHA256"
    LIBUSB_BUILD="$STAGE/libusb-source"
    mkdir "$LIBUSB_BUILD"
    tar -xjf "$CACHE/$LIBUSB_ARCHIVE" -C "$LIBUSB_BUILD"
    (
        cd "$LIBUSB_BUILD/libusb-$LIBUSB_VERSION"
        export MACOSX_DEPLOYMENT_TARGET=14.0
        export CC=/usr/bin/clang
        export CFLAGS='-arch arm64 -mmacosx-version-min=14.0 -Werror=unguarded-availability-new'
        export LDFLAGS='-arch arm64 -mmacosx-version-min=14.0'
        # pipe2 is unavailable before macOS 27; use libusb's pipe fallback.
        # Libtool's conservative BSD limit avoids relying on sysctl access.
        ac_cv_func_pipe2=no lt_cv_sys_max_cmd_len=49152 ./configure --disable-static
        make -j 4
    )
    mkdir -p "$ENGINE/bin" "$ENGINE/lib"
    cp "$LIBUSB_BUILD/libusb-$LIBUSB_VERSION/libusb/.libs/libusb-1.0.0.dylib" "$ENGINE/lib/libusb-1.0.0.dylib"
    rm -rf "$LIBUSB_BUILD"
    install_name_tool -id '@rpath/libusb-1.0.0.dylib' "$ENGINE/lib/libusb-1.0.0.dylib"
    cp "$REPO/config.example.toml" "$ENGINE/config.example.toml"

    # Launch with bundled paths, isolated Python, and no bytecode writes.
    cat > "$ENGINE/bin/quota-canvas" <<'SCRIPT'
#!/bin/bash
set -euo pipefail
ENGINE="$(cd "$(dirname "$0")/.." && pwd)"
export TURZX_LIBUSB="$ENGINE/lib/libusb-1.0.0.dylib"
export QUOTA_CANVAS_EXAMPLE_CONFIG="$ENGINE/config.example.toml"
exec "$ENGINE/python/bin/python3" -I -B -c 'from quotacanvas.cli import main; raise SystemExit(main())' "$@"
SCRIPT
    chmod +x "$ENGINE/bin/quota-canvas"

    # Remove build tools and caches that the bundled engine does not need.
    rm -rf "$ENGINE/python/lib/python3.13/ensurepip" "$ENGINE/python/lib/python3.13/idlelib" "$ENGINE/python/lib/python3.13/tkinter" "$ENGINE/python/lib/python3.13/test" "$ENGINE/python/lib/python3.13/site-packages/pip" "$ENGINE/python/lib/python3.13/site-packages/pip-"*.dist-info
    rm -f "$ENGINE/python/bin/pip" "$ENGINE/python/bin/pip3" "$ENGINE/python/bin/pip3.13" \
        "$ENGINE/python/bin/idle3" "$ENGINE/python/bin/idle3.13" \
        "$ENGINE/python/bin/quota-canvas" "$ENGINE/python/bin/turzx" "$ENGINE/python/bin/turing-screen"
    find "$ENGINE/python" -type d -name __pycache__ -prune -exec rm -rf {} +

    # Verify imports after removing build tools, using the Python shipped in the app.
    "$PYTHON" -I -B -c 'import turingscreencli.transport, PIL, usb, Crypto, quotacanvas.cli'
}

OUTPUT="$ROOT/build/QuotaCanvas.app"
swift_pid=
engine_pid=
STAGE=
cleanup() {
    local pid previous
    trap '' INT TERM
    for pid in "$swift_pid" "$engine_pid"; do
        [ -n "$pid" ] || continue
        if kill -TERM -- "-$pid" 2>/dev/null; then
            sleep 0.2
            kill -KILL -- "-$pid" 2>/dev/null || true
        fi
        wait "$pid" 2>/dev/null || true
    done
    [ -n "$STAGE" ] || return 0
    previous="$STAGE/previous/QuotaCanvas.app"
    if { [ -e "$previous" ] || [ -L "$previous" ]; } && [ ! -e "$OUTPUT" ] && [ ! -L "$OUTPUT" ]; then
        mv "$previous" "$ROOT/build/" || return
    fi
    rm -rf -- "$STAGE"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$ROOT/build"
STAGE="$(mktemp -d "$ROOT/build/.package.XXXXXX")"

# Give each job a process group so cleanup also stops its compiler or tool children.
# Defer interruption until all started jobs can be stopped by cleanup.
interrupted=0
trap 'interrupted=130' INT
trap 'interrupted=143' TERM
set -m
build_swift &
swift_pid=$!
if "$engine"; then
    build_engine &
    engine_pid=$!
fi
set +m
trap 'exit 130' INT
trap 'exit 143' TERM
[ "$interrupted" = 0 ] || exit "$interrupted"

wait "$swift_pid"
swift_pid=
if "$engine"; then
    wait "$engine_pid"
    engine_pid=
fi

BIN_DIR="$(cat "$STAGE/swift-bin-path")"
APP="$STAGE/QuotaCanvas.app"
CONTENTS="$APP/Contents"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources"
cp "$BIN_DIR/QuotaCanvasApp" "$CONTENTS/MacOS/QuotaCanvasApp"
# Drop debug symbols; their object-file entries carry absolute build paths.
strip -S -x "$CONTENTS/MacOS/QuotaCanvasApp"
cp "$ROOT/Packaging/Info.plist" "$CONTENTS/Info.plist"
printf 'APPL????' > "$CONTENTS/PkgInfo"

# Localizations (ja = development language, keys are the Japanese text itself)
for lproj in "$ROOT"/Resources/*.lproj; do
    [ -d "$lproj" ] || continue
    cp -R "$lproj" "$CONTENTS/Resources/"
done

ENGINE=
if "$engine"; then
    ENGINE="$CONTENTS/Resources/engine"
    mv "$STAGE/engine" "$ENGINE"
fi

# Identify Mach-O files once for engine signing and app-wide minimum OS checks.
/usr/bin/python3 - "$APP" "$ENGINE" <<'PY'
import os
import pathlib
import plistlib
import re
import subprocess
import sys

def mach_o_files(root):
    paths = [path for path in root.rglob("*") if not path.is_symlink() and path.is_file()]
    batch_size = 128
    for start in range(0, len(paths), batch_size):
        batch = paths[start:start + batch_size]
        names = [os.fsencode(path) for path in batch]
        result = subprocess.run(["/usr/bin/file", "-E", "-0", "-0", *names], check=True, stdout=subprocess.PIPE)
        # With -0 twice, file emits path\0description\0 for each input.
        fields = result.stdout.split(b"\0")
        kinds = fields[1::2]
        if (len(fields) != 2 * len(batch) + 1 or fields[-1]
                or fields[:-1:2] != names or not all(kinds)):
            raise SystemExit(f"Unexpected file output for batch starting at {batch[0]!s}")
        for path, kind in zip(batch, kinds):
            if b"Mach-O" in kind:
                yield path

app = pathlib.Path(sys.argv[1])
engine = pathlib.Path(sys.argv[2]) if sys.argv[2] else None
binaries = list(mach_o_files(app))

# Sign each bundled engine Mach-O before checking slices and sealing the app.
if engine is not None:
    for path in binaries:
        if engine in path.parents:
            subprocess.run(["codesign", "--force", "-s", "-", str(path)], check=True)

with (app / "Contents/Info.plist").open("rb") as f:
    minimum = plistlib.load(f)["LSMinimumSystemVersion"]

def version(value):
    parts = tuple(int(part) for part in value.split("."))
    return parts + (0,) * (3 - len(parts))

errors = []
for path in binaries:
    architectures = subprocess.run(["/usr/bin/lipo", "-archs", str(path)], check=True, capture_output=True, text=True).stdout.split()
    for arch in architectures:
        result = subprocess.run(["/usr/bin/vtool", "-arch", arch, "-show-build", str(path)], capture_output=True, text=True)
        found = []
        for block in re.split(r"(?m)^Load command \d+\s*$", result.stdout):
            command = re.search(r"(?m)^\s*cmd\s+(LC_BUILD_VERSION|LC_VERSION_MIN_MACOSX)\s*$", block)
            if not command:
                continue
            key = "minos" if command[1] == "LC_BUILD_VERSION" else "version"
            value = re.search(r"(?m)^\s*" + key + r"\s+(\d+(?:\.\d+){1,2})\s*$", block)
            platform = re.search(r"(?m)^\s*platform\s+(\S+)\s*$", block)
            if value and (command[1] != "LC_BUILD_VERSION" or (platform and platform[1] == "MACOS")):
                found.append(value[1])
        if result.returncode or not found:
            errors.append(f"{path} ({arch}): missing or unreadable macOS minimum version")
        elif any(version(value) > version(minimum) for value in found):
            errors.append(f"{path} ({arch}): minimum {', '.join(found)} exceeds {minimum}")
if not binaries:
    errors.append("No Mach-O files found in app")
if errors:
    print("\n".join(errors), file=sys.stderr)
    sys.exit(1)
print(f"Checked {len(binaries)} Mach-O files: minimum macOS <= {minimum}")
PY

# The app is published; refuse to ship anything that names the builder's home directory.
if grep -rlaF "$HOME" "$APP" | grep -q .; then
    echo "Home directory path found in:" >&2
    grep -rlaF "$HOME" "$APP" >&2
    exit 1
fi

# Signing: ad-hoc. The app holds no TCC grants that must survive rebuilds.
codesign --force --deep -s - "$APP"
codesign --verify --deep --strict "$APP"

if [ -e "$OUTPUT" ] || [ -L "$OUTPUT" ]; then
    mkdir "$STAGE/previous"
    mv "$OUTPUT" "$STAGE/previous/"
fi
mv "$APP" "$ROOT/build/"

echo
echo "Built: $OUTPUT"
codesign -dv "$OUTPUT" 2>&1 | grep -E "^(Identifier|Signature)=" || true
