#!/usr/bin/env bash
# Refuse publication under a different certificate once the owner pins it.
set -euo pipefail
tool=${APKSIGNER:-"${ANDROID_HOME:?}/build-tools/35.0.0/apksigner"}
apk=${1:?APK path required}
pin=${RADAR_CERT_SHA256:-}
info=$("$tool" verify --print-certs --verbose "$apk")
actual=$(sed -n 's/^Signer #1 certificate SHA-256 digest: //p' <<<"$info")
[[ "$actual" =~ ^[0-9a-f]{64}$ ]]
grep -qx 'Number of signers: 1' <<<"$info"
grep -q '^Verified using v2 scheme .*: true$' <<<"$info"
grep -q '^Verified using v3 scheme .*: true$' <<<"$info"
if [[ -n "$pin" ]]; then
  [[ "$pin" =~ ^[a-fA-F0-9]{64}$ && "${pin,,}" == "$actual" ]] || {
    echo "::error::Android certificate mismatch. Release blocked."
    exit 1
  }
else
  echo "::warning::Unpinned preview signing certificate"
fi
printf '%s\n' "$actual" > "$apk.cert.sha256"
