"""Local sockets only. Two independent VLESS/REALITY servers, origin-restricted exit."""

import contextlib
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import socketserver
import subprocess
import tempfile
import threading
import time
import uuid

XR = os.getenv("XRAY", "./xray")
SB = os.environ.get("SING_BOX")
LO = "127.0.0.1"
PAYLOAD = os.urandom(524288)
AUTH = uuid.uuid4().hex


class Resolver(socketserver.BaseRequestHandler):
    # A test-only A record. No upstream DNS or external name resolution.
    def handle(self):
        msg, sock = self.request
        if msg[12:] != b"\x03www\x07youtube\x03com\x00\x00\x01\x00\x01":
            return
        self.server.observed.append(self.client_address[0])
        header = msg[:2] + bytes.fromhex("81800001000100000000")
        answer = bytes.fromhex("c00c000100010000001e0004c0000201")
        sock.sendto(header + msg[12:] + answer, self.client_address)


def dns_probe(resolver, n):
    before = len(resolver.observed)
    subprocess.run(
        [
            "java",
            "-cp",
            os.environ["RADAR_CP"],
            "net.radarvpn.tv.MultiHopTest",
            "udp",
            str(n),
        ],
        env=dict(os.environ, RADAR_LAB_AUTH=AUTH),
        check=True,
        timeout=8,
    )
    assert resolver.observed[before:] == ["127.0.0.3"], "UDP did not use exit"


def port():
    with socket.socket() as s:
        s.bind((LO, 0))
        return s.getsockname()[1]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.observed.append(self.client_address[0])
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()
        self.wfile.write(PAYLOAD)


def listening(proc, n):
    for _ in range(80):
        if proc.poll() is not None:
            raise RuntimeError("local core startup failed")
        try:
            socket.create_connection((LO, n), 0.1).close()
            return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError("listener")


