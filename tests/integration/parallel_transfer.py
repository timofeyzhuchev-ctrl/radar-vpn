"""Exercise both branches of verified_transfer through the same isolated Xray pair.

Run with PYTHONPATH=.:tests/multihop python tests/integration/parallel_transfer.py
The HTTP, DNS and IP fixtures have no access to external services.
"""
import asyncio
from ipaddress import ip_address
from unittest.mock import patch

import loopback as lab
from export_profile import row
from backend import cascade, probe


def serve(handler):
    handler.server.observed.append((handler.client_address[0], handler.path))
    if handler.path == "/youtube":
        code, body = 204, b""
    elif handler.path == "/dns":
        code, body = 200, b'{"Status":0,"Answer":[{"type":1}]}'
    elif handler.path == "/download":
        code, body = 200, lab.PAYLOAD
    else:
        code, body = 404, b""
    handler.send_response(code)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


async def exercise(http, resolver, first, last, *, drop_udp):
    with patch("backend.protocols.goodip", return_value=lab.LO):
        route = cascade.test_route(row(first), row(last))
    start_http, start_dns = len(http.observed), len(resolver.observed)
    root = f"http://{lab.LO}:{http.server_port}"
    stages = []
    async with probe.via(route) as (client, port):
        with patch.multiple(probe, DNS=root+"/dns", YT=root+"/youtube", SPEED=root+"/download"):
            try:
                result = await probe.verified_transfer(
                    client, port, ip_address("192.0.2.1"), (ip_address("192.0.2.2"), "ZZ"),
                    mark=stages.append,
                )
            except ValueError as exc:
                assert drop_udp and str(exc) == "udp_dns"
            else:
                assert not drop_udp and result["dnsLoss"] == 0 and result["mbps"] > 0
    assert stages == ["dns", "youtube", "download", "udp_dns"]
    assert http.observed[start_http:] == [
        ("127.0.0.3", path) for path in ["/dns"] + ["/youtube"] * 3 + ["/download"]
    ]
    assert resolver.observed[start_dns:] == ["127.0.0.3"] * 3


def discard(handler):
    handler.server.observed.append(handler.client_address[0])


def suite(http, resolver, decoy):
    for vision in (False, True):
        nodes, servers = lab.topology(http, resolver, decoy, vision)
        a, b = nodes[:2]
        with lab.core(servers[0], a["port"]), lab.core(servers[1], b["port"]):
            with patch.object(lab.Handler, "do_GET", serve):
                asyncio.run(exercise(http, resolver, a, b, drop_udp=False))
                with patch.object(lab.Resolver, "handle", discard):
                    asyncio.run(exercise(http, resolver, a, b, drop_udp=True))
        print("parallel transfer and mandatory UDP verified, vision", vision)


if __name__ == "__main__":
    lab.main(suite)
