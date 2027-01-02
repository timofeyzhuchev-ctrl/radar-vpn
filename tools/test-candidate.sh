#!/usr/bin/env bash
# Read-only test artifact from Radar Android 53274933255, commit 2dc9cfa, rc.32.
# The digest is for the immutable GitHub ZIP, covering both APKs together.
set -euo pipefail
test "${GITHUB_REPOSITORY:-}" = "timofeyzhuchev-ctrl/radar-vpn"
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
timeout 100 gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/18456083156/zip" > "$archive"
echo "d893d3870981e01869e81d7fd9070cd83301ba02af7e354444d4eda5b9f0d4d3  $archive" | sha256sum -c -
mkdir -p build
unzip -oq "$archive" RadarVPN.apk RadarCheck.apk -d build
sha256sum build/RadarVPN.apk build/RadarCheck.apk
