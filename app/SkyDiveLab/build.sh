#!/bin/bash
# Build SkyDiveLab.app (menu-bar voice command front end) into ~/Applications.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="${1:-$HOME/Applications/SkyDiveLab.app}"
rm -rf "$DEST"
mkdir -p "$DEST/Contents/MacOS" "$DEST/Contents/Resources"
swiftc -O -framework AppKit -framework Security \
  -o "$DEST/Contents/MacOS/SkyDiveLab" "$HERE/Sources/main.swift"
cp "$HERE/Info.plist" "$DEST/Contents/Info.plist"
codesign --force --deep --sign - "$DEST" >/dev/null 2>&1 || true
echo "built $DEST"
