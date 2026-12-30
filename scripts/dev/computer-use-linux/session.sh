#!/usr/bin/env bash
# Start or stop the whole Linux Computer Use test setup:
# virtual desktop, helper, recording proxy and a QwenPaw test instance.
#
#   CU_STATE=<dir> CU_RUNS=<dir> CU_QWENPAW_HOME=<dir> session.sh start|stop
#
# The QwenPaw instance must already be initialized in CU_QWENPAW_HOME with the
# computer-use plugin installed and the DashScope provider configured (its key
# lives in <CU_QWENPAW_HOME>.secret). On start the provider's base URL is
# pointed at the recording proxy, whose log is $CU_RUNS/llm_calls.jsonl.
#
# CU_SANDBOX=1 runs QwenPaw -- and so every shell command its agents run --
# under bwrap: a PID namespace of its own (no other process's environment or
# credentials can be read), the repository read-only, and of the rest only the
# test instance, the session home, the test display, the helper socket and the
# directories listed in CU_SANDBOX_BIND. Without it the agent runs as the same
# user as everything else on the machine, real desktops included.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../../.." && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
RUNS="${CU_RUNS:-$STATE/runs}"
HOME_DIR="${CU_QWENPAW_HOME:?set CU_QWENPAW_HOME to the test instance directory}"
APP_PORT="${CU_APP_PORT:-18790}"
PYTHON="$ROOT/.venv/bin/python"
export CU_STATE="$STATE"
mkdir -p "$RUNS"

# The bwrap prefix for the QwenPaw process; empty unless CU_SANDBOX=1. Call
# after env.sh and helper.env are sourced.
sandbox_prefix() {
  [[ "${CU_SANDBOX:-0}" == 1 ]] || return 0
  local socket_dir dir
  socket_dir="$(dirname "$QWENPAW_COMPUTER_USE_PIPE")"
  SANDBOX=(bwrap --unshare-pid --unshare-ipc
    --ro-bind /usr /usr --ro-bind /etc /etc
    --symlink usr/bin /bin --symlink usr/sbin /sbin
    --symlink usr/lib /lib --symlink usr/lib64 /lib64
    --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run --tmpfs /home
    --ro-bind "$ROOT" "$ROOT"
    --bind "$HOME_DIR" "$HOME_DIR"
    --bind "$HOME_DIR.secret" "$HOME_DIR.secret"
    --bind "$HOME" "$HOME"
    --ro-bind "$STATE" "$STATE"
    --bind "$socket_dir" "$socket_dir"
    --ro-bind "/tmp/.X11-unix/X${DISPLAY#:}" "/tmp/.X11-unix/X${DISPLAY#:}")
  for dir in ${CU_SANDBOX_BIND:-}; do
    mkdir -p "$dir"
    SANDBOX+=(--bind "$dir" "$dir")
  done
}

free_port() {
  "$PYTHON" -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1])"
}

stop_pid() {
  if [[ -f "$1" ]]; then
    # Each process was started with setsid, so its pid is also its process
    # group: stopping the group takes its children along, and for a sandboxed
    # app the namespace's init, which ends every process inside it.
    kill -- "-$(cat "$1")" 2>/dev/null || kill "$(cat "$1")" 2>/dev/null || true
    rm -f "$1"
  fi
}

start() {
  bash "$HERE/desktop.sh" start
  bash "$HERE/helper.sh" start
  local port
  port="$(free_port)"
  echo "$port" >"$RUNS/proxy.port"
  setsid "$PYTHON" "$HERE/record_proxy.py" --port "$port" \
    --upstream https://dashscope.aliyuncs.com --log "$RUNS/llm_calls.jsonl" \
    >>"$RUNS/proxy.log" 2>&1 &
  echo $! >"$RUNS/proxy.pid"
  (
    # shellcheck disable=SC1091
    source "$STATE/env.sh"
    # shellcheck disable=SC1091
    source "$STATE/helper.env"
    export QWENPAW_WORKING_DIR="$HOME_DIR" QWENPAW_TELEMETRY_DISABLED=1
    export QWENPAW_KEYRING_ACCOUNT=cu-linux-test
    SANDBOX=()
    sandbox_prefix
    setsid "${SANDBOX[@]}" "$ROOT/.venv/bin/qwenpaw" app --host 127.0.0.1 \
      --port "$APP_PORT" >"$RUNS/app.log" 2>&1 &
    echo $! >"$RUNS/app.pid"
  )
  for _ in $(seq 90); do
    curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$APP_PORT/api/models" 2>/dev/null | grep -q 200 && break
    sleep 2
  done
  curl -s -X PUT "http://127.0.0.1:$APP_PORT/api/models/dashscope/config" \
    -H "Content-Type: application/json" \
    -d "{\"base_url\": \"http://127.0.0.1:$port/compatible-mode/v1\"}" >/dev/null
  curl -s "http://127.0.0.1:$APP_PORT/api/computer-use/status"
  echo
  echo "QwenPaw on 127.0.0.1:$APP_PORT, model calls recorded through port $port"
}

stop() {
  stop_pid "$RUNS/app.pid"
  stop_pid "$RUNS/proxy.pid"
  bash "$HERE/helper.sh" stop
  bash "$HERE/desktop.sh" stop
}

# Run a command in the same sandbox the app gets, to check what it can reach.
sandbox_run() {
  # shellcheck disable=SC1091
  source "$STATE/env.sh"
  # shellcheck disable=SC1091
  source "$STATE/helper.env"
  SANDBOX=()
  CU_SANDBOX=1 sandbox_prefix
  "${SANDBOX[@]}" "$@"
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  sandbox-run) shift; sandbox_run "$@" ;;
  *) echo "usage: $0 start|stop|sandbox-run <command>" >&2; exit 2 ;;
esac
