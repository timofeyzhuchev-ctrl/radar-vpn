#!/usr/bin/env bash
# A safe "no pair" outcome is useful in CI but never qualifies a release.
set -euo pipefail
log=$1
test -s "$log"
if grep -Eq 'no_eligible_pair|pair_tests_rejected|Traceback|failed_' "$log"; then
  echo 'Live cascade rejected or unavailable' >&2
  exit 1
fi
for direction in from_ru to_ru; do
  test "$(grep -Ec "^verified_live_pair $direction connect_ms=[1-9][0-9]*$" "$log")" = 1
done
test "$(grep -c 'tun_dns_ip_youtube_ok routes_v4_v6 dns_config' "$log")" = 2
