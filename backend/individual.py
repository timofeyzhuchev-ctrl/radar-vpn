"""Per-installation delivery. Never export a shared trial or publish individual nodes."""

import asyncio
from datetime import datetime
import hashlib
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from . import secure, adapters, subscription, bot_partner, owner_trial, tg_metrics
from .probe import trace, probe
from .protocols import identity

PREFIX = "radar:personal:v1:"
HEX = "https://api.relayhub.surf"
gate = asyncio.Semaphore(2)
CONFIG = os.environ.pop("RADAR_FREE_PARTNERS", "[]")
pending = set()
WAIT = {"claim": 9, "status": 3, "telegram_search": 18, "telegram_claim": 9, "telegram_replace": 9}


def now():
    return int(time.time())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def endpoint(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.port not in (443, None)
        or parsed.query
        or parsed.fragment
        or not re.fullmatch("[a-zA-Z0-9.-]+", parsed.hostname)
        or not re.fullmatch("/[a-zA-Z0-9_/-]*", parsed.path)
    ):
        raise ValueError("provider")
    return value


def providers():
    # Only the operator can configure a vetted free-only integration. No URLs from clients.
    try:
        data = json.loads(os.getenv("RADAR_FREE_PARTNERS", CONFIG))
        if not isinstance(data, list) or len(data) > 8:
            return []
        permitted = {}
        for p in data:
            if not isinstance(p, dict) or not all(
                p.get(k) is True
                for k in (
                    "free_only",
                    "automation_allowed",
                    "individual_delivery",
                    "enforces_limits",
                )
            ):
                continue
            if not re.fullmatch("[a-z0-9_-]{2,32}", p["name"]) or not re.fullmatch(
                r"[!-~]{16,512}", p["token"]
            ):
                continue
            countries = p.get("countries", [])
            if not isinstance(countries, list) or any(
                not isinstance(code, str) or not re.fullmatch("[A-Z]{2}", code)
                for code in countries
            ):
                continue
            if re.fullmatch("tg_[0-9]+", p["name"]):
                continue
            if p["kind"] == "device" and p.get("per_installation") is True:
                endpoint(p["claim"])
                endpoint(p["status"])
            elif p["kind"] == "hex":
                # This API requires a stable person ID assigned by an eligible identity authority.
                endpoint(p["eligibility"])
                if not re.fullmatch(r"[!-~]{16,512}", p["eligibility_token"]):
                    continue
            else:
                continue
            permitted.setdefault(p["name"], p)
        return list(permitted.values())
    except Exception:
        return []


