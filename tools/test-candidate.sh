#!/usr/bin/env bash
# Read-only test artifact from Radar Android 53077756191, commit d3074a0, rc.31.
# The digest is for the immutable GitHub ZIP, covering both APKs together.
set -euo pipefail
test "${GITHUB_REPOSITORY:-}" = "timofeyzhuchev-ctrl/radar-vpn"
archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
timeout 100 gh api "repos/$GITHUB_REPOSITORY/actions/artifacts/18376384210/zip" > "$archive"
echo "f778536696965d1a9095db38557ede82e33334e75b7a842cb2389e32f544ffb5  $archive" | sha256sum -c -
mkdir -p build
unzip -oq "$archive" RadarVPN.apk RadarCheck.apk -d build
sha256sum build/RadarVPN.apk build/RadarCheck.apk
