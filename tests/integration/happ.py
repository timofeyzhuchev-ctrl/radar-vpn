"""Local Xray validation of the test export. Does not run Happ or contact a provider."""
import time
import loopback as lab
from tools.happ_profile import profile


def fixture(meta, num, now):
    return dict(
        id=f"test{num}", country="DE" if num == 1 else "FR", checked=now,
        youtube=True, dnsLoss=0, mbps=12, stability=1, latency=10,
        node=dict(**meta, proto="vless", network="tcp", host=f"11.0.0.{num}",
                  security="reality", sni="radar.test", sid="aba1"),
    )


def suite(http, resolver, decoy):
    for vision in (False, True):
        nodes, servers = lab.topology(http, resolver, decoy, vision)
        a, b = nodes[:2]
        first, last = servers[:2]
        now = int(time.time())
        entry, exit_row = fixture(a, 1, now), fixture(b, 2, now)
        for invalid in (entry, dict(exit_row, checked=now-370), dict(exit_row, trial=True),
                        dict(exit_row, individual=True), dict(exit_row, private=True)):
            try:
                profile(entry, invalid, now)
            except ValueError:
                continue
            raise AssertionError("unsafe route accepted")
        cfg = profile(entry, exit_row, now)
        assert [x["tag"] for x in cfg["outbounds"]] == ["exit", "entry"]
        assert cfg["outbounds"][0]["streamSettings"]["sockopt"]["dialerProxy"] == "entry"
        # Only replace the fixture addresses and supply the app-owned SOCKS listener.
        for out in cfg["outbounds"]:
            out["settings"]["address"] = lab.LO
        port = lab.port()
        cfg["inbounds"] = lab.client([a, b], port, lab.XR)["inbounds"]
        with lab.core(first, a["port"]) as left, lab.core(last, b["port"]) as right:
            with lab.core(cfg, port):
                lab.probe(http, port, lab.XR)
                lab.dns_probe(resolver, port)
                lab.terminate(left)
                lab.probe(http, port, lab.XR, False)
            with lab.core(first, a["port"]), lab.core(cfg, port):
                lab.probe(http, port, lab.XR)
                lab.terminate(right)
                lab.probe(http, port, lab.XR, False)
        print("Happ test JSON on Xray: HTTP, UDP DNS, both outages passed. Vision", vision)


if __name__ == "__main__":
    lab.main(suite)
