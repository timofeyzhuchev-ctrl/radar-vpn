"""Check the actual exported JSON, then exercise its outbounds in an isolated lab."""

import json
import subprocess
import sys
import asyncio
from unittest.mock import patch

import loopback as lab
from backend.cascade import profile, test_route
from backend import probe


def row(h):
    return {
        "node": dict(
            proto="vless",
            network="tcp",
            host=lab.LO,
            port=h["port"],
            auth=h["auth"],
            flow=h["flow"],
            security="reality",
            sni="radar.test",
            pbk=h["pbk"],
            sid="aba1",
        )
    }


def check(cfg):
    subprocess.run(
        [lab.SB, "check", "-c", "stdin"],
        input=json.dumps(cfg),
        text=True,
        timeout=10,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


async def check_xray(http, a, b):
    # Lab only. Restrict both proxy listeners and the receiver to loopback.
    with patch("backend.protocols.goodip", return_value=lab.LO):
        route = test_route(row(a), row(b))
    before = len(http.observed)
    async with probe.via(route) as (client, _):
        r = await client.get(f"http://{lab.LO}:{http.server_port}/test")
        assert r.content == lab.PAYLOAD and http.observed[before:] == ["127.0.0.3"]


def suite(http, resolver, cover):
    for vision in (False, True):
        nodes, servers = lab.topology(http, resolver, cover, vision)
        a, b = nodes[:2]
        first, last = servers[:2]
        cfg = profile(row(a), row(b))
        check(cfg)
        tls = row(a)
        tls["node"]["security"] = "tls"
        check(profile(tls, row(b)))
        print(
            "sing-box TUN config check passed, REALITY pair and TLS entry, vision",
            vision,
        )
        with lab.core(first, a["port"]), lab.core(last, b["port"]):
            asyncio.run(check_xray(http, a, b))
        print("Xray production probe route passed, vision", vision)
        if "--check-only" in sys.argv:
            continue
        # Keep detour, DNS, route and TLS unchanged. SOCKS replaces only the iOS TUN.
        n = lab.port()
        cfg["inbounds"] = [dict(type="socks", listen=lab.LO, listen_port=n)]
        with lab.core(first, a["port"]) as entry, lab.core(last, b["port"]) as end:
            with lab.core(cfg, n, lab.SB):
                lab.probe(http, n, lab.SB)
                lab.terminate(entry)
                lab.probe(http, n, lab.SB, False)
            with lab.core(first, a["port"]), lab.core(cfg, n, lab.SB):
                lab.probe(http, n, lab.SB)
                lab.terminate(end)
                lab.probe(http, n, lab.SB, False)
        print("export detour transfer and both outages passed, vision", vision)


if __name__ == "__main__":
    lab.main(suite)
