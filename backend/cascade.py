"""Public, short-lived sing-box profiles. Never accept server addresses from a request."""

import asyncio
from collections import Counter, OrderedDict
from dataclasses import dataclass
import hashlib
import io
import json
import math
import re
import secrets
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
    if mode == "auto" and not a and not b:
        return "", "", False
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

    def shortlist(ranked):
        # Keep the fastest credential per address ahead of aliases. Retain
        # aliases when there is room, since their access can differ.
        seen, distinct, extra = set(), [], []
        for row in ranked:
            host = row["node"]["host"]
            if host in seen:
                extra.append(row)
            else:
                seen.add(host)
                distinct.append(row)
            if len(distinct) == 48:
                break
        return (distinct + extra)[:48]

    def legs(country):
        return shortlist(sorted(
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
        ))

    automatic = not a and not b
    if automatic:
        # Keep one candidate per country before filling the bounded shortlist.
        ranked = sorted(rows, key=key)
        best = {}
        for row in ranked:
            best.setdefault(row["country"], row)
        entries = exits = (
            list(best.values()) + shortlist(
                x for x in ranked if best[x["country"]] is not x
            )
        )[:48]
    else:
        entries, exits = legs(a), legs(b)
    candidates = [
        (x, y)
        for x in entries
        for y in exits
        if (not automatic or x["country"] != y["country"])
        and x["id"] != y["id"]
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
    return sing_box([exit_node, entry])


def sing_box(outbounds):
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
        outbounds=outbounds,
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


# Public diagnostics are fixed codes only. Never copy an exception, a node
# identifier or a request URL into a response.
STAGES = frozenset({
    "baseline", "configuration", "entry_route", "entry_ip", "entry_country",
    "exit_route", "exit_ip", "exit_country", "dns", "youtube", "download", "udp_dns",
})
PAIR_TIMEOUT = 11
ENTRY_TIMEOUT = 6
REASONS = frozenset({
    "not_public", "same_as_direct", "same_as_entry", "address_family",
    "pair_deadline", "entry_deadline", "operation_timeout",
})


def address_problem(address, direct, entry=None):
    if not address.is_global or address.is_multicast:
        return "not_public"
    if address == direct:
        return "same_as_direct"
    if address == entry:
        return "same_as_entry"
    if address.version != direct.version:
        return "address_family"
    return None


class CheckFailure(ValueError):
    def __init__(self, stage, timed_out=False, *, reason=None):
        self.stage = stage if stage in STAGES else "unknown"
        self.timed_out = bool(timed_out)
        self.reason = reason if reason in REASONS else None
        self.timings = {}
        super().__init__(self.stage)

    def summary(self):
        data = dict(stage=self.stage, timeout=self.timed_out)
        if self.reason:
            data["reason"] = self.reason
        return data


class EntryFailure(CheckFailure):
    """No verified entry IP. Exclude the leg for a short cooldown."""

    def __init__(self, stage="entry_route", timed_out=False, *, reason=None):
        super().__init__(stage, timed_out, reason=reason)


async def verify(first, last):
    # Track the last operation within this request, including a deadline expiring
    # during transfer. Caller cancellation must still propagate to the Xray cleanup.
    clock = asyncio.get_running_loop().time
    stage, started = "baseline", clock()
    timings = {}
    budget = asyncio.timeout(PAIR_TIMEOUT)
    entry_budget = None

    def mark(name):
        nonlocal stage, started
        now = clock()
        timings[stage] = round((now - started) * 1000)
        stage, started = name, now

    try:
        async with budget:
            async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
                direct, _ = await probe.trace(client)
                if not direct.is_global or direct.is_multicast:
                    raise ValueError()
            mark("configuration")
            route = test_route(first, last)
            mark("entry_route")
            entry_budget = asyncio.timeout(ENTRY_TIMEOUT)
            async with entry_budget:
                async with probe.via([route[1]]) as (client, _):
                    via_ip, country = await probe.trace(client)
                    problem = address_problem(via_ip, direct)
                    if problem:
                        raise EntryFailure("entry_ip", reason=problem)
                    if country != first["country"]:
                        raise EntryFailure("entry_country")
            mark("exit_route")
            async with probe.via(route) as (client, port):
                observed = await probe.trace(client)
                address, country = observed
                problem = address_problem(address, direct, via_ip)
                if problem:
                    raise CheckFailure("exit_ip", reason=problem)
                if country != last["country"]:
                    raise CheckFailure("exit_country")
                result = await probe.verified_transfer(client, port, direct, observed, mark=mark)
                if result["mbps"] <= 0:
                    raise CheckFailure("download")
                mark("done")
                return dict(result, timings=timings)
    except CheckFailure as exc:
        mark("done")
        exc.timings = timings
        raise
    except Exception as exc:
        timed_out = isinstance(exc, (TimeoutError, httpx.TimeoutException)) or isinstance(
            exc.__cause__, TimeoutError
        )
        reason = None
        if budget.expired():
            reason = "pair_deadline"
        elif entry_budget is not None and entry_budget.expired():
            reason = "entry_deadline"
        elif timed_out:
            reason = "operation_timeout"
        # A slow baseline may leave too little time for a healthy entry.
        # Only its own failure should quarantine it across unrelated pairs.
        failure = EntryFailure if stage == "entry_route" and not budget.expired() else CheckFailure
        error = failure(stage, timed_out or reason is not None, reason=reason)
        mark("done")
        error.timings = timings
        raise error from None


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
            if eligible(x, now)
            and expiry(x, self.age()) > now
            and self.rejected.get((stamp(x),), 0) <= now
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
        if proof.checked <= self.clock() < proof.until:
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

    def reject(self, stamps, entry_failed):
        # A failed entry is unusable with any exit. A failure after that point
        # only proves this particular ordered route failed.
        key = stamps[:1] if entry_failed else stamps
        self.rejected[key] = self.clock() + 45
        self.rejected.move_to_end(key)
        if len(self.rejected) > MAX_LINKS:
            self.rejected.popitem(last=False)
        for slug, proof in list(self.cache.items()):
            if proof.stamps == key or (entry_failed and stamps[0] in proof.stamps):
                del self.cache[slug]

    def standby(self, filters, previous, *, entry_failed):
        """Use the current catalogue, including replacements that just passed a probe."""
        fresh = self.fresh()
        versions = {row["id"]: stamp(row) for row in fresh}
        failed = {x["node"]["host"] for x in previous}
        prior_ids = tuple(x["id"] for x in previous)
        now = self.clock()
        best, shared = None, 3
        for pair in pairs(fresh, filters):
            ids = tuple(x["id"] for x in pair)
            # A renewed check timestamp does not turn the same route into a spare.
            if ids == prior_ids or (entry_failed and ids[0] == prior_ids[0]):
                continue
            stamps = tuple(versions[k] for k in ids)
            if self.rejected.get(stamps, 0) > now:
                continue
            overlap = sum(x["node"]["host"] in failed for x in pair)
            if overlap < shared:
                best, shared = (pair, stamps), overlap
                if not shared:
                    break
        return best

    async def issue(self, filters):
        now = self.clock()
        fresh = self.fresh()
        choices = pairs(fresh, filters)
        if not choices:
            return 503, dict(status="no_pair")
        ready = {
            p.stamps: slug
            for slug, p in self.cache.items()
            if p.checked <= now and p.until >= now + MIN_VALID
        }
        versions = {r["id"]: stamp(r) for r in fresh}
        todo = []
        for pair in choices:
            stamps = tuple(versions[x["id"]] for x in pair)
            if self.rejected.get(stamps, 0) > now:
                continue
            if stamps in ready:
                return 200, self.describe(ready[stamps], pair)
            todo.append((pair, stamps))
        if not todo:
            return 503, dict(status="verification_failed")
        if self.busy or now < self.next_probe:
            return 429, dict(status="busy")
        self.busy = True
        self.next_probe = now + 5
        try:
            checks = []
            pair, stamps = todo.pop(0)
            for attempt in range(MAX_ATTEMPTS):
                try:
                    result = await verify(*pair)
                except Exception as exc:
                    error = exc if isinstance(exc, CheckFailure) else CheckFailure(
                        "unknown", isinstance(exc, TimeoutError)
                    )
                    checks.append(error.summary())
                    # No node was contacted if the direct reference IP failed.
                    # Changing the pair cannot repair the verifier's connectivity.
                    if error.stage == "baseline":
                        break
                    entry_failed = isinstance(exc, EntryFailure)
                    self.reject(stamps, entry_failed)
                    if attempt + 1 == MAX_ATTEMPTS:
                        break
                    backup = self.standby(filters, pair, entry_failed=entry_failed)
                    if not backup:
                        if entry_failed or not todo:
                            break
                        return 409, dict(status="changed")
                    pair, stamps = backup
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
                # Never derive a link from public catalogue fields or resurrect
                # a previously invalidated URL on same-second reissue.
                slug = secrets.token_hex(16)
                self.cache[slug] = Proof(
                    ids, stamps, until, result["mbps"], result["latency"], now
                )
                if len(self.cache) > MAX_LINKS:
                    self.cache.popitem(last=False)
                return 200, self.describe(slug, pair)
            return 503, dict(status="verification_failed", checks=checks)
        finally:
            self.busy = False
