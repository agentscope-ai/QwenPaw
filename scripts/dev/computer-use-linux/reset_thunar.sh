#!/usr/bin/env bash
# Recreate a small folder and open it in Thunar on the test desktop.
#
#   reset_thunar.sh <folder>
# Needs a desktop started with CU_HOME: Thunar's saved settings are deleted.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
DIR="${1:?folder}"
# shellcheck disable=SC1091
source "$STATE/env.sh"
# shellcheck disable=SC1091
source "$HERE/lib.sh"
require_session_home
kill_on_display Thunar
sleep 1
rm -f "$HOME/.config/xfce4/xfconf/xfce-perchannel-xml/thunar.xml"
rm -rf "$DIR"
mkdir -p "$DIR"
printf 'Quarterly report draft\n' >"$DIR/report.txt"
printf '# Notes\n' >"$DIR/notes.md"
printf 'id,value\n1,42\n' >"$DIR/data.csv"
if [[ -n "${CU_APP_LANG:-}" ]]; then
  export LANG="$CU_APP_LANG" LANGUAGE="${CU_APP_LANG%%.*}"
fi
setsid thunar "$DIR" >"$STATE/thunar.log" 2>&1 </dev/null &
wait_for_window "$(basename "$DIR")"
echo "thunar ready"
