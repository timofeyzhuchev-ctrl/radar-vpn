"""Experimental single Xray JSON for manual Happ testing. No subscription endpoint."""
import argparse
import json
import os
import time
from pathlib import Path

from backend import cascade
from tools.catalog_check import fetch


def profile(first, last, now):
    for row in (first, last):
        if not cascade.eligible(row, now) or cascade.expiry(row, 360) - now < cascade.MIN_VALID:
            raise ValueError("No fresh public route")
    if first["id"] == last["id"] or first["node"]["host"] == last["node"]["host"]:
        raise ValueError("Two distinct endpoints required")
    return {
        "remarks": f"RADAR test {first['country']} → {last['country']}",
        "log": {"loglevel": "none"},
        "dns": {"servers": ["1.1.1.1"], "queryStrategy": "UseIPv4"},
        "outbounds": cascade.test_route(first, last),
        "routing": {
            "domainStrategy": "AsIs",
            "rules": [{"type": "field", "network": "tcp,udp", "outboundTag": "exit"}],
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("entry", help="public entry ID from RADAR")
    parser.add_argument("exit", help="public exit ID from RADAR")
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    rows = fetch("hub")["servers"]
    try:
        a, b = ([r for r in rows if r.get("id") == key] for key in (args.entry, args.exit))
        if len(a) != 1 or len(b) != 1:
            raise ValueError()
        result = profile(a[0], b[0], int(time.time()))
    except (KeyError, ValueError, TypeError):
        parser.error("Select two different eligible public VLESS servers from the current catalogue.")
    with os.fdopen(os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
