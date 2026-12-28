#!/usr/bin/env bash
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$repo"
native=console/src-tauri
stage="$native/target/pawlive-plugin"
bundle="$stage/native/QwenPaw PawLive.app"
helper=qwenpaw-pawlive-helper
build_dir="${CARGO_TARGET_DIR:-$native/target}"

cargo build --release --locked --manifest-path "$native/Cargo.toml" --target-dir "$build_dir" --bin "$helper"
mkdir -p "$bundle/Contents/MacOS"
cp plugins/bundle/pawlive/{plugin.json,plugin.py,README.md} "$stage/"
mkdir -p "$stage/pawlive" "$stage/ui"
cp plugins/bundle/pawlive/pawlive/*.py "$stage/pawlive/"
cp plugins/bundle/pawlive/ui/index.js "$stage/ui/"
cp "$native/src/pawlive/Info.plist" "$bundle/Contents/"
cp "$build_dir/release/$helper" "$bundle/Contents/MacOS/"
codesign --force --sign "${APPLE_SIGNING_IDENTITY:--}" "$bundle"
codesign --verify --strict "$bundle"
printf '%s\n' "$repo/$stage"
