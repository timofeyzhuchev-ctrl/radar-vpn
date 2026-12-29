#!/usr/bin/env bash
# Release is the safe default. A partial configuration must never downgrade to preview.
set +x
set -euo pipefail
fail() { echo "RADAR signing: $1" >&2; exit 1; }
mode=${RADAR_SIGNING_MODE:-release}
[[ "$mode" == release || "$mode" == preview ]] || fail 'unknown mode'
if [[ "$mode" == preview ]]; then
  [[ -z "${STORE_B64:-}${STORE_PASSWORD:-}${RADAR_CERT_SHA256:-}" ]] || fail 'preview cannot use signing credentials or a pinned certificate'
  echo "::warning::Test-only certificate. Not an update or release." >&2
  exit 0
fi
[[ -n "${STORE_B64:-}" && -n "${STORE_PASSWORD:-}" ]] || fail 'missing permanent keystore or password'
[[ "${RADAR_CERT_SHA256:-}" =~ ^[A-Fa-f0-9]{64}$ ]] || fail 'missing or invalid certificate pin'
