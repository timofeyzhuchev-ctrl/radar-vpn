"""OpenVPN profiles are confidential and only flow through the paired-device API."""

import asyncio, json, os, re, secrets, httpx
from .protocols import identity

CORE = os.getenv("RADAR_OPENVPN", "./radar-openvpn")


def profiles(doc):
    if len(doc) > 98304 or not re.search(r"(?m)^client\s*$", doc):
        return {}
    # Ignore message captions before the first directive but never accept scripts,
    # external key paths, routes or a second remote. The native parser rechecks every field.
    start = re.search(r"(?m)^(?:client|dev tun|proto (?:tcp|udp)|remote |<ca>)", doc)
    if not start:
        return {}
    body = doc[start.start() :].strip().replace("\r", "")
    if any("<" + tag + ">" not in body for tag in ("ca", "key", "cert")):
        return {}
    if not any(
        "<" + tag + ">" in body for tag in ("tls-crypt", "tls-crypt-v2", "tls-auth")
    ):
        return {}
    options = re.sub(
        r"(?ms)^<(ca|cert|key|tls-crypt|tls-crypt-v2|tls-auth)>[ \t]*\n.*?^</\1>[ \t]*$",
        "",
        body,
    )
    remote = None
    for line in options.splitlines():
        row = line.strip()
        if not row or row[0] in "#;":
            continue
        directive = row.split()[0]
        if directive not in {
            "client",
            "tls-client",
            "dev",
            "proto",
            "remote",
            "nobind",
            "persist-key",
            "persist-tun",
            "remote-cert-tls",
            "verify-x509-name",
            "cipher",
            "auth",
            "data-ciphers",
            "key-direction",
            "tls-version-min",
            "verb",
            "auth-nocache",
            "pull",
            "reneg-sec",
        }:
            return {}
        if directive == "remote":
            if remote is not None:
                return {}
            remote = re.fullmatch(
                r"remote\s+([a-zA-Z0-9.-]{1,253})\s+([0-9]{1,5})(?:\s+(?:udp4?|tcp4?(?:-client)?))?",
                row,
            )
            if not remote or not 1 <= int(remote[2]) <= 65535:
                return {}
    if not remote or not re.search(r"(?m)^remote-cert-tls[ \t]+server[ \t]*$", options):
        return {}
    n = dict(proto="openvpn", host=remote[1], port=int(remote[2]), profile=body)
    return {identity(n): n}


async def probe(n, ip, direct):
    from .probe import measure
    from .loss import dns_loss

    password = secrets.token_hex(24)
    proc = await asyncio.create_subprocess_exec(
        CORE,
        stdin=-1,
        stdout=-1,
        stderr=-3,
        env={"PATH": os.defpath, "GOMAXPROCS": "1"},
    )
    try:
        proc.stdin.write(
            (
                json.dumps(dict(profile=n["profile"], address=ip, password=password))
                + "\n"
            ).encode()
        )
        await proc.stdin.drain()
        line = await asyncio.wait_for(proc.stdout.readline(), 18)
        if not line.strip().isdigit() or not 1024 <= int(line) <= 65535:
            raise ValueError("openvpn_handshake")
        port = int(line)
        async with httpx.AsyncClient(
            proxy=f"socks5://radar:{password}@127.0.0.1:{port}",
            trust_env=False,
            timeout=7,
        ) as c:
            report = await measure(c, direct)
            loss = await asyncio.wait_for(dns_loss(port, password), 4)
            if loss is None or loss >= 1:
                raise ValueError("udp_dns")
            return dict(report, node=dict(n, host=ip), dnsLoss=loss)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
