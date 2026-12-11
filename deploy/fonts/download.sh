#!/usr/bin/env bash
# Re-download the Chinese official-document fonts used by the offline image.
#
# Source (SUIBE IT service page):
#   https://itc.suibe.edu.cn/2024/0319/c16967a168678/page.htm
# The page links three files on cloud.suibe.edu.cn. Their signed download URLs
# expire, so we resolve them through the site's own JSON API instead of
# hardcoding them in the Dockerfile.
#
# Usage (from repo root):  bash deploy/fonts/download.sh
# The downloaded *.ttf files are committed to git in this branch (see
# deploy/fonts/README.md); this script only re-fetches them when they are
# missing. They are redistributables with their own licensing terms: review
# those terms before distributing an image or a repository containing them.
set -euo pipefail

cd "$(dirname "$0")"

HOST="https://cloud.suibe.edu.cn"
API="${HOST}/api/v1/link"

# "target filename|cloud link id"
FONTS=(
  "FangSong_GB2312.ttf|BD2621F630F31B217DF6DCDAD33E8E3B"
  "FZXiaoBiaoSong.ttf|4037FEC7DABE6BA342C686BF99F61298"
  "KaiTi_GB2312.ttf|90A62A5536403F65AA54F116F13B4EC1"
)

post_json() {
  local method="$1" body="$2"
  # The site requires -k (self-signed chain) and a text/plain JSON body.
  curl -k -sS -f --max-time 60 \
    -H 'Content-Type: text/plain;charset=UTF-8' \
    -X POST --data "$body" "${API}?method=${method}"
}

json_field() {
  local json="$1" field="$2"
  python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' \
    "$field" <<<"$json"
}

for spec in "${FONTS[@]}"; do
  target="${spec%%|*}"
  link_id="${spec##*|}"
  echo "[fonts] resolving ${target} (${link_id})" >&2

  meta="$(post_json get "$(printf '{"link":"%s","password":"","docid":""}' "$link_id")")"
  docid="$(json_field "$meta" docid)"
  name="$(json_field "$meta" name)"
  if [ -z "$docid" ] || [ "$docid" = "None" ]; then
    echo "[fonts] failed to resolve docid for ${link_id}: ${meta}" >&2
    exit 1
  fi

  body="$(printf '{"link":"%s","password":"","docid":"%s","reqhost":"cloud.suibe.edu.cn","usehttps":true,"savename":"%s"}' \
    "$link_id" "$docid" "$name")"
  dl="$(post_json osdownload "$body")"
  url="$(python3 -c 'import json,sys; a=json.load(sys.stdin)["authrequest"]; print(a[1] if isinstance(a,list) else a)' <<<"$dl")"
  if [ -z "$url" ] || [ "$url" = "None" ]; then
    echo "[fonts] failed to resolve download URL for ${link_id}: ${dl}" >&2
    exit 1
  fi

  curl -k -sS -f -L --max-time 300 -o "${target}.part" "$url"
  # A real TTF/OTF starts with 0x00010000 or 'OTTO'; reject an HTML error page.
  magic="$(head -c 4 "${target}.part" | od -An -tx1 | tr -d ' \n')"
  case "$magic" in
    00010000|4f54544f|74727565|74746366) ;;
    *) echo "[fonts] ${target} is not a font (magic=${magic})" >&2
       rm -f "${target}.part"; exit 1 ;;
  esac
  mv "${target}.part" "$target"
  echo "[fonts] saved ${target} ($(stat -c%s "$target") bytes)" >&2
done

echo "[fonts] done. Verify with: fc-scan --format '%{family}\\' deploy/fonts/*.ttf deploy/fonts/*.TTF deploy/fonts/*.ttc" >&2
