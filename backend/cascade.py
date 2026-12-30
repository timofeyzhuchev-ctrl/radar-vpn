"""Public, short-lived sing-box profiles. Never accept server addresses from a request."""

import asyncio
from collections import Counter, OrderedDict
from dataclasses import dataclass
import hashlib
import io
import json
import math
import re
from urllib.parse import quote

import httpx
import qrcode

from tools.catalog_check import classify
from . import probe
from .protocols import outbound

TTL, MIN_VALID, MAX_SKEW = 180, 25, 180
MAX_LINKS, MAX_ATTEMPTS = 128, 2
PRIVATE = {
    "trial",
    "individual",
    "lease",
    "private",
    "localPending",
    "manualUri",
    "directFeed",
}
FIELDS = {
    "proto",
    "host",
    "port",
    "network",
    "security",
    "sni",
    "auth",
    "flow",
    "pbk",
    "sid",
}


def eligible(row, now):
    try:
        n = row["node"]
        return (
            not PRIVATE.intersection(row)
            and set(n) <= FIELDS
            and type(n["port"]) is int
            and type(row["checked"]) is int
            and row["checked"] <= now
            and (row.get("remaining") is None or row["remaining"] > 0)
            and isinstance(n.get("flow", ""), str)
            and type(row.get("expires", 0)) is int
            and row["youtube"] is True
            and 0 <= row["dnsLoss"] < 1
            and math.isfinite(row["mbps"])
            and math.isfinite(row["latency"])
            and row["latency"] >= 0
            and 0 <= row["stability"] <= 1
            and classify(row, now) in ("ru", "foreign")
        )
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def stamp(row):
    # Bind an in-memory proof to both exact measurements and credentials.
    return hashlib.sha256(
        json.dumps(
            [
                row["id"],
                row["country"],
                row["checked"],
                row.get("expires"),
                row["node"],
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).digest()


def expiry(row, age):
    deadline = row["checked"] + min(age, 360)
    return min(deadline, row.get("expires") or deadline)


def selection(body):
    if not isinstance(body, dict) or set(body) - {"direction", "entry", "exit"}:
        raise ValueError()
    mode = body.get("direction", "from_ru")
    a, b = body.get("entry", ""), body.get("exit", "")
    if not all(
        isinstance(s, str) and re.fullmatch(r"(?:[A-Z]{2})?", s) for s in (a, b)
    ):
        raise ValueError()
    if mode == "from_ru" and a in ("", "RU") and b != "RU":
        return "RU", b, True
    if mode == "to_ru" and b in ("", "RU") and a != "RU":
        return a, "RU", True
    if mode == "manual" and a and b:
        return a, b, False
    raise ValueError()


def pairs(rows, filters):
    a, b, foreign = filters
    key = lambda x: (-x["mbps"], -x["stability"], x["latency"], x["id"])

    def legs(country):
        return sorted(
            (
                x
                for x in rows
                if (
                    x["country"] == country
                    if country
                    else not foreign or x["country"] != "RU"
                )
            ),
            key=key,
        )[:48]

    entries, exits = legs(a), legs(b)
    candidates = [
        (x, y)
        for x in entries
        for y in exits
        if x["id"] != y["id"]
        and x["node"]["host"] != y["node"]["host"]
        and abs(x["checked"] - y["checked"]) <= MAX_SKEW
    ]
    candidates.sort(
        key=lambda t: (
            -min(x["mbps"] for x in t),
            -min(x["stability"] for x in t),
            sum(x["latency"] for x in t),
        )
    )
    return candidates


def leg(row, tag):
    n = row["node"]
    tls = dict(
        enabled=True,
        server_name=n["sni"],
        utls=dict(enabled=True, fingerprint="chrome"),
    )
    if n["security"] == "reality":
        tls["reality"] = dict(enabled=True, public_key=n["pbk"], short_id=n["sid"])
    return dict(
        type="vless",
        tag=tag,
        server=n["host"],
        server_port=n["port"],
        uuid=n["auth"],
        flow=n.get("flow", ""),
        tls=tls,
        packet_encoding="xudp",
    )


def profile(first, last):
    entry, exit_node = leg(first, "entry"), leg(last, "exit")
    exit_node["detour"] = "entry"
    # Numeric endpoints require no bootstrap resolver. No direct outbound.
    return dict(
        log={"disabled": True},
        inbounds=[
            dict(
                type="tun",
                tag="tun-in",
                address=["172.19.0.1/30", "fdfe:dcba:9876::1/126"],
                auto_route=True,
                mtu=1400,
            )
        ],
        outbounds=[exit_node, entry],
        dns=dict(
            servers=[
                dict(
                    type="https",
                    tag="secure",
                    server="1.1.1.1",
                    detour="exit",
                    tls=dict(enabled=True, server_name="cloudflare-dns.com"),
                )
            ],
            final="secure",
        ),
        route=dict(rules=[dict(port=53, action="hijack-dns")], final="exit"),
    )


def test_route(first, last):
    a, b = (outbound(r["node"], r["node"]["host"]) for r in (first, last))
    a["tag"], b["tag"] = "entry", "exit"
    b["streamSettings"]["sockopt"] = dict(dialerProxy="entry")
    return [b, a]


async def verify(first, last):
    # The existing production Xray core tests the same ordered VLESS endpoints as SFI.
    async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
        direct, _ = await probe.trace(client)
    route = test_route(first, last)
    async with probe.via([route[1]]) as (client, _):
        via_ip, country = await probe.trace(client)
        if (
            not direct.is_global
            or not via_ip.is_global
            or country != first["country"]
            or via_ip == direct
            or via_ip.version != direct.version
        ):
            raise ValueError("entry")
    async with probe.via(route) as (client, port):
        observed = await probe.trace(client)
        if (
            not observed[0].is_global
            or observed[1] != last["country"]
            or observed[0] in (via_ip, direct)
        ):
            raise ValueError("exit")
        result = await probe.verified_transfer(client, port, direct, observed)
        if result["mbps"] <= 0:
            raise ValueError("download")
        return result


@dataclass(frozen=True)
class Proof:
    ids: tuple
    stamps: tuple
    until: int
    speed: float
    latency: int
    checked: int


class Exporter:
    """Single process, bounded proof cache. No copies of keys or private URLs."""

    def __init__(self, inventory, clock, age, origin):
        self.inventory, self.clock, self.age, self.origin = (
            inventory,
            clock,
            age,
            origin,
        )
        self.cache = OrderedDict()
        self.rejected = OrderedDict()
        self.busy = False
        self.next_probe = 0

    def rows(self):
        now = self.clock()
        return {
            x["id"]: x
            for x in self.inventory()
            if eligible(x, now) and expiry(x, self.age()) > now
        }

    def fresh(self):
        now = self.clock()
        return [
            x for x in self.rows().values() if expiry(x, self.age()) >= now + MIN_VALID
        ]

    def countries(self):
        return dict(Counter(r["country"] for r in self.fresh()))

    def resolve(self, slug):
        proof = self.cache.get(slug)
        if not proof:
            return None
        if self.clock() < proof.until:
            rows = self.rows()
            pair = tuple(rows.get(k) for k in proof.ids)
            if all(pair) and tuple(map(stamp, pair)) == proof.stamps:
                return pair
        self.cache.pop(slug, None)
        return None

    def url(self, slug):
        return self.origin + "/v1/cascade/" + slug + ".json"

    def deep(self, slug):
        return (
            "sing-box://import-remote-profile?url="
            + quote(self.url(slug), safe="")
            + "#RADAR"
        )

    def qr(self, slug):
        buf = io.BytesIO()
        qrcode.make(self.deep(slug), box_size=6, border=4).save(buf, format="PNG")
        return buf.getvalue()

    def describe(self, slug, pair):
        p = self.cache[slug]
        return dict(
            status="ready",
            format="sing-box",
            url=self.url(slug),
            importUrl=self.deep(slug),
            qr="/v1/cascade/" + slug + ".png",
            entry=pair[0]["country"],
            exit=pair[1]["country"],
            expires=p.until,
            ttl=max(0, p.until - self.clock()),
            checked=p.checked,
            mbps=p.speed,
            latency=p.latency,
        )

    async def issue(self, filters):
        now = self.clock()
        fresh = self.fresh()
        candidates = pairs(fresh, filters)
        if not candidates:
            return 503, dict(status="no_pair")
        ready = {
            p.stamps: slug
            for slug, p in self.cache.items()
            if p.until >= now + MIN_VALID
        }
        versions = {r["id"]: stamp(r) for r in fresh}
        todo = []
        for pair in candidates:
            stamps = tuple(versions[x["id"]] for x in pair)
            if stamps in ready:
                return 200, self.describe(ready[stamps], pair)
            if len(todo) < MAX_ATTEMPTS and self.rejected.get(stamps, 0) <= now:
                todo.append((pair, stamps))
        if not todo:
            return 503, dict(status="verification_failed")
        if self.busy or now < self.next_probe:
            return 429, dict(status="busy")
        self.busy = True
        self.next_probe = now + 5
        try:
            for pair, stamps in todo[:MAX_ATTEMPTS]:
                try:
                    result = await asyncio.wait_for(verify(*pair), timeout=11)
                except Exception:
                    self.rejected[stamps] = self.clock() + 45
                    if len(self.rejected) > MAX_LINKS:
                        self.rejected.popitem(last=False)
                    continue
                now = self.clock()
                rows = self.rows()
                ids = tuple(x["id"] for x in pair)
                if any(
                    k not in rows or stamp(rows[k]) != s for k, s in zip(ids, stamps)
                ):
                    return 409, dict(status="changed")
                until = min(now + TTL, *(expiry(x, self.age()) for x in pair))
                if until < now + MIN_VALID:
                    return 409, dict(status="changed")
                # Public cache locator, no embedded credentials or personal tokens.
                slug = hashlib.sha256(
                    b"".join(stamps) + f"/{now}/{until}".encode()
                ).hexdigest()[:32]
                self.cache[slug] = Proof(
                    ids, stamps, until, result["mbps"], result["latency"], now
                )
                if len(self.cache) > MAX_LINKS:
                    self.cache.popitem(last=False)
                return 200, self.describe(slug, pair)
            return 503, dict(status="verification_failed")
        finally:
            self.busy = False