async def request(url, token=None, body=None, feed=False):
    headers = {"Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = "Bearer " + token
    async with httpx.AsyncClient(
        follow_redirects=False, trust_env=False, timeout=7
    ) as client:
        async with client.stream(
            "GET" if feed else "POST", url, headers=headers, json=body
        ) as response:
            if response.status_code != 200:
                raise ValueError("partner_response")
            data = bytearray()
            async for block in response.aiter_bytes(32768):
                if len(data) + len(block) > 1000000:
                    raise ValueError("size")
                data.extend(block)
            if feed:
                return data.decode("utf-8-sig"), subscription.quota(
                    response.headers.get("subscription-userinfo", "")
                )
            return json.loads(data)


async def subject_for(p, owner):
    installation = digest(p["name"] + ":" + owner)
    if p["kind"] in ("device", "telegram", "owner"):
        return installation
    result = await request(
        p["eligibility"], p["eligibility_token"], {"installation": installation}
    )
    if result.get("eligible") is not True or result.get("verified_person") is not True:
        return None
    subject = result.get("external_user_id")
    if isinstance(subject, str) and re.fullmatch("[A-Za-z0-9_-]{1,64}", subject):
        return subject


def hex_receipt(raw, subject, operation):
    sub = raw["subscription"]
    if (
        raw.get("success") is not True
        or raw.get("custom_id") != operation
        or sub.get("external_user_id") != subject
        or sub.get("is_trial") is not True
        or sub.get("status") != "active"
        or sub.get("auto_renew") is not False
        or type(sub.get("price_minor")) is not int
        or sub.get("price_minor") != 0
        or type(raw.get("charged_minor")) is not int
        or raw.get("charged_minor") != 0
        or sub.get("access_ready") is not True
        or sub.get("device_enrollment") == "required"
    ):
        raise ValueError("ineligible")
    url = sub["subscription_url"]
    if not re.fullmatch(re.escape(HEX) + r"/sub/[a-zA-Z0-9_-]{8,180}", url):
        raise ValueError("origin")
    end = datetime.fromisoformat(sub["end_date"].replace("Z", "+00:00"))
    if end.tzinfo is None:
        raise ValueError("date")
    return {"url": url, "expires": int(end.timestamp()), "remaining": -1}


async def fetch(p, record, first, save=None):
    subject, operation = record["subject"], record["operation"]
    if p["kind"] == "telegram" and p.get("single"):
        expiry, left, doc = await bot_partner.exchange(
            p, None, first, record=record, save=save
        )
        if isinstance(doc, bot_partner.SubscriptionLink):
            # No Telegram lock during DNS, HTTPS or parsing. The original URL stays in the sealed row.
            records, until, remaining = await subscription.download(
                doc.url, private=True
            )
            if not until or until > now() + 366 * 86400 or not records:
                raise ValueError("feed")
            expiry = min(expiry or until, until)
            quotas = [x for x in (left, remaining) if x >= 0]
            return expiry, min(quotas, default=-1), list(records.values())
    elif p["kind"] == "hex":
        if first:
            receipt = hex_receipt(
                await request(
                    HEX + "/api/v1/vpn/subscriptions/trial",
                    p["token"],
                    {"external_user_id": subject, "custom_id": operation},
                ),
                subject,
                operation,
            )
            record.update(receipt)
        doc, (expiry, left) = await request(record["url"], feed=True)
        expiry = min(expiry or record["expires"], record["expires"])
    else:
        body = dict(
            subject=subject, operation=operation, free_only=True, auto_renew=False
        )
        if p["kind"] == "telegram":
            raw = await bot_partner.exchange(p, body, first)
        else:
            raw = await request(p["claim" if first else "status"], p["token"], body)
        if (
            raw.get("subject") != subject
            or raw.get("operation") != operation
            or raw.get("free_trial") is not True
            or raw.get("auto_renew") is not False
            or type(raw.get("charged_minor")) is not int
            or raw.get("charged_minor") != 0
        ):
            raise ValueError("agreement")
        if raw.get("status") in ("expired", "revoked", "exhausted"):
            return now(), 0, []
        if raw.get("status") != "active":
            raise ValueError("inactive")
        expiry, left, doc = (
            raw["expires"],
            raw.get("remaining", -1),
            raw["subscription"],
        )
    if (
        type(expiry) != int
        or type(left) != int
        or left < -1
        or not isinstance(doc, str)
    ):
        raise ValueError("shape")
    if expiry <= now() or left == 0:
        return expiry, 0, []
    if expiry > now() + 366 * 86400:
        raise ValueError("expiry")
    nodes = await asyncio.to_thread(adapters.records, doc, 64)
    return expiry, left, list(nodes.values())


async def verify(nodes):
    if not nodes:
        return []
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        direct, _ = await trace(client)

    async def check(node):
        try:
            async with gate:
                async with asyncio.timeout(14):
                    result = await probe(node, direct)
            if (
                result.get("youtube") is True
                and result.get("mbps", 0) > 0
                and 0 <= result.get("dnsLoss", 1) < 1
            ):
                return dict(result, id=identity(node), individual=True)
        except Exception:
            pass

    tasks = [asyncio.create_task(check(x)) for x in nodes]
    try:
        done, _ = await asyncio.wait(tasks, timeout=12)
        return [t.result() for t in done if t.result()]
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def view(row):
    if not row:
        return {"phase": "none", "servers": []}
    if row.get("expires", now() + 1) <= now() or row.get("remaining") == 0:
        return {"phase": "expired", "servers": []}
    reports = [x for x in row.get("reports", []) if 0 <= now() - x["checked"] < 360]
    if not reports:
        return {"phase": "unavailable", "servers": []}
    return {
        "phase": "active",
        "expires": row["expires"],
        "remaining": row["remaining"],
        "servers": reports,
    }


async def access(auth, body):
    if not re.fullmatch(r"Bearer [a-f0-9-]{72}", auth):
        raise HTTPException(401)
    action = body.get("action")
    country = body.get("country", "")
    if (
        not isinstance(action, str) or action not in WAIT
        or not isinstance(country, str)
        or not re.fullmatch("[A-Z]{2}|", country)
        or (action in ("claim", "telegram_claim", "telegram_replace") and body.get("confirm") is not True)
    ):
        raise HTTPException(400)
    telegram = action.startswith("telegram_")
    if telegram and not bot_partner.enabled():
        return {"phase": "telegram_offline", "servers": []}
    partners = providers() + bot_partner.providers()
    if not partners and not bot_partner.enabled():
        return view(None)
    db = secure.remote
    if db is None or not secure.shared:
        raise HTTPException(503)
    owner = digest(auth[7:])
    key = PREFIX + owner
    slot = body.get("slot", 1)
    if type(slot) is not int or slot not in (1, 2):
        raise HTTPException(400)
    if telegram and owner_trial.enrolled(owner):
        raise HTTPException(403)
    if owner_trial.enrolled(owner):
        name = owner_trial.BOTS[slot - 1]
        # A separate namespace prevents overwriting an existing user lease.
        key += ":owner:" + str(slot)
        partners = [
            dict(
                name=name,
                kind="owner",
                resume=body.get("continue_menu") is True and action == "claim",
            )
        ]
    elif "slot" in body:
        raise HTTPException(403)
    if len(pending) >= 16:
        raise HTTPException(503)
    # Never detach a request until explicit consent has been checked. Keep the
    # distributed lock until checks complete, even on a short HTTP deadline.
    task = asyncio.create_task(locked(db, key, owner, partners, action, country))
    pending.add(task)
    task.add_done_callback(pending.discard)
    done, _ = await asyncio.wait({task}, timeout=WAIT[action])
    if not done:
        return {"phase": "checking", "servers": []}
    result = task.result()
    if result is None:
        raise HTTPException(503)
    return result


async def locked(db, key, owner, partners, action, country):
    try:
        lock = db.lock(
            key + ":lock", timeout=65, blocking_timeout=0, thread_local=False
        )
    except Exception:
        return None
    try:
        if not await lock.acquire(blocking=False):
            return {"phase": "checking", "servers": []}
        try:
            async with asyncio.timeout(36):
                return await perform(db, key, owner, partners, action, country)
        finally:
            await lock.release()
    except Exception:
        return None


async def perform(db, key, owner, partners, action, country):
    box = secure.box()
    encoded = await db.get(key)
    row = json.loads(box.decrypt(encoded)) if encoded else {}
    if (action == "claim" and bot_partner.priority_mode()
            and (not row or view(row)["phase"] == "expired")
            and not any(p["kind"] == "owner" for p in partners)):
        # Direct requests must start at the queue, not at a cached keyword hit.
        partners = []

    # The browser never receives Telegram IDs or provides a bot/command.
    # Keep a short-lived candidate bound to the same installation and lock.
    telegram = action.startswith("telegram_")
    replacing = False
    if telegram:
        current = view(row)
        if current["phase"] == "active":
            return current
        replacing = current["phase"] == "unavailable"
        if replacing and (row.get("kind") != "telegram" or not row.get("operation")):
            return current
        if action != "telegram_search" and replacing != (action == "telegram_replace"):
            return {"phase": "telegram_stale", "servers": []}
        candidate_key = key + ":telegram-candidate"
        offer = {"phase": "telegram_found", "servers": []}
        if replacing:
            # Leave the old receipt recoverable on search and cancellation.
            # Bind any replacement to this specific failed operation.
            candidate_key += ":" + row["operation"]
            offer["replace"] = True
        wait = await db.ttl(key + ":cooldown")
        if wait > 0:
            return {"phase": "telegram_empty", "servers": [], "retryAfter": wait,
                    "search": {"previous": True}}
        saved = await db.get(candidate_key)
        item = json.loads(box.decrypt(saved)) if saved else None
        if item and not bot_partner.allowed_candidate(item):
            await db.delete(candidate_key)
            item = None
        if action == "telegram_search":
            if item:
                return offer
            if secure.cooldown > time.time():
                return {"phase": "telegram_empty", "servers": [], "search": {"limited": True},
                        "retryAfter": int(secure.cooldown - time.time()) + 1}
            if secure.lock.locked():
                return {"phase": "busy", "servers": []}
            report = {}
            choices = await bot_partner.discover_for_claim(db, report=report)
            for item in choices:
                if (item["kind"] != "telegram" or not bot_partner.allowed_candidate(item)
                        or not bot_partner.separate(item)):
                    continue
                if replacing and item["uid"] == row.get("bot", {}).get("uid"):
                    continue
                subject = await subject_for(item, owner)
                marker = ("radar:v6:claimed:" + str(item["uid"]) if item.get("single")
                          else PREFIX + "used:" + digest(item["name"] + ":" + subject))
                if await db.exists(marker):
                    continue
                await db.set(candidate_key, box.encrypt(json.dumps(item).encode()), ex=300)
                return offer
            # A cached keyword result must never block the next turn of the queue.
            limit_key = (bot_partner.LISTED_KEY if bot_partner.listed_only() or bot_partner.priority_mode()
                         else bot_partner.SEARCH_KEY)
            wait = max(0, await db.ttl(limit_key), int(secure.cooldown - time.time() + 1))
            return {"phase": "telegram_empty", "retryAfter": wait, "servers": [], "search": report}
        if not item:
            return {"phase": "telegram_stale", "servers": []}
        if secure.lock.locked() or secure.cooldown > time.time():
            return {"phase": "busy", "servers": []}
        if await db.exists(PREFIX + "tg-send"):
            return {"phase": "busy", "servers": []}
        await db.delete(candidate_key)
        if (item.get("kind") != "telegram" or not bot_partner.separate(item)
                or (item.get("single") != "start" and item not in bot_partner.providers(include_listed=True))):
            return {"phase": "telegram_stale", "servers": []}
        partners = [item]
        action = "claim"
        if replacing:
            row = {}

    async def save():
        await db.set(key, box.encrypt(json.dumps(row).encode()), ex=370 * 86400)

    async def undo_reservation():
        if replacing:
            await db.set(key, encoded, ex=370 * 86400)
        else:
            await db.delete(key)

    first = False
    delivery = None
    previous = {}
    if not row or view(row)["phase"] == "expired":
        if action != "claim":
            return view(row)
        if bot_partner.listed_only() and not any(p["kind"] == "owner" for p in partners):
            partners = [p for p in partners if p["kind"] == "telegram" and bot_partner.allowed_candidate(p)]
        if not partners:
            partners = await bot_partner.discover_for_claim(db)
        continuation = False
        for p in partners:
            if country and p.get("countries") and country not in p["countries"]:
                continue
            if p["kind"] in ("telegram", "owner") and (
                secure.cooldown > time.time() or secure.lock.locked()
            ):
                continue
            if p["kind"] == "owner" and not owner_trial.allowed(p["name"]):
                continue
            subject = await subject_for(p, owner)
            if not subject:
                continue
            operation = digest(p["name"] + ":" + subject)
            # Persist the attempt before outbound I/O, including crashes and ambiguous replies.
            marker = PREFIX + "used:" + operation
            if p["kind"] == "telegram" and p.get("single"):
                marker = "radar:v6:claimed:" + str(p["uid"])
            if p["kind"] == "owner":
                marker = PREFIX + "owner-once:" + p["name"]
            if await db.exists(marker):
                if p["kind"] == "telegram" and p.get("single"):
                    bot_partner.directory.pop(p["name"], None)
                continue
            if (
                not continuation
                and p["kind"] in ("telegram", "owner")
                and not await db.set(PREFIX + "tg-send", "1", nx=True, ex=15)
            ):
                return {"phase": "unavailable", "servers": []}
            if not continuation and not await db.set(
                key + ":cooldown", "1", nx=True, ex=60
            ):
                return {"phase": "checking", "servers": []}
            row = dict(
                provider=p["name"],
                kind=p["kind"],
                subject=subject,
                operation=operation,
                at=now(),
                reports=[],
            )
            if p["kind"] == "telegram":
                row["bot"] = p
            async with db.pipeline() as tx:
                await tx.watch(marker)
                if await tx.exists(marker):
                    return {"phase": "unavailable", "servers": []}
                tx.multi()
                tx.set(marker, "1")
                tx.set(key, box.encrypt(json.dumps(row).encode()), ex=370 * 86400)
                await tx.execute()
            if p.get("single") == "start" and p["kind"] == "telegram":
                # Each bot has its own atomic marker. Only a definite paid menu
                # can consume the second slot of this same discovery window.
                try:
                    delivery = await fetch(p, row, True, save)
                    tg_metrics.count("feed_received")
                except bot_partner.PaidMenu as exc:
                    bot_partner.trace_start(row, exc)
                    await undo_reservation()
                    if telegram:
                        return {"phase": "unavailable", "reason": "paid", "servers": []}
                    row = {}
                    continuation = True
                    continue
                except bot_partner.NotSent as exc:
                    bot_partner.trace_start(row, exc)
                    await undo_reservation()
                    if telegram:
                        return {"phase": "unavailable", "reason": "no_offer", "servers": []}
                    return {"phase": "unavailable", "servers": []}
                except Exception as exc:
                    bot_partner.trace_start(row, exc)
                    # Timeout or ambiguous delivery: retain the encrypted receipt.
                    if telegram:
                        code = exc.args[0] if isinstance(exc, ValueError) and exc.args else None
                        reason = ("menu" if code == "unsupported_menu" else
                                  "no_reply" if code == "missing_reply" else "unconfirmed")
                        return {"phase": "unavailable", "reason": reason, "servers": []}
                    return {"phase": "unavailable", "servers": []}
            first = True
            break
        else:
            return view(row)
    else:
        p = next((x for x in partners if x["name"] == row["provider"]), None)
        # The encrypted installation row survives cold starts and directory expiry.
        # Revalidate the current Telegram ID and permission before any status message.
        if row.get("kind") == "telegram" and bot_partner.enabled():
            p = row.get("bot")
        if not p or p["kind"] != row.get("kind", p["kind"]):
            return {"phase": "unavailable", "servers": []}
        if now() - row["at"] < 60:
            return view(row)
        if p["kind"] in ("telegram", "owner") and (
            secure.lock.locked()
            or secure.cooldown > time.time()
            or not await db.set(PREFIX + "tg-send", "1", nx=True, ex=15)
        ):
            return view(row)
        # Never let a failed or cancelled recheck renew the cooldown on old
        # credentials. Persist the empty snapshot before the first external I/O.
        # Retain only the ranking hints locally for this verification pass.
        previous = {item["id"]: item.get("country") for item in row.get("reports", [])}
        row.update(at=now(), reports=[])
        await save()
    try:
        if delivery is not None:
            expiry, left, nodes = delivery
        elif p["kind"] == "owner":
            expiry, left, nodes = await owner_trial.fetch(
                p["name"], owner, row, first, save, p.get("resume", False)
            )
        elif p.get("single") and p["kind"] == "telegram":
            try:
                expiry, left, nodes = await fetch(p, row, first, save)
            finally:
                bot_partner.directory.pop(p["name"], None)
        else:
            expiry, left, nodes = await fetch(p, row, first)
        row.update(
            expires=min(row.get("expires", expiry), expiry), remaining=left, reports=[]
        )
        await save()
        if view(row)["phase"] == "expired":
            return view(row)
        # Protect against providers mistakenly issuing the same credentials to multiple clients.
        exclusive = []
        for node in nodes:
            fingerprint = digest(node["proto"] + "\0" + node["auth"])
            claim = PREFIX + "credential:" + fingerprint
            if (
                await db.set(claim, owner, nx=True, ex=370 * 86400)
                or await db.get(claim) == owner.encode()
            ):
                exclusive.append(node)
        # Rotate untested candidates on each refresh. Give a healthy node from
        # the requested country the first slot, so a long feed cannot starve it.
        if exclusive:
            offset = row.get("cursor", 0) % len(exclusive)
            exclusive = exclusive[offset:] + exclusive[:offset]
            row["cursor"] = offset + 2
            preferred = next(
                (
                    i
                    for i, n in enumerate(exclusive)
                    if identity(n) in previous
                    and (not country or previous[identity(n)] == country)
                ),
                None,
            )
            if preferred is not None:
                exclusive.insert(0, exclusive.pop(preferred))
                row["cursor"] = offset + 1
        reports = await verify(exclusive)
        if p.get("single") == "start" and first:
            logging.warning(
                "radar individual_verification nodes=%d exclusive=%d verified=%d",
                len(nodes), len(exclusive), len(reports),
            )
            if not reports:
                tg_metrics.count("no_verified_nodes")
        if p["kind"] == "owner":
            owner_trial.log("verified=%d" % len(reports))
        row["reports"] = [
            dict(x, expires=row["expires"], remaining=left) for x in reports
        ]
        await save()
        result = view(row)
        if telegram and result["phase"] == "unavailable":
            result["reason"] = "verification"
        if p.get("single") == "start" and first and result["phase"] == "active":
            tg_metrics.count("compatible")
            tg_metrics.count("first_verified")
        return result
    except bot_partner.NotSent:
        # Keep the one-shot marker but do not strand a new installation on a
        # rejected profile forever. Never clear a previously issued subscription.
        if first:
            await undo_reservation()
        return {"phase": "unavailable", "servers": []}
    except Exception:
        return {"phase": "unavailable", "servers": []}
