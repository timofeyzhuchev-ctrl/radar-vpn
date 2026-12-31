"""Opt-in per-installation Telegram delivery. No personal chat history or AI input."""

import asyncio
import json
import logging
import os
import re
import time
from typing import NamedTuple

from telethon import errors, functions, types

from . import secure, trials, bot_formats, tg_metrics

GRANT = "RADAR/1 free VPN trial per installation; automated individual delivery allowed; provider enforces limits"
GRANT_RU = "RADAR/1 бесплатный пробный VPN на установку. Автоматическая индивидуальная выдача разрешена. Лимиты контролирует провайдер"
COMMANDS = ("radar_trial", "radar_status")
directory = {}
MAX_AGE = 86400
MAX_BOTS = 8
POLL_DELAYS = (1, 2, 3)


class PaidMenu(ValueError):
    """A price-only welcome screen, before any trial button was clicked."""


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
        text,
        re.I,
    )


def menu_candidate(target, profile):
    """Only plain /start on explicit individual searches. Never use deep links."""
    uid = getattr(target, "id", None)
    name = getattr(target, "username", "") or ""
    if (
        type(uid) is not int
        or uid <= 0
        or not getattr(target, "bot", False)
        or not re.fullmatch(r"[a-z0-9_]{2,29}bot", name, re.I)
        or any(
            getattr(target, f, False) for f in ("scam", "fake", "deleted", "restricted")
        )
    ):
        return None
    commands = getattr(getattr(profile, "bot_info", None), "commands", None) or []
    if any(c.command in COMMANDS for c in commands):
        return None
    info = getattr(profile, "bot_info", None)
    about = (
        (getattr(profile, "about", "") or "")
        + " "
        + (getattr(info, "description", "") or "")
    )
    label = name + " " + (getattr(target, "first_name", "") or "")
    if not re.search("vpn|впн", label, re.I) and not (
        name.lower() in trial_candidates()
        and re.search("vpn|впн|vless|wireguard|hysteria", about, re.I)
    ):
        return None
    starts = [c.description for c in commands if c.command == "start"]
    # A free /start may return the entire subscription. The caller now reserves
    # this operation before opening the bot. Never follow a URL from its bio.
    if (
        "RADAR/" in about
        or restricted(re.sub(r"https://[^\s]+", "", about))
        or len(starts) > 1
        or any(restricted(t) for t in starts)
    ):
        return None
    item = dict(name=f"tg_{uid}", kind="telegram", uid=uid, username=name.lower())
    return item if separate(item) else None


# Match an explicit free action only. Pricing, WebApps, arbitrary callback
# parameters and ambiguous choices are never execution instructions.
FREE_ACTIONS = {c[1:].encode() for c in bot_formats.COMMANDS[:-1]} | {
    b"trial:start", b"trial:activate", b"trial:get", b"activate_trial",
    b"free_trial_start", b"get_free_vpn", b"try_vpn_free",
}
FREE_DURATION = re.compile(
    r"(?:(?:взять|получить|подключить|активировать|начать|запустить) )?"
    r"(?:бесплатн(?:ый|ая|ую) (?:пробн(?:ый|ая|ую) )?"
    r"(?:доступ|период|тест|пробник|подписк[ау]|vpn|впн)|"
    r"(?:пробный|тестовый) (?:доступ|период) бесплатно|попробовать бесплатно)"
    r"(?: на)? [1-9][0-9]? (?:ч|час|часа|часов|день|дня|дней|сутки|суток)"
    r"|(?:try|get|activate|claim|start)? ?(?:a )?free (?:vpn )?trial"
    r"(?: for)? [1-9][0-9]? (?:hour|day)s?"
)


def caption(value):
    value = " ".join((value or "").casefold().split())
    value = value.strip("🎁🚀⚡🆓✅🔥🟢🛡️✨🎉⏳ ")
    return re.sub(r" (?:[–—-] |\()([1-9]\d? [а-яa-z]+)\)?$", r" \1", value)