def terminate(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(3)


@contextlib.contextmanager
def core(config, n, binary=XR):
    args = [binary, "run", "-c", "stdin:" if binary == XR else "stdin"]
    p = subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        p.stdin.write(json.dumps(config))
        p.stdin.close()
        listening(p, n)
        yield p
    finally:
        terminate(p)


def server(decoy, exit_node, vision):
    # Ephemeral lab credentials only. Never print configs, keys or subscription data.
    keys = subprocess.check_output([XR, "x25519"], text=True, timeout=5).splitlines()
    private, public = [line.split(": ", 1)[1] for line in keys[:2]]
    n = port()
    flow = "xtls-rprx-vision" if vision else ""
    user = str(uuid.uuid4())
    meta = dict(auth=user, pbk=public, port=n, flow=flow)
    sec = dict(
        target=f"{LO}:{decoy}",
        serverNames=["radar.test"],
        privateKey=private,
        shortIds=["aba1"],
    )
    inbound = dict(
        listen=LO,
        port=n,
        protocol="vless",
        settings=dict(clients=[dict(id=user, flow=flow)], decryption="none"),
        streamSettings=dict(network="tcp", security="reality", realitySettings=sec),
    )
    config = dict(
        log=dict(loglevel="none"),
        inbounds=[inbound],
        outbounds=[
            dict(
                protocol="freedom",
                tag="forward",
                sendThrough="127.0.0.3" if exit_node else "127.0.0.2",
            )
        ],
    )
    if exit_node:
        config["outbounds"].append(dict(protocol="blackhole", tag="reject"))
        config["routing"] = dict(
            rules=[
                dict(type="field", source=["127.0.0.2/32"], outboundTag="forward"),
                dict(type="field", network="tcp,udp", outboundTag="reject"),
            ]
        )
    return meta, config


def client(pair, n, engine):
    if engine == XR:
        obs = json.loads(
            subprocess.check_output(
                [
                    "java",
                    "-cp",
                    os.environ["RADAR_CP"],
                    "net.radarvpn.tv.MultiHopTest",
                    "lab",
                ],
                input=json.dumps(pair),
                text=True,
                timeout=8,
            )
        )
        return dict(
            log=dict(loglevel="none"),
            inbounds=[
                dict(
                    protocol="socks",
                    listen=LO,
                    port=n,
                    settings=dict(
                        auth="password",
                        accounts=[dict(user="radar", **{"pass": AUTH})],
                        ip=LO,
                        udp=True,
                    ),
                )
            ],
            outbounds=obs,
        )

    def hop(h, tag):
        return dict(
            type="vless",
            tag=tag,
            server=LO,
            server_port=h["port"],
            uuid=h["auth"],
            flow=h["flow"],
            tls=dict(
                enabled=True,
                server_name="radar.test",
                utls=dict(enabled=True, fingerprint="chrome"),
                reality=dict(enabled=True, public_key=h["pbk"], short_id="aba1"),
            ),
        )

    a, b = hop(pair[0], "entry"), hop(pair[1], "exit")
    b["detour"] = "entry"
    return dict(
        log=dict(disabled=True),
        inbounds=[dict(type="socks", listen=LO, listen_port=n)],
        outbounds=[b, a],
        route=dict(final="exit"),
    )


def probe(http, n, engine, expected=True):
    before = len(http.observed)
    login = ["--proxy-user", "radar:" + AUTH] if engine == XR else []
    r = subprocess.run(
        [
            "curl",
            *login,
            "--noproxy",
            "",
            "--proxy",
            f"socks5h://{LO}:{n}",
            "--max-time",
            "4",
            "-sf",
            f"http://{LO}:{http.server_port}/test",
        ],
        stdout=subprocess.PIPE,
        timeout=6,
    )
    if expected:
        assert r.returncode == 0 and r.stdout == PAYLOAD, (
            "transfer failed",
            r.returncode,
        )
        assert http.observed[before:] == [
            "127.0.0.3"
        ], "direct or entry address reached sink"
    else:
        assert (
            r.returncode in (28, 52, 56, 97) and len(http.observed) == before
        ), "unexpected fallback"


def topology(http, resolver, decoy, vision):
    a, first = server(decoy, False, vision)
    b, last = server(decoy, True, vision)
    # Standby processes use new UUIDs, REALITY credentials and TCP listeners.
    c, backup_entry = server(decoy, False, vision)
    d, backup_exit = server(decoy, True, vision)
    assert len({row["port"] for row in (a, b, c, d)}) == 4
    # Allow exactly the next loopback listener. Keep all other destinations blocked.
    for config, target in ((first, b["port"]), (last, http.server_port)):
        config["outbounds"][0]["settings"] = dict(
            firewall=[
                dict(
                    action="allow", network="tcp", ip=["127.0.0.1/32"], port=str(target)
                ),
                dict(action="block", network="tcp,udp"),
            ]
        )
    # Translate only the lab DNS probe at the exit. Forwarding is restricted
    # to the controlled loopback listener, including on negative paths.
    dns_port = resolver.server_address[1]
    last["outbounds"].append(
        dict(
            protocol="freedom",
            tag="resolver",
            sendThrough="127.0.0.3",
            settings=dict(
                redirect=f"{LO}:{dns_port}",
                firewall=[
                    dict(
                        action="allow",
                        network="udp",
                        ip=["127.0.0.1/32"],
                        port=str(dns_port),
                    ),
                    dict(action="block", network="tcp,udp"),
                ],
            ),
        )
    )
    last["routing"]["rules"].insert(
        0,
        dict(
            type="field",
            network="udp",
            source=["127.0.0.2/32"],
            ip=["1.1.1.1/32"],
            port="53",
            outboundTag="resolver",
        ),
    )
    backup_entry["outbounds"] = copy.deepcopy(first["outbounds"])
    backup_entry["outbounds"][0]["settings"]["firewall"].insert(
        0, dict(action="allow", network="tcp", ip=["127.0.0.1/32"], port=str(d["port"]))
    )
    backup_exit["outbounds"] = copy.deepcopy(last["outbounds"])
    backup_exit["routing"] = copy.deepcopy(last["routing"])
    return (a, b, c, d), (first, last, backup_entry, backup_exit)


def run(http, resolver, decoy, engine, vision):
    nodes, servers = topology(http, resolver, decoy, vision)
    a, b, c, d = nodes
    first, last, backup_entry, backup_exit = servers
    n = port()
    cfg = client([a, b], n, engine)
    with core(first, a["port"]) as entry, core(last, b["port"]) as exit_proc:
        with core(cfg, n, engine):
            probe(http, n, engine)
            if engine == XR:
                dns_probe(resolver, n)
                print(
                    "Android Direct.dns via two VLESS hops and test-only UDP resolver passed"
                )
            terminate(entry)
            probe(http, n, engine, False)
        # Rebuild the client controller on failover, just like Android. In-flight
        # retries from an old controller must not overlap the next measurement.
        with core(first, a["port"]):
            with core(cfg, n, engine):
                probe(http, n, engine)
                terminate(exit_proc)
                probe(http, n, engine, False)
            with core(last, b["port"]), core(cfg, n, engine):
                probe(http, n, engine)
    # Leave the failed service down during each replacement. Only the backup
    # listener can complete the next transfer. Keep the other leg unchanged.
    with core(first, a["port"]) as old_in, core(last, b["port"]) as old_out:
        with core(cfg, n, engine):
            probe(http, n, engine)
            terminate(old_in)
            probe(http, n, engine, False)
        with core(backup_entry, c["port"]):
            with core(client([c, b, "entry"], n, engine), n, engine):
                probe(http, n, engine)
                if engine == XR:
                    dns_probe(resolver, n)
                terminate(old_out)
                probe(http, n, engine, False)
            with core(backup_exit, d["port"]), core(
                client([c, d, "exit"], n, engine), n, engine
            ):
                probe(http, n, engine)
                if engine == XR:
                    dns_probe(resolver, n)
    print(
        Path(engine).name,
        "Vision" if vision else "VLESS",
        "REALITY",
        "6 × 524288 bytes, exit source verified, outages blocked, restarts and two replacements passed",
    )


class Cover(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(4)
        try:
            with self.server.ctx.wrap_socket(self.request, server_side=True) as stream:
                stream.recv(1024)
        except OSError:
            pass


def main(suite=None):
    with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(
        (LO, 0), Handler
    ) as http:
        key = str(Path(folder) / "key.pem")
        cert = str(Path(folder) / "cert.pem")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=radar.test",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            check=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        )
        with socketserver.ThreadingTCPServer(
            (LO, 0), Cover
        ) as cover, socketserver.UDPServer((LO, 0), Resolver) as resolver:
            resolver.observed = []
            cover.daemon_threads = True
            cover.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            cover.ctx.load_cert_chain(cert, key)
            cover.ctx.set_alpn_protocols(["h2"])
            cover.ctx.set_ecdh_curve("X25519")
            http.observed = []
            for srv in (cover, http, resolver):
                threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                if suite:
                    return suite(http, resolver, cover.server_address[1])
                for engine in filter(None, [XR, SB]):
                    for vision in (False, True):
                        run(http, resolver, cover.server_address[1], engine, vision)
            finally:
                resolver.shutdown()
                cover.shutdown()
                http.shutdown()


if __name__ == "__main__":
    main()
