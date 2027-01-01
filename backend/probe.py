import os, asyncio, json, socket, time, statistics, ipaddress, ssl, httpx
from contextlib import asynccontextmanager
from .loss import dns_loss
from .protocols import resolve, outbound, goodip

XR = os.getenv("XRAY", "./xray")
IP = "https://www.cloudflare.com/cdn-cgi/trace"
YT = "https://www.youtube.com/generate_204"
SPEED = "https://speed.cloudflare.com/__down?bytes=524288"
DNS = "https://dns.google/resolve?name=www.youtube.com&type=A"


async def trace(c):
    r = await c.get(IP)
    r.raise_for_status()
    d = dict(s.split("=", 1) for s in r.text.splitlines() if "=" in s)
    return ipaddress.ip_address(d["ip"]), d["loc"]


def _ignore_stage(_stage):
    pass


async def measure(c, direct, observed=None, *, mark=_ignore_stage):
    exitip, cc = observed or await trace(c)
    if exitip.version != direct.version or exitip == direct:
        raise ValueError("ip")
    mark("dns")
    dns = (await c.get(DNS)).json()
    if dns.get("Status") != 0 or not any(
        a.get("type") == 1 for a in dns.get("Answer", [])
    ):
        raise ValueError("dns")
    mark("youtube")
    times = []
    for sample in range(3):
        if sample:
            await asyncio.sleep(0.25)
        t = time.monotonic()
        if (await c.get(YT)).status_code != 204:
            raise ValueError("youtube")
        times.append((time.monotonic() - t) * 1000)
    mark("download")
    t = time.monotonic()
    r = await c.get(SPEED)
    r.raise_for_status()
    elapsed = time.monotonic() - t
    if len(r.content) != 524288:
        raise ValueError("download")
    mbps = len(r.content) * 8 / elapsed / 1e6
    return dict(
        country=cc,
        latency=round(statistics.median(times)),
        mbps=round(mbps, 2),
        stability=round(min(times) / max(times), 3),
        youtube=True,
        checked=int(time.time()),
    )


async def probe(n, direct):
    ip = await resolve(n["host"])
    if n["proto"] == "openvpn":
        from .openvpn import probe as ovpn_probe

        return await ovpn_probe(n, ip, direct)
    if n["proto"] == "wireguard":
        from .wireguard import outbound as wg

        ob = await wg(n, ip)
    else:
        ob = outbound(n, ip)
    async with via([ob]) as (c, port):
        result = await verified_transfer(c, port, direct)
        return dict(result, node=dict(n, host=ip))


async def _verified_dns(port):
    try:
        loss = await asyncio.wait_for(dns_loss(port), 3)
    except TimeoutError as exc:
        raise ValueError("udp_dns") from exc
    except (OSError, asyncio.IncompleteReadError):
        loss = None
    if loss is None or loss >= 1:
        raise ValueError("udp_dns")
    return loss


async def verified_transfer(c, port, direct, observed=None, *, mark=_ignore_stage):
    if observed is None:
        # Single-hop probes still establish their exit before any UDP traffic.
        result = await measure(c, direct, mark=mark)
        mark("udp_dns")
        return dict(result, dnsLoss=await _verified_dns(port))

    # Cascade callers have already verified the exit IP. Run the independent
    # UDP check on that same proxy while measuring HTTPS, within the same budget.
    udp = asyncio.create_task(_verified_dns(port))
    try:
        result = await measure(c, direct, observed, mark=mark)
        mark("udp_dns")
        return dict(result, dnsLoss=await udp)
    finally:
        # Join even after cancellation or an earlier HTTPS failure, before the
        # caller tears down Xray. Never let a second error hide the first one.
        if not udp.done():
            udp.cancel()
        await asyncio.gather(udp, return_exceptions=True)


@asynccontextmanager
async def via(outbounds):
    """Temporary local test proxy. Secrets are passed on stdin only."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = dict(
        log=dict(loglevel="none"),
        inbounds=[
            dict(
                listen="127.0.0.1",
                port=port,
                protocol="socks",
                settings=dict(auth="noauth", udp=True, ip="127.0.0.1"),
            )
        ],
        outbounds=outbounds,
    )
    p = await asyncio.create_subprocess_exec(
        XR,
        "run",
        "-c",
        "stdin:",
        stdin=-1,
        stdout=-3,
        stderr=-3,
        env={"PATH": os.defpath, "GOMAXPROCS": "1"},
    )
    try:
        p.stdin.write(json.dumps(cfg).encode())
        await p.stdin.drain()
        p.stdin.close()
        for _ in range(40):
            if p.returncode is not None:
                raise ValueError("core")
            try:
                _, w = await asyncio.open_connection("127.0.0.1", port)
                w.close()
                await w.wait_closed()
                break
            except OSError:
                await asyncio.sleep(0.05)
        else:
            raise ValueError("startup")
        async with httpx.AsyncClient(
            proxy=f"socks5://127.0.0.1:{port}", trust_env=False, timeout=6
        ) as c:
            yield c, port
    finally:
        if p.returncode is None:
            try:
                p.kill()
            except ProcessLookupError:
                pass
        await p.wait()
