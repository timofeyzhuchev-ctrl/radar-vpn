#!/usr/bin/env bash
# Offline preflight. Print only the certificate digest. No private key export.
set +x
set -euo pipefail
export LC_ALL=C
store=${1:?Supply a local PKCS12 path}
expected=${2:-1eca095e6aed4fa552bbfd53ebe4daca2461dc69de49851128c131cbf54e22ba}
[[ -f "$store" && "$expected" =~ ^[A-Fa-f0-9]{64}$ ]] || exit 1
if [[ -z "${STORE_PASSWORD:-}" ]]; then
  [[ -t 0 ]] || exit 1
  read -rs -p 'Keystore password: ' STORE_PASSWORD
  echo >&2
  export STORE_PASSWORD
fi
args=(-J-Duser.language=en -J-Duser.country=US -keystore "$store" -storetype PKCS12 -storepass:env STORE_PASSWORD)
listing=$(keytool -list -v "${args[@]}")
[[ "$(grep -c '^Entry type:' <<<"$listing")" == 1 ]] && grep -q '^Entry type: PrivateKeyEntry' <<<"$listing" || {
  echo 'Expected one private key entry.' >&2
  exit 1
}
alias_name=$(sed -n 's/^Alias name: //p' <<<"$listing")
[[ -n "$alias_name" && "$alias_name" != *$'\n'* ]] || exit 1
actual=$(keytool -exportcert "${args[@]}" -alias "$alias_name" | openssl dgst -sha256 -r | cut -d' ' -f1)
[[ "$actual" == "${expected,,}" ]] || { echo 'Certificate mismatch. Nothing uploaded.' >&2; exit 1; }
printf '%s\n' "$actual"
