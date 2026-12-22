#!/usr/bin/env bash
# Restore the key repeat and cursor blink settings and open the Xfce keyboard
# settings dialog. Needs a desktop started with CU_HOME: xfconf is written.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
# shellcheck disable=SC1091
source "$STATE/env.sh"
# shellcheck disable=SC1091
source "$HERE/lib.sh"
require_session_home
kill_on_display xfce4-keyboard-settings
sleep 0.5
xfconf-query -c keyboards -p /Default/KeyRepeat -n -t bool -s true
xfconf-query -c keyboards -p /Default/KeyRepeat/Delay -n -t int -s 500
xfconf-query -c keyboards -p /Default/KeyRepeat/Rate -n -t int -s 20
xfconf-query -c xsettings -p /Net/CursorBlink -n -t bool -s true
xfconf-query -c xsettings -p /Net/CursorBlinkTime -n -t int -s 1200
setsid xfce4-keyboard-settings >"$STATE/keyboard.log" 2>&1 </dev/null &
wait_for_window Keyboard
echo "keyboard settings ready"
