#!/usr/bin/env bash
# Release check for the two exact APKs used in the Android smoke job.
set -euo pipefail
export LC_ALL=C
tools=${BUILD_TOOLS:-"${ANDROID_HOME:?}/build-tools/35.0.0"}
old=${1:?previous APK}
new=${2:?candidate APK}
log=${3:?adb install -r output}
fail() { echo "Upgrade blocked - $1" >&2; exit 1; }

inspect() {
  local meta info
  meta=$("$tools/aapt2" dump badging "$1")
  code=$(sed -n "s/^package: name='net\.radarvpn\.tv' versionCode='\([0-9][0-9]*\)'.*/\1/p" <<<"$meta")
  [[ $code =~ ^[1-9][0-9]{0,9}$ ]] || fail "missing RADAR package or invalid versionCode"
  info=$("$tools/apksigner" verify --verbose --print-certs "$1")
  grep -qx 'Number of signers: 1' <<<"$info" || fail "expected one signer"
  digest=$(sed -n 's/^Signer #1 certificate SHA-256 digest: //p' <<<"$info")
  [[ $digest =~ ^[0-9a-f]{64}$ ]] || fail "invalid certificate digest"
}

inspect "$old"
previous_code=$code
previous_digest=$digest
inspect "$new"
(( code > previous_code )) || fail "versionCode did not increase"
[[ $digest == "$previous_digest" ]] || fail "signer changed"
[[ -s $log ]] || fail "missing in-place installation evidence"
result=$(tr -d '\r' < "$log")
if grep -Eqi 'failure|error|incompatible|install_failed' <<<"$result" ||
    [[ $(grep -cx 'Success' <<<"$result") != 1 ]]; then
  fail "in-place installation not confirmed"
fi
echo "Same certificate, versionCode $previous_code -> $code, adb upgrade confirmed"