def free_button(menu, uid, start):
    if (
        menu.out
        or menu.sender_id != uid
        or menu.id <= start
        or menu.reply_to_msg_id not in (None, start)
        or menu.edit_date
        or menu.fwd_from
        or menu.via_bot_id
        or menu.media
        or getattr(menu, "noforwards", False)
    ):
        return None
    text = menu.raw_text or ""
    if restricted(text):
        return None
    found = []
    for row in menu.buttons or []:
        for button in row:
            label = caption(button.text)
            # An independent purchase button is never the free action.
            if re.fullmatch(r"купить(?: подписку)?|тарифы|buy|pricing", label):
                continue
            if restricted(label):
                return None
            duration = re.fullmatch(
                r"(?:(?:взять|получить|подключить|активировать) )?"
                r"(?:пробный период|пробный доступ|пробную подписку|пробник)"
                r"(?: на)? [1-9][0-9]? (?:день|дня|дней|часа|часов) бесплатно",
                label,
            )
            if (
                (
                    duration
                    or FREE_DURATION.fullmatch(label)
                    or bot_formats.LABEL.fullmatch(label)
                    or label
                    in {
                        "попробовать бесплатно",
                        "активировать бесплатный пробный период",
                        "подключить бесплатный пробный период",
                        "получить бесплатный пробный доступ",
                    }
                )
                and isinstance(button.button, types.KeyboardInlineButton)
                and isinstance(button.button.type, types.InlineButtonTypeCallback)
                and (
                    not button.button.type.requires_password
                    and button.button.type.data in FREE_ACTIONS
                )
            ):
                found.append(button)
    return found[0] if len(found) == 1 else None


