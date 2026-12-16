#!/usr/bin/env bash
# Close the test desktop's gedit windows and open one empty document, so each
# run starts from the same state. Removes the run's target file.
#
#   reset_gedit.sh <target file>        CU_APP_LANG=zh_CN.UTF-8 for a Chinese UI
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
TARGET="${1:?target file}"
# shellcheck disable=SC1091
source "$STATE/env.sh"
# shellcheck disable=SC1091
source "$HERE/lib.sh"
kill_on_display gedit
sleep 1
rm -f "$TARGET"
mkdir -p "$(dirname "$TARGET")"
if [[ -n "${CU_APP_LANG:-}" ]]; then
  export LANG="$CU_APP_LANG" LANGUAGE="${CU_APP_LANG%%.*}"
fi
setsid gedit --new-window >"$STATE/gedit.log" 2>&1 </dev/null &
wait_for_window gedit
echo "gedit ready"
