#!/usr/bin/env bash
# Read-only test artifact from Radar Android 52737465541, commit c90d56a, rc.28.
# The digest is for the immutable GitHub ZIP, covering both APKs together.
set -euo pipefail
test "${GITHUB_REPOSITORY:-}" = "timofeyzhuchev-ctrl/radar-vpn"
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
timeout 100 gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/18233774662/zip" > "$archive"
echo "15548199d68316665f2341d60bfc538dbb7821a6d04c3d324b21eb11b4ab7623  $archive" | sha256sum -c -
mkdir -p build
unzip -oq "$archive" RadarVPN.apk RadarCheck.apk -d build
sha256sum build/RadarVPN.apk build/RadarCheck.apk
