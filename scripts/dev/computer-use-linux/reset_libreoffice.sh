#!/usr/bin/env bash
# Start LibreOffice Writer with a new profile on the test desktop, so every
# run sees the same first-run options and no saved user data. Needs a desktop
# started with CU_HOME: the profile is deleted.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
# shellcheck disable=SC1091
source "$STATE/env.sh"
# shellcheck disable=SC1091
source "$HERE/lib.sh"
require_session_home
kill_on_display soffice.bin
for _ in $(seq 20); do
  running_on_display soffice.bin || break
  sleep 0.5
done
rm -rf "$HOME/.config/libreoffice"
setsid soffice --writer --norestore --nologo >"$STATE/libreoffice.log" 2>&1 </dev/null &
wait_for_window "LibreOffice Writer"
sleep 2
echo "writer ready"
