"""Provision device-specific WireGuard peers. Never send a private key to a subscriber."""

import os, base64, json, ipaddress, ssl, re, asyncio, time
import httpx
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from .protocols import identity, goodip

providers = {}
issued = {}
lock = asyncio.Lock()


def public_key(k):
    if len(base64.b64decode(k, validate=True)) != 32:
        raise ValueError("public_key")
    return k


def nodes():
    result = {}
    for spec in json.loads(os.getenv("WG_BROKERS", "[]")):
        if spec.get("free_public") is not True or not re.fullmatch(
            r"https://[a-zA-Z0-9.-]+/[a-zA-Z0-9_/-]+", spec["url"]
        ):
            continue
        n = dict(
            proto="wireguard",
            host=goodip(spec["host"]),
            port=int(spec["port"]),
            publicKey=public_key(spec["publicKey"]),
        )
        if not 1 <= n["port"] <= 65535:
            continue
        key = identity(n)
        providers[key] = spec
        result[key] = (n, 0)
    return result


async def issue(key, public):
    spec = providers[key]
    public_key(public)
    async with lock:
        now = time.time()
        for item in list(issued):
            if issued[item]["expires"] <= now + 15:
                issued.pop(item, None)
        if (key, public) in issued:
            return issued[key, public]
        if len(issued) >= 250:
            raise ValueError("capacity")
        async with httpx.AsyncClient(
            timeout=8, verify=ssl.create_default_context()
        ) as c:
            r = await c.post(
                spec["url"],
                json={"publicKey": public},
                headers={"Authorization": "Bearer " + spec["token"]},
            )
            r.raise_for_status()
            doc = r.json()
        address = ipaddress.IPv4Interface(doc["address"])
        expires = int(doc["expires"])
        if (
            address.ip.is_multicast
            or address.ip.is_loopback
            or expires <= time.time() + 30
        ):
            raise ValueError("lease")
        issued[key, public] = {"address": str(address), "expires": expires}
        return issued[key, public]


keys = {}


async def outbound(n, ip):
    key = identity(n)
    if key not in keys:
        keys[key] = X25519PrivateKey.generate()
    priv = keys[key]
    public = base64.b64encode(priv.public_key().public_bytes_raw()).decode()
    lease = await issue(key, public)
    return {
        "protocol": "wireguard",
        "settings": {
            "secretKey": base64.b64encode(priv.private_bytes_raw()).decode(),
            "address": [lease["address"]],
            "peers": [
                {
                    "publicKey": n["publicKey"],
                    "endpoint": f"{goodip(ip)}:{n['port']}",
                    "allowedIPs": ["0.0.0.0/0"],
                }
            ],
            "mtu": 1280,
            "noKernelTun": True,
        },
    }
