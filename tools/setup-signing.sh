#!/usr/bin/env bash
# Run locally from a trusted terminal, never in the build runner.
set +x
set -euo pipefail
umask 077
repo=timofeyzhuchev-ctrl/radar-vpn
[[ -z "${CI:-}" && -t 0 ]] || { echo "Use a private interactive terminal." >&2; exit 1; }
for bin in gh keytool openssl base64; do command -v "$bin" >/dev/null; done
export GH_HOST=github.com
gh auth status --hostname github.com >/dev/null
secrets=$(gh secret list -R "$repo" --json name --jq '.[].name')
variables=$(gh variable list -R "$repo" --json name --jq '.[].name')
if grep -Eq '^(STORE_B64|STORE_PASSWORD|RADAR_CERT_SHA256)$' <<<"$secrets
$variables"; then
  echo "Signing already configured or incomplete. Refusing to replace any values." >&2
  exit 1
fi
dir="$HOME/.radar-release"
mkdir -m 700 "$dir"
store="$dir/release.p12"
echo "Keep the password in a password manager and back up $store outside the repository."
read -rs -p 'New password (at least 20 printable ASCII characters): ' pass
echo
read -rs -p 'Repeat password: ' repeat
echo
export LC_ALL=C
[[ "$pass" =~ ^[!-~]{20,128}$ && "$pass" == "$repeat" ]] || exit 1
unset repeat
STORE_PASSWORD="$pass" keytool -genkeypair -keystore "$store" -storetype PKCS12 \
  -storepass:env STORE_PASSWORD -alias radar -keyalg RSA -keysize 3072 \
  -validity 12000 -dname "CN=RADAR VPN Release"
pin=$(STORE_PASSWORD="$pass" keytool -exportcert -alias radar -keystore "$store" \
  -storepass:env STORE_PASSWORD | openssl dgst -sha256 -r | cut -d' ' -f1)
[[ "$pin" =~ ^[a-f0-9]{64}$ ]]
# Pin first so an interrupted setup cannot publish a fallback preview.
gh variable set RADAR_CERT_SHA256 --body "$pin" -R "$repo"
printf '%s' "$pass" | gh secret set STORE_PASSWORD -R "$repo"
unset pass
base64 < "$store" | tr -d '\r\n' | gh secret set STORE_B64 -R "$repo"
echo "Certificate SHA-256: $pin"
