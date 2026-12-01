#!/usr/bin/env bash
# Install the official Linux x64 Vulkan llama.cpp runtime used by Asrar's local model.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${LLAMA_VULKAN_VERSION:-b12776}"
ARCH="$(uname -m)"
DEST="$ROOT/bin/llama.cpp-vulkan"

if [[ "$ARCH" != "x86_64" ]]; then
  echo "This runtime installer supports Linux x86_64; detected $ARCH." >&2
  exit 2
fi
if [[ -e "$DEST" ]]; then
  echo "Vulkan runtime already exists: $DEST" >&2
  echo "Stop Asrar's local model and move that directory aside before upgrading." >&2
  exit 1
fi
command -v curl >/dev/null || { echo "curl is required." >&2; exit 1; }
command -v tar >/dev/null || { echo "tar is required." >&2; exit 1; }

TMP="$(mktemp -d)"
STAGE="$ROOT/bin/.llama.cpp-vulkan.stage.$$"
cleanup() {
  rm -rf "$TMP" "$STAGE"
}
trap cleanup EXIT
mkdir -p "$ROOT/bin" "$STAGE"
ARCHIVE="llama-${VERSION}-bin-ubuntu-vulkan-x64.tar.gz"
URL="https://github.com/ggml-org/llama.cpp/releases/download/${VERSION}/${ARCHIVE}"
curl --fail --location --retry 3 "$URL" --output "$TMP/$ARCHIVE"
tar -xzf "$TMP/$ARCHIVE" --no-same-owner -C "$TMP"
SOURCE="$TMP/llama-${VERSION}"
if [[ ! -x "$SOURCE/llama-server" ]]; then
  echo "The release archive did not contain llama-server." >&2
  exit 1
fi
cp -a "$SOURCE/." "$STAGE/"
mv "$STAGE" "$DEST"
echo "Installed llama.cpp $VERSION at $DEST"
LD_LIBRARY_PATH="$DEST${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
  "$DEST/llama-server" --list-devices
