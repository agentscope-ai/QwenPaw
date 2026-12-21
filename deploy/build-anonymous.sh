#!/usr/bin/env bash
# Build the v2.3.1-based offline image. No plugin is baked in (baked-plugin
# support was removed on purpose); install plugins at runtime instead.
# Set ALIAS_TAG to add an extra tag on rebuild.
#
# Base images are pulled directly from their official registries; no ACR or
# aliyun mirrors are used.
set -euo pipefail

cd "$(dirname "$0")/.."

NODE_IMAGE="${NODE_IMAGE:-node:22.23.4-slim}"
UV_IMAGE="${UV_IMAGE:-ghcr.io/astral-sh/uv:0.13.4}"
VERSION="${QWENPAW_VERSION:-2.3.1}"
TAG="${TAG:-qwenpaw:2.3.1}"
ALIAS_TAG="${ALIAS_TAG:-}"
DOCKERFILE="${DOCKERFILE:-deploy/Dockerfile.offline}"
# Build-time apt mirror (HTTP, non-aliyun). Set APT_MIRROR= to keep upstream's
# official deb.debian.org sources; the image always ends with official sources.
APT_MIRROR="${APT_MIRROR-http://mirrors.ustc.edu.cn}"
# Optional faster mirror of the official python-build-standalone 3.11 release
# asset. Set PYTHON_STANDALONE_URL= to download straight from GitHub.
PYTHON_STANDALONE_URL="${PYTHON_STANDALONE_URL-https://gh-proxy.com/https://github.com/astral-sh/python-build-standalone/releases/download/20261021/cpython-3.11.17%2B20261021-x86_64-unknown-linux-gnu-install_only.tar.gz}"
# Optional build-time PyPI index. Set UV_INDEX_URL= to use official PyPI.
UV_INDEX_URL="${UV_INDEX_URL-https://pypi.tuna.tsinghua.edu.cn/simple}"

for image in "${NODE_IMAGE}" "${UV_IMAGE}"; do
  if ! docker image inspect "${image}" >/dev/null 2>&1; then
    echo "Pulling ${image} ..." >&2
    docker pull "${image}"
  fi
done

DOCKER_BUILDKIT=1 docker build \
  --progress=plain \
  -f "${DOCKERFILE}" \
  --build-arg "NODE_IMAGE=${NODE_IMAGE}" \
  --build-arg "UV_IMAGE=${UV_IMAGE}" \
  --build-arg "QWENPAW_MANAGED_RUNTIME_BOUNDARY_VERSION=${VERSION}" \
  --build-arg "APT_MIRROR=${APT_MIRROR}" \
  --build-arg "PYTHON_STANDALONE_URL=${PYTHON_STANDALONE_URL}" \
  --build-arg "UV_INDEX_URL=${UV_INDEX_URL}" \
  -t "${TAG}" \
  .

if [ -n "${ALIAS_TAG}" ]; then
  docker tag "${TAG}" "${ALIAS_TAG}"
fi

echo "Built: ${TAG}${ALIAS_TAG:+ and ${ALIAS_TAG}} (QwenPaw ${VERSION}, no baked plugins)"
