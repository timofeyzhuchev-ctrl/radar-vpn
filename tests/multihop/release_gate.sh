#!/usr/bin/env bash
# Synthetic log fixtures only. Never upload these as test evidence.
set -euo pipefail
file=$(mktemp)
trap 'rm -f "$file"' EXIT
reject() {
  if bash tools/verify-cascade.sh "$file" >/dev/null 2>&1; then
    echo "Invalid release proof accepted" >&2
    exit 1
  fi
}
reject
probe=': tun_dns_ip_youtube_ok routes_v4_v6 dns_config ipv6_unconfirmed'
one='verified_live_pair from_ru connect_ms=1'
two='verified_live_pair to_ru connect_ms=2'
printf '%s\n' "$probe" "$one" > "$file"
reject
printf '%s\n' "$two" >> "$file"
reject
printf '%s\n' "$probe" >> "$file"
bash tools/verify-cascade.sh "$file"
for extra in "$two" '::notice::no_eligible_pair' '::warning::pair_tests_rejected' 'failed_DNS' 'Traceback'; do
  printf '%s\n' "$probe" "$one" "$probe" "$two" "$extra" > "$file"
  reject
done
echo '9 release gate cases passed'
