#!/usr/bin/env bash
# Open a small zenity form on the test desktop. Its entries have no
# accessible names (each label is a sibling), like many real forms. What the
# form submits, followed by "exit=<status>", is written to <out file>.
#
#   reset_form.sh <out file>
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE="${CU_STATE:-$HOME/.cache/qwenpaw-cu-linux}"
OUT="${1:?out file}"
# shellcheck disable=SC1091
source "$STATE/env.sh"
# shellcheck disable=SC1091
source "$HERE/lib.sh"
kill_on_display zenity
sleep 0.5
rm -f "$OUT" "$OUT.tmp"
mkdir -p "$(dirname "$OUT")"
# shellcheck disable=SC2016
setsid bash -c '
  zenity --forms --title "出差申请" --text "请填写出差申请" \
    --add-entry "姓名" --add-combo "部门" --combo-values "研发部|销售部|行政部|其他" \
    --add-entry "出差城市" --add-entry "天数" --add-entry "备注" >"$1.tmp"
  echo "exit=$?" >>"$1.tmp"
  mv "$1.tmp" "$1"' _ "$OUT" </dev/null >/dev/null 2>&1 &
wait_for_window 出差申请
echo "form ready"
