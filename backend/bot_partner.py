"""Opt-in per-installation Telegram delivery. No personal chat history or AI input."""

import asyncio
import json
import logging
import os
import re
import time
from typing import NamedTuple

from telethon import errors, functions, types

from . import secure, trials, bot_formats

GRANT = "RADAR/1 free VPN trial per installation; automated individual delivery allowed; provider enforces limits"
GRANT_RU = "RADAR/1 бесплатный пробный VPN на установку. Автоматическая индивидуальная выдача разрешена. Лимиты контролирует провайдер"
COMMANDS = ("radar_trial", "radar_status")
directory = {}
MAX_AGE = 86400
MAX_BOTS = 8
POLL_DELAYS = (1, 2, 3)


class NotSent(ValueError):
    """The provider was rejected before a trial command could leave the server."""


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


def agreed(uid, text):
    """Out-of-band agreements for specific Telegram IDs, never usernames."""
    ids = os.getenv("RADAR_TRIAL_BOT_IDS", "").strip().split(",")
    return (
        type(uid) is int and uid > 0
        and str(uid) in {v.strip() for v in ids}
        and not bot_formats.RISK.search(text)
        and not re.search(
            r"запрещ|нельзя|не разреш|только|личн|персональн|автоспис|карт[ау]|недоступ|"
            r"\b(?:no|not|only|private|personal|prohibited|forbidden|disabled|revoked|denied)\b",
            text, re.I,
        )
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
    if bot_formats.RISK.search(about + "\n" + "\n".join(commands.values())):
        return None
    if re.search(
        r"\b(?:not|no|prohibited|personal|forbidden)\b|запрещ|нельзя|не разреш",
        about,
        re.I,
    ):
        return None
    item = dict(name=f"tg_{uid}", kind="telegram", uid=uid, username=name.lower())
    if {GRANT, GRANT_RU}.intersection(line.strip() for line in about.splitlines()):
        return item if all(key in commands for key in COMMANDS) else None
    # A provider may permit redistribution of one free trial, without supporting
    # per-installation RPCs. Do not invent a person or repeat the offer per install.
    if "RADAR/" in about or any(k in commands for k in COMMANDS):
        return None
    candidates = [
        "/" + name for name in commands if "/" + name in bot_formats.COMMANDS[:-1]
    ]
    if len(candidates) != 1 or len(commands) != len(meta.commands):
        return None
    command = candidates[0]
    policy = trials.policy(about + "\n" + commands[command[1:]] + "\n" + command)
    description = commands[command[1:]]
    if policy != command and not (
        agreed(uid, about + "\n" + description)
        and re.search(r"\bfree (?:vpn )?(?:trial|test)\b|\bбесплатн\w* (?:пробн|тест)", description, re.I)
    ):
        return None
    if not re.search(r"бесплат|free", description, re.I):
        return None
    if re.search(
        r"отключ|недоступ|исключ|аннулир|карт[ау]|автопрод|на человека|персональн|ручн|\b(disabled|revoked|except|unavailable|manual|denied|per (user|person)|activation fee)\b",
        about + "\n" + "\n".join(commands.values()),
        re.I,
    ):
        return None
    return dict(item, single=command)


def separate(partner, *, personal=False):
    """Never mix the paired account's legacy inbox and per-installation receipts."""
    from . import telegram_source

    from .owner_trial import BOTS
    if not personal and partner["username"].lower() in BOTS:
        return False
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


def restricted(text):
    return bot_formats.RISK.search(text) or re.search(
        r"запрещ|нельзя|не разреш|не допуска|только для|личн|персональн|карт[ау]|"
        r"автоматически актив|автоматическ.+продлен|списан|не бесплат|"
        r"\b(?:no|not|only|private|personal|prohibited|forbidden|disabled|revoked|denied|"
        r"nontransferable|automatically|auto.activate|terms apply)\b|https?://|://",
        text, re.I,
    )


def menu_candidate(target, profile):
    """Only plain /start on explicit individual searches. Never use deep links."""
    uid = getattr(target, "id", None)
    name = getattr(target, "username", "") or ""
    if (type(uid) is not int or uid <= 0 or not getattr(target, "bot", False)
        or not re.fullmatch(r"[a-z0-9_]{2,29}bot", name, re.I)
        or any(getattr(target, f, False) for f in ("scam", "fake", "deleted", "restricted"))
        or not re.search("vpn|впн", name + " " + (getattr(target, "first_name", "") or ""), re.I)):
        return None
    commands = getattr(getattr(profile, "bot_info", None), "commands", None) or []
    if any(c.command in COMMANDS for c in commands):
        return None
    info = getattr(profile, "bot_info", None)
    about = (getattr(profile, "about", "") or "") + " " + (getattr(info, "description", "") or "")
    starts = [c.description for c in commands if c.command == "start"]
    if ("RADAR/" in about or restricted(about) or len(starts) > 1
        or any(re.search("trial|пробн|актив|activate|free|бесплат|тест", t, re.I)
               or restricted(t) for t in starts)):
        return None
    item = dict(name=f"tg_{uid}", kind="telegram", uid=uid, username=name.lower())
    return item if separate(item) else None


def free_button(menu, uid, start):
    if (menu.out or menu.sender_id != uid or menu.id <= start
        or menu.reply_to_msg_id not in (None, start) or menu.edit_date
        or menu.fwd_from or menu.via_bot_id or menu.media or getattr(menu, "noforwards", False)):
        return None
    text = menu.raw_text or ""
    if restricted(text):
        return None
    found = []
    for row in menu.buttons or []:
        for button in row:
            label = button.text.strip().lstrip("🎁🚀⚡🆓✅🔥 ").casefold()
            if restricted(label):
                return None
            if (bot_formats.LABEL.fullmatch(label) or label in {
                "попробовать бесплатно", "активировать бесплатный пробный период",
                "подключить бесплатный пробный период", "получить бесплатный пробный доступ",
            }) and isinstance(button.button, types.KeyboardInlineButton) and isinstance(button.button.type, types.InlineButtonTypeCallback) and (
                not button.button.type.requires_password and button.button.type.data in
                {c[1:].encode() for c in bot_formats.COMMANDS[:-1]}
            ):
                found.append(button)
    return found[0] if len(found) == 1 else None


async def inspect_menu(tg, target, item):
    """At most one menu per bot. No trial action before device reservation."""
    uid = item["uid"]
    if (not enabled() or not separate(item) or await tg.get_messages(target, limit=1)
        or await secure.remote.exists("radar:v6:claimed:" + str(uid))
        or not await secure.remote.set("radar:personal:tg-inbox:" + str(uid), "1", nx=True)):
        return False
    start = await tg.send_message(target, "/start", parse_mode=None, link_preview=False)
    for delay in (0.4, 0.6):
        await asyncio.sleep(delay)
        messages = await tg.get_messages(target, min_id=start.id, limit=2)
        if not messages:
            continue
        if len(messages) != 1 or not enabled() or not separate(item):
            return False
        menu = messages[0]
        if free_button(menu, uid, start.id) is None:
            return False
        directory[item["name"]] = dict(item, single="menu", start=start.id,
            menu=menu.id, seen=int(time.time()))
        while len(directory) > MAX_BOTS:
            directory.pop(next(iter(directory)))
        return True
    return False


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
    """One bounded discovery window. No trial button clicks during discovery."""
    from . import discovery, ai_search, tg_metrics

    if not enabled() or secure.lock.locked() or time.time() < secure.cooldown:
        logging.warning("radar individual_discovery busy_or_offline")
        return []
    if not await db.set("radar:personal:tg-search", "1", nx=True, ex=900):
        logging.warning("radar individual_discovery recent")
        return providers()
    slot = int(time.time() // 900)
    terms = (
        "бесплатный vpn бот",
        "free vpn trial",
        "vpn пробный",
        "впн бесплатно",
        "vpn trial",
        "vpn тестовый доступ",
    )
    term = terms[slot % len(terms)]
    if slot % 2:
        term = ai_search.trial_term(slot + 1, 2, term)
    if ai_search.enabled:
        term = tg_metrics.choose(ai_search.state, slot, term)
    try:
        async with asyncio.timeout(7):
            await secure.discover(
                term, {x.casefold() for x in discovery.blocked}, individual_only=True
            )
    except TimeoutError:
        tg_metrics.count("timeout")
        logging.warning("radar individual_discovery interrupted reason=timeout")
    except (ValueError, OSError, errors.RPCError):
        tg_metrics.count("error")
        logging.warning("radar individual_discovery interrupted reason=error")
    ready = providers()
    logging.warning("radar individual_discovery compatible=%d", len(ready))
    return ready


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


class SubscriptionLink(NamedTuple):
    url: str


def subscription_link(reply, partner, record):
    """Accept a single bound subscription receipt, never follow menu or checkout URLs."""
    from . import seven

    if not partner.get("single") or reply.media is not None:
        return None
    body = (reply.raw_text or "").strip()
    # Only the dedicated subscription route. No redirects, query strings or credentials.
    links = re.findall(r"https?://\S+",body,re.I)
    if len(links)!=1:
        return None
    url=links[0]
    if (not seven.valid_feed(url) or
        not re.fullmatch(r"https://[a-z0-9.-]+/(?:sub|subscription)/[a-zA-Z0-9_~-]{16,192}",url)
        or url != record.get("feed_url",url)):
        return None
    caption=body.replace(url,"")
    if ("://" in caption or restricted(caption) or
        re.search(r"уже|ист[её]к|исчерпан|отозван|закончился|expired|revoked|used",caption,re.I)):
        return None
    return SubscriptionLink(url)


async def single_delivery(tg, target, partner, record, first, save, permitted):
    """One advertised command for the entire bot. Status reads the exact reply only."""
    from . import telegram_source, subscription

    if first and partner["single"] == "menu":
        messages = await tg.get_messages(target, min_id=partner["start"], limit=2)
        if len(messages) != 1 or messages[0].id != partner["menu"]:
            raise NotSent("menu_changed")
        button = free_button(messages[0], target.id, partner["start"])
        if not button or not permitted():
            raise NotSent("menu_changed")
        record["sent_id"] = partner["menu"]
        await save()
        if not permitted():
            raise NotSent("disabled")
        await button.click()
    elif first:
        if await tg.get_messages(target, limit=1) or not permitted():
            raise NotSent("existing_conversation")
        sent = await tg.send_message(
            target, partner["single"], parse_mode=None, link_preview=False
        )
        record["sent_id"] = sent.id
        await save()
    sent_id = record.get("sent_id")
    if type(sent_id) is not int or sent_id <= 0:
        raise ValueError("unknown_operation")
    for delay in POLL_DELAYS if first else (0,):
        await asyncio.sleep(delay)
        messages = await tg.get_messages(target, min_id=sent_id, limit=5)
        if not messages:
            continue
        if len(messages) != 1 or not permitted():
            raise ValueError("ambiguous")
        reply = messages[0]
        if (
            reply.out
            or reply.sender_id != target.id
            or reply.id <= sent_id
            or reply.reply_to_msg_id != sent_id
            or reply.edit_date
            or reply.fwd_from
            or reply.via_bot_id
            or reply.buttons
            or getattr(reply, "reply_markup", None)
            or getattr(reply, "noforwards", False)
            or reply.id != record.get("reply_id", reply.id)
        ):
            raise ValueError("unbound")
        link = subscription_link(reply, partner, record)
        if link:
            record.update(reply_id=reply.id, feed_url=link.url)
            await save()
            return subscription.quota(reply.raw_text) + (link,)
        text = reply.raw_text or ""
        if bot_formats.RISK.search(text) or re.search(
            r"\b(?:already|existing|expired|revoked|used)\b|уже|ист[её]к|исчерпан|подтверж|карт[ау]|автопрод|https?://",
            text,
            re.I,
        ):
            raise ValueError("conditions")
        doc = text
        if reply.media is not None:
            f = reply.file
            if (
                not f
                or not 0 < f.size <= 262144
                or f.mime_type
                not in (
                    "image/png",
                    "image/jpeg",
                    "image/webp",
                    "application/json",
                    "text/plain",
                    "application/yaml",
                    "text/yaml",
                )
            ):
                raise ValueError("file")
            buf = await reply.download_media(file=bytes)
            if not buf or len(buf) > 262144:
                raise ValueError("size")
            doc = await asyncio.to_thread(telegram_source.extract, buf, f.mime_type)
        expiry, left = subscription.quota(text)
        if len(re.findall(r"\bexpire=\d+\b", text, re.I)) != 1 or not expiry:
            raise ValueError("missing_expiry")
        if "https://" in doc.lower() or "http://" in doc.lower():
            raise ValueError("remote_feed")
        record["reply_id"] = reply.id
        return expiry, left, doc
    raise ValueError("missing_reply")


async def exchange(partner, body, first, *, record=None, save=None):
    """Send only a pre-reserved free operation, or ask for status. Recheck reserved menus before clicking."""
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
                raise NotSent("identity")
            profile = (await tg(functions.users.GetFullUserRequest(target))).full_user
            if partner.get("single") == "menu":
                if menu_candidate(target, profile) != {
                    k: v for k, v in partner.items() if k not in ("seen", "start", "menu", "single")
                }:
                    directory.pop(partner["name"], None)
                    raise NotSent("permission")
            elif descriptor(target, profile) != {
                k: v for k, v in partner.items() if k != "seen"
            }:
                directory.pop(partner["name"], None)
                raise NotSent("permission")
            if not permitted():
                raise ValueError("disabled")
            # Reserve this Telegram account/provider pair against legacy menu collection.
            await secure.remote.set(
                "radar:personal:tg-inbox:" + str(target.id), "1", nx=True
            )
            if not permitted():
                raise ValueError("disabled")
            if partner.get("single"):
                return await single_delivery(
                    tg, target, partner, record, first, save, permitted
                )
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
