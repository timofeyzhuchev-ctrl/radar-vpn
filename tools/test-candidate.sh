#!/usr/bin/env bash
# Read-only test artifact from Radar Android 52687022504, commit 2b2d576, rc.27.
# The digest is for the immutable GitHub ZIP, covering both APKs together.
set -euo pipefail
test "${GITHUB_REPOSITORY:-}" = "timofeyzhuchev-ctrl/radar-vpn"
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
timeout 100 gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/18214322512/zip" > "$archive"
echo "d63008687995db320c251450d5084ddd72729e592f7e28e6554055422a28b618  $archive" | sha256sum -c -
mkdir -p build
unzip -oq "$archive" RadarVPN.apk RadarCheck.apk -d build
sha256sum build/RadarVPN.apk build/RadarCheck.apk
