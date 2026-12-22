#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../../.."
bundle="$PWD/console/src-tauri/target/PawLive Fixture.app"
mkdir -p "$bundle/Contents/MacOS"
xcrun swiftc tests/fixtures/pawlive/Fixture.swift -o "$bundle/Contents/MacOS/fixture"
cat > "$bundle/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>io.agentscope.qwenpaw.pawlive.fixture</string>
  <key>CFBundleName</key><string>PawLive Fixture</string>
  <key>CFBundleExecutable</key><string>fixture</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST
codesign --force --sign - "$bundle"
if [ "$#" -ge 1 ]; then
    state="$(mkdir -p "$1" && cd "$1" && pwd)"
    /usr/bin/open -g -n --env "PAWLIVE_FIXTURE_STATE_DIR=$state" --env "PAWLIVE_FIXTURE_LAYOUT=${2:-chat}" "$bundle"
else
    /usr/bin/open -g "$bundle"
fi
