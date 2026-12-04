#!/usr/bin/env bash
# -*- coding: utf-8 -*-
# Install the published runtime for the managed Context and Engine services.
#
# If you prefer to run against an existing Context service, set
# QWENPAW_DATA_CONTEXT_MODE=external instead of installing the runtime locally.

set -euo pipefail

BASE_PYTHON="${PYTHON:-python3}"

if [[ -n "${QWENPAW_DATA_CONTEXT_PYTHON:-}" ]]; then
  PYTHON_BIN="$QWENPAW_DATA_CONTEXT_PYTHON"
else
  RUNTIME_DIR="$("$BASE_PYTHON" -c 'from qwenpaw.constant import WORKING_DIR; print(WORKING_DIR / "apps" / "qwenpaw-data" / ".venv-qwenpaw-data")')"
  if [[ -L "$RUNTIME_DIR" ]]; then
    echo "ERROR: $RUNTIME_DIR is a development symlink. Use setup-dev.sh or set QWENPAW_DATA_CONTEXT_PYTHON explicitly." >&2
    exit 1
  fi
  if [[ ! -d "$RUNTIME_DIR" ]]; then
    "$BASE_PYTHON" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else "Data runtime requires Python 3.11 through 3.13. Set PYTHON to a supported interpreter.")'
    "$BASE_PYTHON" -m venv "$RUNTIME_DIR"
  fi
  if [[ -f "$RUNTIME_DIR/Scripts/python.exe" ]]; then
    PYTHON_BIN="$RUNTIME_DIR/Scripts/python.exe"
  else
    PYTHON_BIN="$RUNTIME_DIR/bin/python"
  fi
fi

echo "==> Installing qwenpaw-data runtime packages with $PYTHON_BIN"
"$PYTHON_BIN" -m pip install --upgrade \
  "qwenpaw-data-context==2.0.0" \
  "qwenpaw-data-host-core[service]==2.0.0" \
  "qwenpaw-data-cli==2.0.0" \
  "qwenpaw-data-skills==2.0.0"

echo ""
echo "==> Installed versions:"
for package_name in qwenpaw-data-context qwenpaw-data-host-core qwenpaw-data-cli qwenpaw-data-skills; do
  "$PYTHON_BIN" -c \
    'from importlib.metadata import version; import sys; print(f"  {sys.argv[1]}=={version(sys.argv[1])}")' \
    "$package_name"
done

echo ""
echo "==> Verifying Context and engine service entry points"
"$PYTHON_BIN" - <<'PY'
from importlib.util import find_spec

for module in ("context_manager.api.server", "qwenpaw_data.host.core.api.app"):
    if find_spec(module) is None:
        raise SystemExit(f"Missing runtime entry point: {module}")
PY

echo ""
echo "QwenPaw Data runtime is ready. Start QwenPaw with the qwenpaw-data plugin enabled."
echo "For external Engine, Context, and Auth settings, see the QwenPaw Data plugin README."
