"""Run two controlled Android TUN chains. No public endpoints or real subscriptions."""

import base64
from contextlib import contextmanager
import hashlib
import json
import socket
import subprocess
import time

import loopback as lab
from peer import observer
from network_check import shell, ui, click


def reverse(port, remove=False, local=False):
    endpoint = f"localabstract:radar-observer-{port}" if local else f"tcp:{port}"
    subprocess.run(
        [
            "adb",
            "reverse",
            *(["--remove", endpoint] if remove else [endpoint, f"tcp:{port}"]),
        ],
        check=True,
        timeout=10,
        stdout=subprocess.DEVNULL,
    )


@contextmanager
def mapped(port, local=False):
    reverse(port, local=local)
    try:
        yield
    finally:
        reverse(port, remove=True, local=local)


def suite(http, resolver, decoy):
    run(http, resolver, decoy)
    shell("am", "force-stop", "net.radarvpn.lab")
    with observer(mapped) as peer:
        run(http, resolver, decoy, peer)
        shell("am", "force-stop", "net.radarvpn.lab")
        time.sleep(1)  # Let Android withdraw the VPN before the final NIC control.


def run(http, resolver, decoy, peer=None):
    digest = base64.b64encode(hashlib.sha256(lab.PAYLOAD).digest()).decode()
    print("test client", "independent UID" if peer else "VPN process", flush=True)
    with socket.socket() as control:
        control.bind((lab.LO, 0))
        control.listen(1)
        control.settimeout(25)
        port = control.getsockname()[1]
        with mapped(port):
            shell(
                "am",
                "start",
                "-n",
                r"net.radarvpn.lab/net.radarvpn.tv.Lab\$Consent",
                "--ez", "external", str(bool(peer)).lower(),
                "--ei",
                "port",
                str(port),
            )
            time.sleep(2)
            button = ui().find(".//*[@resource-id='android:id/button1']")
            if button is not None and button.get("package") in (
                "com.android.vpndialogs",
                "android",
            ):
                click(button)
            with control.accept()[0] as channel:
                channel.settimeout(26)
                stream = channel.makefile("rb")

                def status(expected):
                    result = stream.readline(128).decode().strip()
                    if result != expected:
                        if result.startswith("failed "):
                            raise RuntimeError(result)
                        raise RuntimeError("No confirmation of " + expected)

                def verify(action, **values):
                    tcp = len(http.observed)
                    dns = len(resolver.observed)
                    if peer and action == "outage":
                        peer.check(http, digest, True)
                        print("peer blocked with dead leg before clear", flush=True)
                    start = time.monotonic()
                    channel.sendall(
                        (json.dumps(dict(action=action, **values)) + "\n").encode()
                    )
                    if action == "stop":
                        return
                    blocked = action == "outage"
                    status("blocked" if blocked else "passed")
                    if peer:
                        peer.check(http, digest, blocked)
                    assert http.observed[tcp:] == ["127.0.0.3"] * (0 if blocked else 2)
                    assert resolver.observed[dns:] == ["127.0.0.3"] * (
                        0 if blocked else 1
                    )
                    print(
                        "lab",
                        action,
                        (
                            "blocked"
                            if blocked
                            else "peer TUN IPv4+IPv6 HTTP and TCP+UDP DNS verified"
                            if peer else "TUN v4+v6 payload and SOCKS UDP DNS verified"
                        ),
                        "elapsed_ms",
                        round((time.monotonic() - start) * 1000),
                        flush=True,
                    )

                status("ready")
                for direction, vision in ((1, False), (2, True), (3, True)):
                    nodes, servers = lab.topology(http, resolver, decoy, vision)
                    a, b, c, d = nodes
                    first, last, backup_entry, backup_exit = servers
                    # Both reserved addresses terminate on the host-only test sink.
                    for exit_cfg in (last, backup_exit):
                        if peer:
                            peer.configure(exit_cfg)
                        exit_cfg["outbounds"][0]["settings"][
                            "redirect"
                        ] = f"{lab.LO}:{http.server_port}"
                    print("fixture_direction", direction, "vision", vision, flush=True)
                    with lab.core(first, a["port"]) as entry, lab.core(
                        last, b["port"]
                    ) as exit_proc, mapped(a["port"]):
                        verify(
                            "start",
                            direction=direction,
                            nodes=nodes,
                            sink=http.server_port,
                            sha=digest,
                        )
                        lab.terminate(entry)
                        verify("outage")
                        if direction == 3:
                            # A pinned route must be restored with exactly the same endpoints.
                            with lab.core(first, a["port"]):
                                verify("retry")
                                lab.terminate(exit_proc)
                                verify("outage")
                                with lab.core(last, b["port"]):
                                    verify("retry")
                            continue
                        with lab.core(backup_entry, c["port"]), mapped(c["port"]):
                            verify("replace", entry=True)
                            lab.terminate(exit_proc)
                            verify("outage")
                            with lab.core(backup_exit, d["port"]):
                                verify("replace", entry=False)
                verify("stop")
                print("Android isolated cascade checks completed", flush=True)


if __name__ == "__main__":
    if shell("getprop", "ro.kernel.qemu") != "1":
        raise RuntimeError("Disposable emulator required")
    try:
        lab.main(suite)
    finally:
        shell("am", "force-stop", "net.radarvpn.lab")
