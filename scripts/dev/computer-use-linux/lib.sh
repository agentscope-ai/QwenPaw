# Shared helpers for the scenario reset scripts. Source after env.sh.

# Stop every process called $1 that belongs to this test desktop. Instances on
# other displays (the user's own desktop) are left alone.
kill_on_display() {
  local pid
  for pid in $(pgrep -u "$(id -u)" -x "$1"); do
    if tr '\0' '\n' <"/proc/$pid/environ" 2>/dev/null | grep -qx "DISPLAY=$DISPLAY"; then
      kill "$pid" 2>/dev/null || true
    fi
  done
}

# Succeed while a process called $1 is still running on this test desktop.
running_on_display() {
  local pid
  for pid in $(pgrep -u "$(id -u)" -x "$1"); do
    if tr '\0' '\n' <"/proc/$pid/environ" 2>/dev/null | grep -qx "DISPLAY=$DISPLAY"; then
      return 0
    fi
  done
  return 1
}

# Refuse to touch application settings unless the session has its own home
# (desktop.sh started with CU_HOME), so a reset never edits the real profile.
require_session_home() {
  local real
  real="$(getent passwd "$(id -u)" | cut -d: -f6)"
  if [[ -z "${HOME:-}" || "$HOME" == "$real" ]]; then
    echo "start the desktop with CU_HOME so settings stay out of $real" >&2
    exit 2
  fi
}

# Wait until a top-level window whose title contains $1 is mapped.
wait_for_window() {
  local _
  for _ in $(seq 60); do
    sleep 0.25
    python3 - "$1" <<'PY' && return 0
import sys
import gi
gi.require_version("Wnck", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Wnck
Gdk.init([])
screen = Wnck.Screen.get_default()
screen.force_update()
sys.exit(0 if any(sys.argv[1] in (w.get_name() or "") for w in screen.get_windows()) else 1)
PY
  done
  echo "window '$1' did not appear" >&2
  return 1
}
