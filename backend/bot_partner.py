"""Opt-in per-installation Telegram delivery. No personal chat history or AI input."""

import asyncio
import json
import os
import re
import time

from telethon import errors, functions, types

from . import secure, trials, bot_formats

GRANT = "RADAR/1 free VPN trial per installation; automated individual delivery allowed; provider enforces limits"
GRANT_RU = "RADAR/1 бесплатный пробный VPN на установку. Автоматическая индивидуальная выдача разрешена. Лимиты контролирует провайдер"
COMMANDS = ("radar_trial", "radar_status")
directory = {}
MAX_AGE = 86400
MAX_BOTS = 8
POLL_DELAYS = (1, 2, 3)


def enabled():
    return bool(
        os.getenv("RADAR_PRIVATE_OFFERS") == "1"
        and os.getenv("RADAR_EDGE") != "1"
        and trials.state.get("enabled")
        and secure.remote is not None
        and secure.shared
        and secure.session
        and secure.current != "expired"
    )


def descriptor(target, profile):
    """Only an explicit public grant and both advertised RPCs count. No inference."""
    name = getattr(target, "username", None)
    uid = getattr(target, "id", None)
    if (
        not name
        or not re.fullmatch("[A-Za-z0-9_]{2,29}bot", name, re.I)
        or type(uid) is not int
        or uid <= 0
        or not getattr(target, "bot", False)
        or any(
            getattr(target, f, False) for f in ("scam", "fake", "deleted", "restricted")
        )
    ):
        return None
    meta = getattr(profile, "bot_info", None)
    commands = {
        item.command: item.description for item in getattr(meta, "commands", None) or []
    }
    about = (profile.about or "") + "\n" + (getattr(meta, "description", None) or "")
    if not {GRANT, GRANT_RU}.intersection(line.strip() for line in about.splitlines()):
        return None
    if not all(key in commands for key in COMMANDS):
        return None
    if bot_formats.RISK.search(about + "\n" + "\n".join(commands.values())):
        return None
    if re.search(
        r"\b(?:not|no|prohibited|personal|forbidden)\b|запрещ|нельзя|не разреш",
        about,
        re.I,
    ):
        return None
    return dict(name=f"tg_{uid}", kind="telegram", uid=uid, username=name.lower())


def separate(partner):
    """Never mix the paired account's legacy inbox and per-installation receipts."""
    from . import telegram_source

    name = "bot:" + partner["username"]
    used = trials.state.get("used", {})
    return (
        partner["uid"] not in used.values()
        and name not in used
        and name != (trials.state.get("source") or "").casefold()
        and not any(
            src.casefold() == name or rule.get("provider") == partner["uid"]
            for src, rule in telegram_source.rules.items()
        )
    )


def register(target, profile):
    if not enabled():
        return False
    item = descriptor(target, profile)
    if not item or not separate(item):
        return False
    directory.pop(item["name"], None)
    directory[item["name"]] = dict(item, seen=int(time.time()))
    while len(directory) > MAX_BOTS:
        directory.pop(next(iter(directory)))
    return True


async def discover_for_claim(db):
    """Read profiles once across all installations. Do not send or click here."""
    from . import discovery, ai_search

    if not enabled() or secure.lock.locked() or time.time() < secure.cooldown:
        return []
    if not await db.set("radar:personal:tg-search", "1", nx=True, ex=900):
        return providers()
    term = ai_search.trial_term(int(time.time() // 900) + 1, 2, "free vpn trial")
    try:
        async with asyncio.timeout(7):
            await secure.discover(
                term, {x.casefold() for x in discovery.blocked}, individual_only=True
            )
    except (TimeoutError, ValueError, OSError):
        pass
    return providers()


def providers():
    if not enabled():
        return []
    from . import discovery

    blocked = {name.casefold() for name in discovery.blocked}
    return [
        p
        for p in reversed(list(directory.values()))
        if 0 <= time.time() - p["seen"] < MAX_AGE
        and separate(p)
        and "bot:" + p["username"] not in blocked
    ]


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate_field")
        obj[key] = value
    return obj


async def receipt(message, sent, uid):
    if (
        message.out
        or message.id <= sent
        or message.sender_id != uid
        or message.reply_to_msg_id != sent
        or message.edit_date
        or message.fwd_from
        or message.via_bot_id
        or getattr(message, "reply_markup", None)
        or message.buttons
    ):
        raise ValueError("unbound")
    if isinstance(message.media, types.MessageMediaDocument):
        file = message.file
        if (
            not file
            or file.mime_type not in ("application/json", "text/plain")
            or not 0 < file.size <= 262144
            or message.raw_text
        ):
            raise ValueError("attachment")
        data = await message.download_media(file=bytes)
        if not data or len(data) > 262144:
            raise ValueError("size")
        text = data.decode("utf-8-sig")
    elif message.media is None:
        text = message.raw_text
    else:
        raise ValueError("media")
    raw = json.loads(text, object_pairs_hook=unique)
    fields = {
        "subject",
        "operation",
        "free_trial",
        "auto_renew",
        "charged_minor",
        "status",
        "expires",
        "remaining",
        "subscription",
    }
    if not isinstance(raw, dict) or set(raw) - fields:
        raise ValueError("receipt")
    return raw


async def exchange(partner, body, first):
    """Send only a pre-reserved free operation, or ask for status. Never click."""
    if not enabled() or secure.cooldown > time.time():
        raise ValueError("offline")
    async with asyncio.timeout(14), secure.lock:
        from . import discovery

        def permitted():
            return (
                enabled()
                and separate(partner)
                and (not first or partner in providers())
                and "bot:" + partner["username"]
                not in {v.casefold() for v in discovery.blocked}
            )

        if not permitted() or secure.cooldown > time.time():
            raise ValueError("disabled")
        tg = secure.client()
        try:
            await tg.connect()
            if not await tg.is_user_authorized():
                secure.current = "expired"
                raise ValueError("login")
            target = await tg.get_entity("@" + partner["username"])
            if target.id != partner["uid"]:
                directory.pop(partner["name"], None)
                raise ValueError("identity")
            profile = (await tg(functions.users.GetFullUserRequest(target))).full_user
            if descriptor(target, profile) != {
                k: v for k, v in partner.items() if k != "seen"
            }:
                directory.pop(partner["name"], None)
                raise ValueError("permission")
            if not permitted():
                raise ValueError("disabled")
            # Reserve this Telegram account/provider pair against legacy menu collection.
            await secure.remote.set(
                "radar:personal:tg-inbox:" + str(target.id), "1", nx=True
            )
            if not permitted():
                raise ValueError("disabled")
            cmd = COMMANDS[0 if first else 1]
            request = "/" + cmd + " " + json.dumps(body, separators=(",", ":"))
            sent = await tg.send_message(
                target, request, parse_mode=None, link_preview=False
            )
            for delay in POLL_DELAYS:
                await asyncio.sleep(delay)
                replies = await tg.get_messages(target, min_id=sent.id, limit=5)
                bound = [
                    m for m in replies if not m.out and m.reply_to_msg_id == sent.id
                ]
                if not bound:
                    continue
                if len(bound) != 1 or not permitted():
                    raise ValueError("ambiguous")
                return await receipt(bound[0], sent.id, target.id)
            raise ValueError("timeout")
        except errors.FloodWaitError as exc:
            await secure.backoff(exc.seconds)
            raise ValueError("cooldown") from None
        finally:
            await tg.disconnect()
