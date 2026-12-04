#!/bin/bash
# Build the distributable without a QwenPaw desktop checkout or a host Helper.
set -euo pipefail
cd "$(dirname "$0")"
export MACOSX_DEPLOYMENT_TARGET=14.0
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/target}"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
app="$tmp/QwenPaw Recorder.app"
mkdir -p "$app/Contents/MacOS"
for pair in arm64:aarch64 x86_64:x86_64; do
    arch=${pair%:*}
    target="${pair#*:}-apple-darwin"
    cargo build --release --locked --target "$target"
    xcrun swiftc -O -module-cache-path "$tmp/swift-cache" \
        -target "$arch-apple-macos14.0" desktop_runtime.swift main.swift \
        "$CARGO_TARGET_DIR/$target/release/libqwenpaw_recorder.a" -o "$tmp/$arch"
done
lipo -create "$tmp/arm64" "$tmp/x86_64" -output "$app/Contents/MacOS/qwenpaw-recorder"
xcrun strip -x "$app/Contents/MacOS/qwenpaw-recorder"
cp Info.plist "$app/Contents/Info.plist"
identity=${CODESIGN_IDENTITY:--}
codesign --force --options runtime --sign "$identity" "$app"
codesign --verify --strict --deep "$app"
mkdir -p ../macos
destination="../macos/QwenPaw Recorder.app"
if [[ -d "$destination" ]]; then mv "$destination" "$tmp/previous.app"; fi
if ! mv "$app" "$destination"; then
    if [[ -d "$tmp/previous.app" ]]; then mv "$tmp/previous.app" "$destination"; fi
    exit 1
fi
