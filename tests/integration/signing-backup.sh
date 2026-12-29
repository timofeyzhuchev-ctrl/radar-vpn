#!/usr/bin/env bash
# Offline throwaway fixture. Never use a real signing identity in CI.
set +x
set -euo pipefail
umask 077
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
export STORE_PASSWORD=$(openssl rand -hex 24)
store="$dir/test.p12"
keytool -genkeypair -keyalg RSA -keystore "$store" -alias fixture -storetype PKCS12 \
  -storepass:env STORE_PASSWORD -dname CN=Fixture -validity 3
pin=$(keytool -exportcert -alias fixture -keystore "$store" -storepass:env STORE_PASSWORD \
  | openssl dgst -sha256 -r | cut -d' ' -f1)
[[ "$(bash tools/check-signing-key.sh "$store" "$pin")" == "$pin" ]]
if bash tools/check-signing-key.sh "$store"; then exit 1; fi
if STORE_PASSWORD=wrong bash tools/check-signing-key.sh "$store" "$pin"; then exit 1; fi
keytool -exportcert -alias fixture -keystore "$store" -storepass:env STORE_PASSWORD \
  | keytool -importcert -noprompt -storetype PKCS12 -alias fixture \
      -keystore "$dir/public.p12" -storepass:env STORE_PASSWORD
if bash tools/check-signing-key.sh "$dir/public.p12" "$pin"; then exit 1; fi
echo '4 signing backup checks passed'
