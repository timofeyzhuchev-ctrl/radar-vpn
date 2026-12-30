"""Read-only ADB sampling on a dedicated device with an existing RADAR tunnel.

Usage: python tests/device/soak.py > soak.jsonl
The monitor neither launches the app nor changes power, network or VPN settings.
It cannot prove uninterrupted packet delivery between samples.
"""

import argparse
import ipaddress
import json
import re
import statistics
import subprocess
import time

from network_check import shell

PACKAGE = "net.radarvpn.tv"


def tunnel_pair(addresses):
    by_interface = {}
    for line in addresses.splitlines():
        match = re.search(r"^\s*\d+:\s+(\S+)\s+inet6?\s+([^/ ]+)", line)
        if not match:
            continue
        try:
            address = str(ipaddress.ip_address(match[2]))
        except ValueError:
            continue
        by_interface.setdefault(match[1], set()).add(address)
    return any({"172.28.8.2", "fd52:ab01:23::2"} <= s for s in by_interface.values())


def pss(dump):
    match = re.search(r"\bTOTAL PSS:\s*(\d+)", dump) or re.search(
        r"^\s*TOTAL\s+(\d+)", dump, re.M
    )
    return int(match[1]) if match else None


def snapshot():
    process = shell("pidof", PACKAGE)
    if not process.isdecimal():
        raise ValueError()
    services = shell("dumpsys", "activity", "services", PACKAGE + "/.Tunnel")
    foreground = "isForeground=true" in services and PACKAGE in services
    paired = tunnel_pair(shell("ip", "-o", "addr", "show"))
    memory = pss(shell("dumpsys", "meminfo", PACKAGE))
    battery = shell("dumpsys", "battery")
    level = re.search(r"\blevel:\s*(\d+)", battery)
    external = re.findall(r"powered:\s*(true|false)", battery)
    return process, dict(
        foreground=foreground, paired=paired, pss_kib=memory,
        battery_level=int(level[1]) if level else None,
        external_power="true" in external if external else None,
    )


def observe(duration, interval, sample=snapshot, clock=time.monotonic, sleep=time.sleep):
    start = clock()
    first_pid = previous = None
    failures = gaps = changes = 0
    samples = []
    count = 0
    while True:
        now = clock()
        elapsed = now - start
        row = {"elapsed_s": round(elapsed, 2)}
        count += 1
        if previous is not None and now - previous > interval + 10:
            gaps += 1
        previous = now
        try:
            pid, values = sample()
            row.update(values)
            if first_pid is None:
                first_pid = pid
            elif pid != first_pid:
                changes += 1
                first_pid = pid
            if not values["foreground"] or not values["paired"] or not values["pss_kib"]:
                failures += 1
            if values["pss_kib"]:
                samples.append(values["pss_kib"])
        except (ValueError, OSError, subprocess.SubprocessError):
            failures += 1
            row["unavailable"] = True
        print(json.dumps(row), flush=True)
        if elapsed >= duration:
            break
        sleep(max(0, min(now + interval, start + duration) - clock()))
    result = dict(samples=count, failures=failures, gaps=gaps, process_changes=changes,
                  peak_pss_kib=max(samples, default=None),
                  median_pss_kib=statistics.median(samples) if samples else None)
    print(json.dumps(result), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=86400)
    parser.add_argument("--interval", type=int, default=300)
    args = parser.parse_args()
    if not 15 <= args.interval <= min(args.seconds, 900) or args.seconds > 7 * 86400:
        parser.error("Require 15 <= interval <= 900 and interval <= duration <= 7 days")
    result = observe(args.seconds, args.interval)
    raise SystemExit(int(any(result[k] for k in ("failures", "gaps", "process_changes"))))
