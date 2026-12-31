#!/usr/bin/env bash
# Read-only test artifact from Radar Android 52882283480, commit ac78f19, rc.29.
# The digest is for the immutable GitHub ZIP, covering both APKs together.
set -euo pipefail
test "${GITHUB_REPOSITORY:-}" = "timofeyzhuchev-ctrl/radar-vpn"
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
timeout 100 gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/18295976972/zip" > "$archive"
echo "26275c3d2d58d80e00ee4af2711bd37aed9ce4d9467f4a544db635890bb3c39b  $archive" | sha256sum -c -
mkdir -p build
unzip -oq "$archive" RadarVPN.apk RadarCheck.apk -d build
sha256sum build/RadarVPN.apk build/RadarCheck.apk
