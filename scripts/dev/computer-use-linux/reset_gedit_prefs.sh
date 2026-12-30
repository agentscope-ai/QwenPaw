#!/usr/bin/env bash
# Reset gedit's editor preferences to their defaults and open one empty
# document. Needs a desktop started with CU_HOME: dconf is written.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
# shellcheck disable=SC1091
source "$STATE/env.sh"
# shellcheck disable=SC1091
source "$HERE/lib.sh"
require_session_home
kill_on_display gedit
sleep 1
gsettings reset-recursively org.gnome.gedit.preferences.editor
setsid gedit --new-window >"$STATE/gedit.log" 2>&1 </dev/null &
wait_for_window gedit
echo "gedit ready"
