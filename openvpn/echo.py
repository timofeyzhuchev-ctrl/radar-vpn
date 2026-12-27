"""Test TLS and TCP/UDP through a real disposable OpenVPN peer, never a public feed."""

import json, secrets, socket, subprocess, sys, threading, time
from pathlib import Path
from contextlib import closing
import struct

profile = "client\ndev tun\nremote test-server 1194\nproto udp\nremote-cert-tls server\nauth SHA256\ndata-ciphers AES-256-GCM\n"
for tag, file in (
    ("ca", "ca.crt"),
    ("cert", "client.crt"),
    ("key", "client.key"),
    ("tls-crypt", "tlscrypt.key"),
):
    profile += f"<{tag}>\n{Path(file).read_text().strip()}\n</{tag}>\n"


def auth(port):
    s = socket.create_connection(("127.0.0.1", port), 8)
    s.sendall(bytes([5, 1, 2]))
    assert s.recv(2) == bytes([5, 2])
    s.sendall(b"\1\5radar" + bytes([len(password)]) + password.encode())
    assert s.recv(2) == bytes([1, 0])
    return s


def echo(s):
    if s.type == socket.SOCK_STREAM:
        conn, _ = s.accept()
        with conn:
            conn.sendall(conn.recv(128))
    else:
        data, addr = s.recvfrom(128)
        s.sendto(data, addr)


with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
    tcp.bind(("10.8.0.1", 0))
    tcp.listen()
    udp.bind(tcp.getsockname())
    for server in (tcp, udp):
        threading.Thread(target=echo, args=(server,), daemon=True).start()
    password = secrets.token_hex(20)
    with subprocess.Popen([sys.argv[1]], stdin=-1, stdout=-1) as p:
        try:
            p.stdin.write(
                (
                    json.dumps(
                        dict(profile=profile, address="127.0.0.1", password=password)
                    )
                    + "\n"
                ).encode()
            )
            p.stdin.flush()
            port = int(p.stdout.readline())
            token = secrets.token_bytes(32)
            dest = (
                b"\1"
                + socket.inet_aton("10.8.0.1")
                + struct.pack("!H", tcp.getsockname()[1])
            )
            with auth(port) as s:
                s.sendall(b"\5\1\0" + dest)
                assert s.recv(10, socket.MSG_WAITALL)[:2] == b"\5\0"
                s.sendall(token)
                assert s.recv(len(token), socket.MSG_WAITALL) == token
                print("OpenVPN TCP passed", flush=True)
            with auth(port) as s, socket.socket(type=socket.SOCK_DGRAM) as u:
                s.sendall(b"\5\3\0\1" + bytes(6))
                reply = s.recv(10, socket.MSG_WAITALL)
                assert reply[:2] == b"\5\0"
                u.settimeout(10)
                u.sendto(
                    bytes(3) + dest + token,
                    ("127.0.0.1", int.from_bytes(reply[-2:], "big")),
                )
                assert u.recv(1024)[10:] == token
                print("OpenVPN UDP passed", flush=True)
        finally:
            p.kill()