def paid_welcome(msg, uid, sent):
    """Only proceed to a second bot when the first clearly sells access."""
    text = msg.raw_text or ""
    if (
        msg.out
        or msg.sender_id != uid
        or msg.id <= sent
        or msg.reply_to_msg_id not in (None, sent)
        or msg.edit_date
        or msg.fwd_from
        or msg.via_bot_id
        or msg.media
        or getattr(msg, "noforwards", False)
    ):
        return False
    if any(
        getattr(b.button.type, "url", None) for row in msg.buttons or [] for b in row
    ) or re.search(
        r"://|expire=|актив|выдан|подключ[её]н|active|activated|issued|ключ|config|subscription link",
        text,
        re.I,
    ):
        return False
    # A mixed offer is not evidence that /start did not already issue access.
    if re.search(r"бесплат|пробн|тестов|\b(?:free|trial)\b", text, re.I):
        return False
    return bool(
        re.search(r"\d+\s*(?:₽|руб|usd|eur|\$)|только платн|paid only", text, re.I)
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


SEARCH_KEY = "radar:personal:tg-search"
REPORT_KEY = SEARCH_KEY + ":report"


def trial_candidates():
    """Optional public handles for read-only lookups, never provider grants."""
    names = re.split(r"[,\s]+", os.getenv("RADAR_TRIAL_CANDIDATES", ""))
    return tuple(dict.fromkeys(
        name.removeprefix("@").lower() for name in names
        if re.fullmatch(r"@?[a-z0-9_]{2,29}bot", name, re.I | re.ASCII)
    ))[:128]


LISTED_KEY = SEARCH_KEY + ":listed"


def priority_mode():
    return os.getenv("RADAR_TRIAL_MODE") == "priority"


def listed_only():
    # An explicitly configured empty list must not fall back to global search.
    return not priority_mode() and (
        os.getenv("RADAR_TRIAL_MODE") == "listed" or "RADAR_TRIAL_CANDIDATES" in os.environ
    )


def allowed_candidate(item):
    return not listed_only() or item.get("username") in trial_candidates()


async def listed_offers(db, report):
    """Resolve exact handles only. Never start a conversation during selection."""
    from . import discovery

    blocked = {s.casefold() for s in discovery.blocked}
    names = [n for n in trial_candidates() if "bot:" + n not in blocked]
    if not names:
        report["empty"] = True
        return []
    if not await db.set(LISTED_KEY, "1", nx=True, ex=15):
        report["recent"] = True
        return []
    try:
        async with asyncio.timeout(12), secure.lock:
            if not enabled() or time.time() < secure.cooldown:
                return []
            tg = secure.client()
            try:
                await tg.connect()
                if not await tg.is_user_authorized():
                    secure.current = "expired"
                    return []
                secure.current = "online"
                secure.checked = int(time.time())
                # Skip unusable profiles, but return at most one eligible bot.
                for _ in range(min(4, len(names))):
                    turn = await db.incr(SEARCH_KEY + ":cursor")
                    name = names[(turn - 1) % len(names)]
                    try:
                        res = await tg(functions.contacts.ResolveUsernameRequest(name))
                    except (errors.UsernameInvalidError, errors.UsernameNotOccupiedError):
                        continue
                    matches = [u for u in res.users
                               if (getattr(u, "username", "") or "").casefold() == name
                               and getattr(u, "bot", False)
                               and not any(getattr(u, flag, False)
                                           for flag in ("scam", "fake", "deleted", "restricted"))]
                    tg_metrics.results("", matches, True)
                    if len(matches) != 1:
                        continue
                    target = matches[0]
                    if not separate(dict(username=name, uid=target.id)):
                        tg_metrics.count("blocked")
                        continue
                    tg_metrics.count("candidates")
                    profile = (await tg(functions.users.GetFullUserRequest(target))).full_user
                    tg_metrics.record_review(target.id)
                    item = descriptor(target, profile)
                    if not item:
                        menu = menu_candidate(target, profile)
                        if not menu:
                            tg_metrics.count("unsupported")
                            continue
                        item = dict(menu, single="start")
                    if item.get("single") and (
                        await db.exists("radar:v6:claimed:" + str(target.id))
                        or await db.exists("radar:personal:tg-inbox:" + str(target.id))
                        or await tg.get_messages(target, limit=1)
                    ):
                        tg_metrics.count("existing")
                        continue
                    if item.get("single") == "start":
                        tg_metrics.count("menu_candidate")
                        return [item]
                    if register(target, profile):
                        tg_metrics.count("approved")
                        return [directory[item["name"]]]
                report["complete"] = True
            finally:
                await tg.disconnect()
    except errors.FloodWaitError as exc:
        await secure.backoff(exc.seconds)
        tg_metrics.count("flood")
        report["limited"] = True
    except (TimeoutError, OSError, ValueError, errors.RPCError):
        tg_metrics.count("error")
        report["interrupted"] = True
    return []


def public_trial(target, profile):
    """A public description for manual inspection, never a grant to activate."""
    name = getattr(target, "username", "") or ""
    if not re.fullmatch(r"[A-Za-z0-9_]{2,29}bot", name, re.I):
        return False
    info = getattr(profile, "bot_info", None)
    text = " ".join([name, getattr(target, "first_name", "") or "",
                     getattr(profile, "about", "") or "", getattr(info, "description", "") or ""])
    text = re.sub(r"https?://\S+", "", text)
    return (bool(re.search("vpn|впн|vless|wireguard", text, re.I))
            and bool(re.search(r"free (?:vpn )?trial|пробн(?:ый|ого|ая|ую)|бесплатн\w* тест|попробовать бесплатно", text, re.I))
            and not restricted(text)
            and "RADAR/" not in text)


async def discover_for_claim(db, *, report=None):
    """One bounded discovery window. No trial button clicks during discovery."""
    if not enabled() or secure.lock.locked() or time.time() < secure.cooldown:
        logging.warning("radar individual_discovery busy_or_offline")
        return []
    if listed_only():
        return await listed_offers(db, report if report is not None else {})
    if not priority_mode():
        return await keyword_offers(db, report)

    # Leave time for the installation lock and response within the iPhone deadline.
    deadline = time.monotonic() + 15
    queue = {}
    offers = await listed_offers(db, queue)
    if offers:
        return offers
    if (not (queue.get("complete") or queue.get("empty"))
            or not enabled() or secure.lock.locked() or time.time() < secure.cooldown):
        if report is not None:
            report.update(queue)
        return []
    alternatives = await keyword_offers(db, report, deadline=deadline)
    if report is not None:
        # Also scrub reports cached by earlier deployments.
        report.pop("publicBots", None)
    # The one-step Android flow must not try a second bot after a paid menu.
    return alternatives if report is not None else alternatives[:1]


async def keyword_offers(db, report, *, deadline=None):
    from . import discovery, ai_search

    if not await db.set(SEARCH_KEY, "1", nx=True, ex=900):
        if report is not None:
            cached = await db.get(REPORT_KEY)
            if cached:
                report.update(json.loads(secure.box().decrypt(cached)))
            report["cached"] = True
        logging.warning("radar individual_discovery recent")
        return providers()
    await db.delete(REPORT_KEY)
    slot = int(time.time() // (180 if report is not None else 900))
    terms = tg_metrics.TRIAL_TERMS
    term = terms[slot % len(terms)]
    if slot % 2:
        term = ai_search.trial_term(slot + 1, 2, term)
    if ai_search.enabled:
        term = tg_metrics.choose(ai_search.state, slot, term)
    menus = []
    try:
        budget = 14 if report is not None else 7
        if deadline is not None:
            budget = min(budget, deadline - time.monotonic())
        async with asyncio.timeout(budget):
            await secure.discover(
                term,
                {x.casefold() for x in discovery.blocked},
                individual_only=True,
                menus=menus,
                report=report,
            )
    except TimeoutError:
        if report is not None:
            report["interrupted"] = True
        tg_metrics.count("timeout")
        logging.warning("radar individual_discovery interrupted reason=timeout")
    except (ValueError, OSError, errors.RPCError):
        if report is not None:
            report["interrupted"] = True
        tg_metrics.count("error")
        logging.warning("radar individual_discovery interrupted reason=error")
    ready = providers()
    logging.warning(
        "radar individual_discovery compatible=%d pending_menus=%d",
        len(ready),
        len(menus),
    )
    if report is not None:
        if secure.cooldown > time.time():
            report["limited"] = True
        # Only shorten our own negative-result cache after a completed read.
        # Telegram flood waits, RPC errors and activation limits remain separate.
        if (not ready and not menus and report.get("complete")
                and not report.get("errors") and not report.get("limited")):
            await db.expire(SEARCH_KEY, 180)
        ttl = max(1, await db.ttl(SEARCH_KEY))
        await db.set(REPORT_KEY, secure.box().encrypt(json.dumps(report).encode()), ex=ttl)
    # Menu candidates are scoped to this caller, never listed as usable offers.
    if priority_mode() and menus:
        return menus[:1]
    return ready or menus


def providers(*, include_listed=False):
    if not enabled():
        return []
    from . import discovery

    blocked = {name.casefold() for name in discovery.blocked}
    if listed_only() and not include_listed:
        return []
    if priority_mode() and not include_listed:
        blocked.update("bot:" + name for name in trial_candidates())
    return [
        p
        for p in reversed(list(directory.values()))
        if 0 <= time.time() - p["seen"] < MAX_AGE
        and allowed_candidate(p)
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

    if not partner.get("single") or (
        reply.media is not None
        and not isinstance(reply.media, types.MessageMediaWebPage)
    ):
        return None
    body = (reply.raw_text or "").strip()
    # Only the dedicated subscription route. No redirects, query strings or credentials.
    links = re.findall(r"https?://\S+", body, re.I)
    if len(links) != 1:
        return None
    url = links[0]
    if (
        not seven.valid_feed(url)
        or not re.fullmatch(
            r"https://[a-z0-9.-]+/(?:sub|subscription)/[a-zA-Z0-9_~-]{16,192}", url
        )
        or url != record.get("feed_url", url)
    ):
        return None
    caption = body.replace(url, "")
    if (
        "://" in caption
        or restricted(caption)
        or re.search(
            r"уже|ист[её]к|исчерпан|отозван|закончился|expired|revoked|used",
            caption,
            re.I,
        )
    ):
        return None
    return SubscriptionLink(url)


def plain_greeting(message, uid, start):
    """An isolated salutation may arrive one poll before the actual menu."""
    return (
        not message.out
        and message.sender_id == uid
        and message.id > start
        and message.reply_to_msg_id in (None, start)
        and not any(getattr(message, k, None) for k in (
            "edit_date", "media", "noforwards", "fwd_from", "via_bot_id",
            "buttons", "reply_markup", "entities", "action",
        ))
        and re.fullmatch(
            r"(?:👋 +)?(?:привет|здравствуйте|добро пожаловать|hello|welcome)[!.]?",
            (message.raw_text or "").strip().casefold(),
        ) is not None
    )


def trace_start(record, exc):
    """Report a closed vocabulary only, never bot names, replies or exceptions."""
    stage = "callback" if record.get("clicked") else (
        "welcome" if record.get("sent_id") else "before_start"
    )
    code = exc.args[0] if type(exc) in (ValueError, NotSent) and exc.args else None
    if isinstance(exc, TimeoutError):
        code = "timeout"
        tg_metrics.count("timeout")
    elif isinstance(exc, PaidMenu):
        code = "paid"
    elif type(code) is not str or code not in (
        "identity", "permission", "existing_conversation", "no_trial_button",
        "ambiguous", "unsupported_menu", "missing_reply", "unbound", "conditions",
        "missing_expiry", "remote_feed", "cooldown", "disabled", "login", "offline",
    ):
        code = "other"
    if stage == "before_start":
        tg_metrics.count("pre_start_rejected")
    elif code == "missing_reply":
        tg_metrics.count("no_response")
    elif code in ("ambiguous", "unbound"):
        tg_metrics.count("ambiguous_response")
    logging.warning("radar individual_menu stage=%s reason=%s", stage, code)


async def single_delivery(tg, target, partner, record, first, save, permitted):
    """One advertised command for the entire bot. Status reads the exact reply only."""
    from . import telegram_source, subscription

    starting = partner.get("single") == "start"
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
            target,
            "/start" if starting else partner["single"],
            parse_mode=None,
            link_preview=False,
        )
        record["sent_id"] = sent.id
        if starting:
            tg_metrics.count("start_sent")
            record["opened_at"] = int(time.time())
        await save()
    sent_id = record.get("sent_id")
    if type(sent_id) is not int or sent_id <= 0:
        raise ValueError("unknown_operation")
    delays = list(POLL_DELAYS if first else (0,))
    while delays:
        await asyncio.sleep(delays.pop(0))
        pinned = record.get("reply_id") if starting and not first else None
        if pinned is not None:
            # Later reminders must neither replace nor hide an accepted receipt.
            messages = await tg.get_messages(target, ids=[pinned])
            if not messages or messages[0] is None:
                raise ValueError("receipt_missing")
        else:
            messages = await tg.get_messages(target, min_id=sent_id, limit=5)
        if not messages:
            continue
        if starting and first and not record.get("clicked") and permitted():
            if len(messages) == 1 and plain_greeting(messages[0], target.id, sent_id):
                continue
            if len(messages) == 2:
                latest, earlier = sorted(messages, key=lambda msg: msg.id, reverse=True)
                if (
                    earlier.id < latest.id and latest.buttons
                    and plain_greeting(earlier, target.id, sent_id)
                ):
                    messages = [latest]
        if len(messages) != 1 or not permitted():
            raise ValueError("ambiguous")
        reply = messages[0]
        if starting and first and not record.get("clicked"):
            if paid_welcome(reply, target.id, sent_id):
                tg_metrics.count("paid")
                tg_metrics.count("paid_menu")
                raise PaidMenu()
            if reply.buttons:
                button = free_button(reply, target.id, sent_id)
                if button is None:
                    tg_metrics.count("menu")
                    # Keep an ambiguous delivery sealed. A plain menu without
                    # any credentials can be abandoned on a future explicit request.
                    if (
                        not reply.media
                        and not reply.out
                        and reply.sender_id == target.id
                        and not reply.fwd_from
                        and not reply.via_bot_id
                        and not reply.edit_date
                        and not getattr(reply, "noforwards", False)
                        and not re.search(
                            r"://|expire=|активир|выдан|issued|config|ключ",
                            reply.raw_text or "",
                            re.I,
                        )
                        and not any(
                            getattr(b.button.type, "url", None)
                            for line in reply.buttons
                            for b in line
                        )
                    ):
                        raise NotSent("no_trial_button")
                    raise ValueError("unsupported_menu")
                # Never replay a click after a crash or ambiguous callback.
                record.update(sent_id=reply.id, clicked=True)
                await save()
                if not permitted():
                    raise ValueError("disabled")
                tg_metrics.count("callback_attempt")
                await button.click()
                sent_id = reply.id
                delays = list(POLL_DELAYS)
                continue
        # Some first-party bots do not thread their only reply. Bind it to
        # the pristine, reserved conversation and pin the exact message ID.
        unthreaded = starting and reply.reply_to_msg_id is None
        if (
            reply.out
            or reply.sender_id != target.id
            or reply.id <= sent_id
            or (not unthreaded and reply.reply_to_msg_id != sent_id)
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
        if unthreaded and (
            not link
            or (
                not first
                and not record.get("reply_id")
                and time.time() - record.get("opened_at", 0) > 300
            )
        ):
            raise ValueError("unbound")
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
                and (not first or allowed_candidate(partner))
                and (
                    not first
                    or partner.get("single") == "start"
                    or partner in providers(include_listed=True)
                )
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
            if partner.get("single") in ("menu", "start"):
                if menu_candidate(target, profile) != {
                    k: v
                    for k, v in partner.items()
                    if k not in ("seen", "start", "menu", "single")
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
            inbox = await secure.remote.set(
                "radar:personal:tg-inbox:" + str(target.id), "1", nx=True
            )
            if first and partner.get("single") == "start" and not inbox:
                raise NotSent("existing_conversation")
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
