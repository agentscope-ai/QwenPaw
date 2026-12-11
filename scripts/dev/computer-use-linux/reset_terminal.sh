#!/usr/bin/env bash
# Reset xfce4-terminal to default preferences and open one terminal window.
# Needs a desktop started with CU_HOME: the preferences file is deleted.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
# shellcheck disable=SC1091
source "$STATE/env.sh"
# shellcheck disable=SC1091
source "$HERE/lib.sh"
require_session_home
kill_on_display xfce4-terminal
sleep 1
rm -f "$HOME/.config/xfce4/terminal/terminalrc"
if [[ -n "${CU_APP_LANG:-}" ]]; then
  export LANG="$CU_APP_LANG" LANGUAGE="${CU_APP_LANG%%.*}"
fi
setsid xfce4-terminal --disable-server --working-directory=/tmp \
  >"$STATE/terminal.log" 2>&1 </dev/null &
wait_for_window Terminal
echo "terminal ready"
