"""Second UID and a local-only DNS sink for the Android emulator test."""

from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import socket
import socketserver
import threading

import loopback as lab
from network_check import shell

APP = "net.radarvpn.observer"
QUESTION = b"\x05radar\x04test\0\0\x01\0\x01"
REPLY = bytes.fromhex("81800001000100000000") + QUESTION + bytes.fromhex(
    "c00c000100010000001e0004c0000201"
)


def respond(server, address, message, tcp):
    if len(message) != 28 or message[12:] != QUESTION or message[0] != 42:
        return None
    if message[1] not in ((2, 3) if tcp else (0, 1)):
        return None
    server.observed.append((address[0], message[1]))
    return message[:2] + REPLY


class Datagram(socketserver.BaseRequestHandler):
    def handle(self):
        message, sock = self.request
        response = respond(self.server, self.client_address, message, False)
        if response:
            sock.sendto(response, self.client_address)


class Stream(socketserver.StreamRequestHandler):
    timeout = 4

    def handle(self):
        if self.rfile.read(2) != b"\0\x1c":
            return
        response = respond(self.server, self.client_address, self.rfile.read(28), True)
        if response:
            self.wfile.write(len(response).to_bytes(2, "big") + response)


class Peer:
    def __init__(self, channel, marker, tcp, udp, folder):
        self.folder = Path(folder)
        self.index = 0
        self.channel = channel
        self.marker = marker
        self.observed = []
        self.dns = {"tcp": tcp, "udp": udp}
        for server in self.dns.values():
            server.observed = self.observed
        channel.settimeout(21)
        self.stream = channel.makefile("rb")
        uid = self.stream.readline(64).decode().strip().split()
        assert len(uid) == 2 and uid[0] == "uid" and uid[1].isdigit()
        assert shell("pm", "list", "packages", "-U", APP) == f"package:{APP} uid:{uid[1]}"
        other = shell("pm", "list", "packages", "-U", "net.radarvpn.lab")
        assert other.startswith("package:net.radarvpn.lab uid:") and not other.endswith(":" + uid[1])
        print("independent observer UID confirmed", flush=True)

    def send(self, action, port, sha=""):
        payload = json.dumps(dict(action=action, port=port, sha=sha)) + "\n"
        self.channel.sendall(payload.encode())
        result = self.stream.readline(512).decode().strip()
        if result != action:
            if result.startswith("failed "):
                raise RuntimeError(result)
            raise RuntimeError("missing peer response for " + action)

    def boundary(self, action):
        self.send(action, self.marker.getsockname()[1])
        packet, _ = self.marker.recvfrom(64)
        assert packet == ("RADAR-LAB-NIC-" + action).encode()

    def configure(self, exit_cfg):
        # Disposable lab only. Classify exit routing locally, never emit logs.
        self.index += 1
        exit_cfg["log"] = dict(loglevel="warning", access=str(self.folder / str(self.index)))
        # Each listener is bound to loopback only. Only the controlled entry
        # may reach it through this exit. Keep the normal SOCKS DNS check.
        for network, server in self.dns.items():
            port = server.server_address[1]
            tag = "observer-" + network
            exit_cfg["routing"]["rules"].insert(0, dict(
                type="field", source=["127.0.0.2/32"], network=network,
                ip=["192.0.2.53/32", "2001:db8::53/128"], port="53", outboundTag=tag))
            exit_cfg["outbounds"].append(dict(
                tag=tag, protocol="freedom", sendThrough="127.0.0.3",
                settings=dict(redirect=f"{lab.LO}:{port}", firewall=[
                    dict(action="allow", network=network, ip=["127.0.0.1/32"], port=str(port)),
                    dict(action="block", network="tcp,udp")])))

    def check(self, http, sha, blocked):
        count = len(self.observed)
        before = len(http.observed)
        try:
            self.send("blocked" if blocked else "live", http.server_port, sha)
        except Exception:
            print("observer sink counts", len(http.observed) - before, len(self.observed) - count)
            routes = shell("ip", "-6", "route", "show", "table", "all").splitlines()
            addresses = shell("ip", "-6", "addr", "show")
            print("tun6 defaults", sum(r.startswith("default dev tun") for r in routes),
                  "address state", ["tentative" if "tentative" in line else "present"
                                    for line in addresses.splitlines() if "fd52:ab01:23::2" in line])
            events = b"".join(f.read_bytes() for f in self.folder.iterdir())
            for tag in (b"observer-tcp", b"observer-udp", b"resolver", b"reject", b"forward"):
                print("exit route count", tag.decode(), events.count(tag))
            raise
        expected = [] if blocked else [("127.0.0.3", i) for i in range(4)]
        assert sorted(self.observed[count:]) == expected, "DNS path mismatch"
        assert http.observed[before:] == ["127.0.0.3"] * (0 if blocked else 2)


@contextmanager
def observer(mapped):
    with tempfile.TemporaryDirectory() as folder, \
            socket.socket() as listener, socket.socket(type=socket.SOCK_DGRAM) as marker, \
            socketserver.ThreadingTCPServer((lab.LO, 0), Stream) as tcp, \
            socketserver.UDPServer((lab.LO, 0), Datagram) as udp:
        listener.bind((lab.LO, 0))
        listener.listen(1)
        listener.settimeout(20)
        marker.bind((lab.LO, 0))
        marker.settimeout(6)
        port = listener.getsockname()[1]
        for server in (tcp, udp):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with mapped(port, local=True):
                shell("am", "start", "-n", APP + "/.Observer", "--ei", "port", str(port))
                with listener.accept()[0] as channel:
                    peer = Peer(channel, marker, tcp, udp, folder)
                    peer.boundary("begin")
                    yield peer
                    peer.boundary("end")
        finally:
            shell("am", "force-stop", APP)
            tcp.shutdown()
            udp.shutdown()
