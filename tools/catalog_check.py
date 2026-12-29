"""Read-only preflight for the rc.23 Multi-Hop test, never a proof of connectivity."""

import concurrent.futures
import ipaddress
import json
import re
import time
import urllib.request
import uuid
from collections import Counter

SERVICES = ("hub", "reserve")


def classify(row, now):
    if any(k in row for k in ("trial", "individual", "private", "lease")):
        return "unexpected_private_marker"
    if (
        not -90 <= now - row["checked"] < 360
        or row.get("remaining") == 0
        or (row.get("expires") and row["expires"] <= now)
    ):
        return "expired"
    if (
        not row.get("youtube")
        or row.get("mbps", 0) <= 0
        or not re.fullmatch("[A-Z]{2}", row["country"])
        or not re.fullmatch("[a-zA-Z0-9_-]{1,80}", row["id"])
    ):
        return "metadata"
    node = row["node"]
    if node["proto"] != "vless" or node.get("network") not in ("tcp", "raw"):
        return "protocol"
    if (
        node["security"] not in ("tls", "reality")
        or not re.fullmatch("[a-zA-Z0-9.-]{1,253}", node["sni"])
        or (node.get("flow") or "") not in ("", "xtls-rprx-vision")
        or node.get("allowInsecure")
        or node.get("insecure")
        or not 1 <= node["port"] <= 65535
        or str(uuid.UUID(node["auth"])) != node["auth"].lower()
    ):
        return "transport"
    if node["security"] == "reality" and (
        not re.fullmatch("[A-Za-z0-9_-]{43}", node["pbk"])
        or not re.fullmatch("([a-fA-F0-9]{2}){0,8}", node["sid"])
    ):
        return "reality"
    host = ipaddress.IPv4Address(node["host"])
    a, b = host.packed[:2]
    if (
        not host.is_global
        or host.is_multicast
        or a >= 224
        or a == 198
        and b in (18, 19, 51)
        or a == 192
        and b in (0, 88)
        or a == 203
        and b == 0
    ):
        return "address"
    return "ru" if row["country"] == "RU" else "foreign"


def fetch(service):
    url = f"https://radar-vpn-{service}.onrender.com/v1/servers"
    with urllib.request.urlopen(url, timeout=24) as response:
        data = response.read(4_000_001)
        if response.url != url or len(data) > 4_000_000:
            raise ValueError()
        result = json.loads(data)
        if not isinstance(result["servers"], list):
            raise ValueError()
        return result


def inspect(sources, now):
    summary = {}
    hosts = {"ru": set(), "foreign": set()}
    ids = set()
    for service, catalog in sources.items():
        if catalog is None:
            summary[service] = {"unavailable": True}
            continue
        rows = catalog["servers"]
        reasons = Counter()
        for row in rows:
            try:
                reason = classify(row, now)
                if reason in hosts and row["id"] not in ids:
                    ids.add(row["id"])
                    hosts[reason].add(row["node"]["host"])
            except (ValueError, TypeError, AttributeError, KeyError):
                reason = "invalid"
            reasons[reason] += 1
        summary[service] = dict(total=len(rows), outcomes=dict(reasons))
    summary["distinctHosts"] = {k: len(v) for k, v in hosts.items()}
    summary["candidatePairOnly"] = bool(
        hosts["ru"] and hosts["foreign"] and len(hosts["ru"] | hosts["foreign"]) >= 2
    )
    return summary


if __name__ == "__main__":
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        tasks = {k: pool.submit(fetch, k) for k in SERVICES}
        data = {}
        for name, future in tasks.items():
            try:
                data[name] = future.result()
            except Exception:
                data[name] = None
    report = inspect(data, int(time.time()))
    print(json.dumps(report, ensure_ascii=False))
    if any(
        report[k].get("outcomes", {}).get("unexpected_private_marker") for k in SERVICES
    ):
        raise SystemExit(2)
    if all(report[k].get("unavailable") for k in SERVICES):
        raise SystemExit(3)
    raise SystemExit(0 if report["candidatePairOnly"] else 1)
