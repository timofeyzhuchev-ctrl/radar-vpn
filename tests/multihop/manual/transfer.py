"""Control two local REALITY processes using Android's manual route. No provider traffic."""
import json
import os
import subprocess
import loopback as lab


def exercise(http, resolver, cover):
    for vision in (False, True):
        nodes, servers = lab.topology(http, resolver, cover, vision)
        a, b = nodes[:2]
        port = lab.port()
        raw = subprocess.check_output(
            ["java", "-cp", os.environ["RADAR_CP"], "net.radarvpn.tv.ManualChain"],
            input=json.dumps([a, b]), text=True, timeout=10,
        )
        cfg = dict(log=dict(loglevel="none"), inbounds=[dict(
            protocol="socks", listen=lab.LO, port=port,
            settings=dict(auth="password", accounts=[{"user": "radar", "pass": lab.AUTH}],
                          ip=lab.LO, udp=True))], outbounds=json.loads(raw))
        with lab.core(servers[1], b["port"]) as exit_node, lab.core(cfg, port):
            with lab.core(servers[0], a["port"]):
                lab.probe(http, port, lab.XR)
                lab.dns_probe(resolver, port)
            lab.probe(http, port, lab.XR, False)
            with lab.core(servers[0], a["port"]):
                lab.probe(http, port, lab.XR)
                lab.terminate(exit_node)
                lab.probe(http, port, lab.XR, False)
                with lab.core(servers[1], b["port"]):
                    lab.probe(http, port, lab.XR)
        print("manual URI", "Vision" if vision else "VLESS", "REALITY",
              "3 x 524288 bytes, UDP DNS and both outages verified")


if __name__ == "__main__":
    lab.main(exercise)
