"""PYTHONPATH=. python tests/integration/vision_udp.py (local Xray only).

The client's requested UDP destination is loopback:443. The exit maps only
that destination to a disposable UDP echo listener on a high loopback port.
"""
import importlib.util
from pathlib import Path
import secrets
import socket
import socketserver
import threading
from unittest.mock import patch

from backend import adapters, protocols

spec = importlib.util.spec_from_file_location(
    "radar_loopback", Path(__file__).parents[1] / "multihop" / "loopback.py"
)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        payload, sock = self.request
        self.server.seen.append(self.client_address[0])
        sock.sendto(payload, self.client_address)


def build_outbound(meta, flow):
    uri = (
        f"vless://{meta['auth']}@unit.invalid:{meta['port']}?type=tcp&security=reality"
        f"&sni=radar.test&pbk={meta['pbk']}&sid=aba1&flow={flow}"
    )
    node = next(iter(adapters.records(uri).values()))
    with patch.object(protocols, "goodip", return_value=lab.LO):
        outbound = protocols.outbound(node, lab.LO)
    assert outbound["settings"]["flow"] == flow
    return outbound


def client(meta, flow, port, entry=None):
    exit_node = build_outbound(meta, flow)
    chain = [exit_node]
    if entry:
        first = build_outbound(entry, entry["flow"])
        first["tag"] = "radar-entry"
        exit_node["streamSettings"]["sockopt"] = dict(dialerProxy=first["tag"])
        chain.append(first)
    return dict(
        log=dict(loglevel="none"),
        inbounds=[dict(
            protocol="dokodemo-door", listen=lab.LO, port=port,
            settings=dict(network="udp,tcp", address=lab.LO, port=443),
        )],
        outbounds=chain,
    )


def exchange(echo, port, expected, label):
    before = len(echo.seen)
    payload = secrets.token_bytes(128)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3 if expected else 2)
        sock.sendto(payload, (lab.LO, port))
        try:
            result = sock.recv(200)
        except TimeoutError:
            result = None
    assert result == (payload if expected else None), label
    assert echo.seen[before:] == (["127.0.0.3"] if expected else []), label
    print(label, "echo verified" if expected else "control blocked", flush=True)


def cascade(echo, cover, meta, server):
    entry, first = lab.server(cover, False, True)
    first["outbounds"][0]["settings"] = dict(firewall=[
        dict(action="allow", network="tcp", ip=["127.0.0.1/32"], port=str(meta["port"])),
        dict(action="block", network="tcp,udp"),
    ])
    # Only the entry can reach the echo via this exit. Even an otherwise
    # valid direct connection must fail. Keep the same client across outages.
    server["routing"]["rules"][0]["source"] = ["127.0.0.2/32"]
    flow = "xtls-rprx-vision-udp443"
    port = lab.port()
    with lab.core(server, meta["port"]) as last:
        with lab.core(client(meta, flow, port), port):
            exchange(echo, port, False, "direct to restricted exit")
        with lab.core(client(meta, flow, port, entry), port):
            with lab.core(first, entry["port"]):
                exchange(echo, port, True, "two hops")
            exchange(echo, port, False, "entry down")
            with lab.core(first, entry["port"]):
                exchange(echo, port, True, "entry restored")
                lab.terminate(last)
                exchange(echo, port, False, "exit down")
                with lab.core(server, meta["port"]):
                    exchange(echo, port, True, "exit restored")


def exercise(http, resolver, cover):
    with socketserver.UDPServer((lab.LO, 0), Echo) as echo:
        echo.seen = []
        threading.Thread(target=echo.serve_forever, daemon=True).start()
        try:
            meta, server = lab.server(cover, False, True)
            port = echo.server_address[1]
            target = server["outbounds"][0]
            target["sendThrough"] = "127.0.0.3"
            target["settings"] = dict(
                redirect=f"{lab.LO}:{port}",
                firewall=[
                    dict(action="allow", network="udp", ip=["127.0.0.1/32"], port=str(port)),
                    dict(action="block", network="tcp,udp"),
                ],
            )
            server["outbounds"].append(dict(protocol="blackhole", tag="reject"))
            server["routing"] = dict(rules=[
                dict(type="field", ip=["127.0.0.1/32"], network="udp",
                     port="443", outboundTag="forward"),
                dict(type="field", network="tcp,udp", outboundTag="reject"),
            ])
            with lab.core(server, meta["port"]):
                for flow in ("xtls-rprx-vision", "xtls-rprx-vision-udp443"):
                    client_port = lab.port()
                    config = client(meta, flow, client_port)
                    with lab.core(config, client_port):
                        exchange(echo, client_port, flow.endswith("-udp443"), flow)
            cascade(echo, cover, meta, server)
        finally:
            echo.shutdown()


if __name__ == "__main__":
    lab.main(exercise)
