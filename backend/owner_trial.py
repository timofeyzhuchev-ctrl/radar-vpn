"""Personal Telegram delivery for the account owner's installation only.

No public grant or trial catalogue entry. A deployment setting pins the owner
by installation digest and expires. Nothing runs on startup or on status.
"""

import asyncio
import hmac
import logging
import os
import re
import time
from urllib.parse import urlsplit

from telethon import errors, types

from . import bot_formats, bot_partner, discovery, secure, seven, subscription

# Public instructions: evilvps.app/vpn-trial and vpnproinfo.com/baza-znaniy/probnyy-period-happ/
BOTS = ("evil_vpnbot", "vpnpr0_bot")
GUARD = re.compile(
    r"captcha|капч|не робот|подпиш|подтверди|принимаю|согласитесь|примите услов|"
    r"подписаться на|авторизуй|оплатите|введите карт|автопродление включено|"
    r"уже использ|пробный период заверш|купите|join channel|verify|accept terms|auto.renewal enabled",
    re.I,
)
FREE = re.compile(
    r"(?:(?:получить|начать|включить|подключить|активировать|запустить|взять|попробовать) )?"
    r"(?:бесплатно|3 дня бесплатно|бесплатно (?:на )?3 дня|бесплатн(?:ый|ую|ая) (?:доступ|пробный период|пробную подписку|vpn|тест)|"
    r"(?:тестовый доступ|пробный (?:доступ|период)|пробную подписку|пробник)(?: на 3 дня)?(?: бесплатно)?|"
    r"3 дня в подарок|3 бесплатных дня)"
)
DELAYS = (1, 2, 2, 2)
LOG = logging.getLogger(__name__)


def enrolled(owner):
    setting = os.getenv("RADAR_OWNER_WINDOW", "")
    if not re.fullmatch("[a-f0-9]{64}:[0-9]{10}", setting):
        return False
    pin, end = setting.split(":")
    return hmac.compare_digest(pin, owner) and 0 < int(end) - time.time() <= 3600


def allowed(name):
    return (
        name in BOTS
        and bot_partner.enabled()
        and time.time() >= secure.cooldown
        and "bot:" + name not in {s.casefold() for s in discovery.blocked}
    )


def log(event):
    # Only fixed event names and counts, never Telegram content, identities or URLs.
    LOG.warning("radar owner_trial %s", event)


def label(button):
    return " ".join(re.sub(r"^[^\w]+|[^\w]+$", "", button.text.casefold()).split())


def condition(text):
    # Return coarse reasons only. Neither the message nor the match is logged.
    categories = (
        ("captcha", "captcha|капч|не робот"),
        ("channel", "подпиш|подписаться на|join channel"),
        ("terms", "принимаю|согласитесь|примите услов|accept terms"),
        ("expired", "уже использ|пробный период заверш"),
        ("confirm", "подтверди|авторизуй|verify"),
        (
            "payment",
            r"(?:пробн\w*|trial).{0,12}\d+\s*(?:₽|руб|USD|EUR)|(?:привяж|добавьте) карт",
        ),
    )
    for code, pattern in categories:
        if re.search(pattern, text, re.I):
            return code
    return "payment" if GUARD.search(text) else None


def choices(messages, read_key=False):
    found = []
    for msg in messages:
        text = msg.raw_text or ""
        if condition(text):
            return []
        for row in msg.buttons or []:
            for b in row:
                k = b.button.type
                title = label(b)
                if not isinstance(
                    k, (types.InlineButtonTypeCallback, types.ButtonTypeDefault)
                ):
                    continue
                if isinstance(k, types.InlineButtonTypeCallback):
                    if (
                        k.requires_password
                        or not k.data
                        or bot_formats.RISK.search(
                            k.data.decode("utf8", "ignore").replace("_", " ")
                        )
                    ):
                        continue
                if read_key:
                    if title not in (
                        "мой ключ",
                        "моя подписка",
                        "показать ключ",
                        "скопировать ключ",
                        "получить ссылку",
                        "my key",
                    ):
                        continue
                elif not (FREE.fullmatch(title) or bot_formats.LABEL.fullmatch(title)):
                    continue
                if not bot_formats.RISK.search(title):
                    found.append(b)
    return found


def feed(messages):
    urls = set()
    for msg in messages:
        text = msg.raw_text or ""
        candidates = re.findall(r'https://[^\s<>"\x27]+', text)
        for entity in getattr(msg, "entities", None) or []:
            if isinstance(entity, types.MessageEntityTextUrl):
                candidates.append(entity.url)
        for row in msg.buttons or []:
            for button in row:
                kind = button.button.type
                if isinstance(kind, types.InlineButtonTypeCopy):
                    candidates.append(kind.copy_text)
                if isinstance(kind, types.InlineButtonTypeUrl) and re.search(
                    "ключ|ссылк|подписк|happ", label(button)
                ):
                    candidates.append(kind.url)
        for url in candidates:
            url = bot_formats.unwrap(url.strip())
            if not seven.valid_feed(url):
                continue
            addr = urlsplit(url)
            if (
                addr.hostname in ("t.me", "telegram.me", "telegram.org")
                or addr.query
                or not re.fullmatch(
                    r"/(?:[A-Za-z0-9_-]{1,36}/){0,3}[A-Za-z0-9_=~-]{12,256}/?",
                    addr.path,
                )
                or re.search(
                    "support|activate|redirect|account|register|checkout|confirm|cancel|revoke|reset|agreement|privacy|offer|legal",
                    addr.path,
                    re.I,
                )
            ):
                continue
            urls.add(url)
    return next(iter(urls)) if len(urls) == 1 else None


async def receive(tg, target, start):
    messages = await tg.get_messages(target, min_id=start, limit=8)
    if any(
        m.out
        or m.sender_id != target.id
        or m.fwd_from
        or m.via_bot_id
        or getattr(m, "noforwards", False)
        or isinstance(m.media, types.MessageMediaInvoice)
        for m in messages
    ):
        raise ValueError("ambiguous")
    return messages


async def delivery(tg, target, row, save, consent):
    start = row.get("sent_id")
    if not start:
        log("no_start")
        raise ValueError("unbound")
    for delay in DELAYS:
        await asyncio.sleep(delay)
        messages = await receive(tg, target, start)
        if not messages:
            continue
        link = feed(messages)
        text = "\n".join(m.raw_text or "" for m in messages)
        reason = condition(text)
        if reason:
            log(
                "blocked_"
                + reason
                + " buttons=%d issued=%d"
                % (
                    sum(len(line) for m in messages for line in m.buttons or []),
                    bool(
                        link
                        or re.search(
                            "активирован|действует до|подписка активна|пробный период начался",
                            text,
                            re.I,
                        )
                    ),
                )
            )
            return
        if link:
            row["url"] = link
            await save()
            log("link_received")
            return
        if not consent():
            return
        if not row.get("clicked") and not row.get("read_key"):
            buttons = choices(messages)
            if len(buttons) == 1 and not re.search(
                r"активирован|подписка активна|пробный период начался|действует до",
                text,
                re.I,
            ):
                row["clicked"] = True
                await save()
                log("trial_requested")
                await buttons[0].click()
                continue
        if not row.get("read_key") and (
            row.get("clicked")
            or re.search(
                r"активирован|подписка активна|пробный период начался|действует до",
                text,
                re.I,
            )
        ):
            buttons = choices(messages, True)
            if len(buttons) == 1:
                row["read_key"] = True
                await save()
                log("key_requested")
                await buttons[0].click()
                continue
    log("no_link")
    if messages:
        log(
            "menu buttons=%d free=%d trial=%d web=%d"
            % (
                sum(len(line) for m in messages for line in m.buttons or []),
                bool(re.search(r"бесплат|free", text, re.I)),
                bool(re.search(r"пробн|trial|тестов", text, re.I)),
                any(
                    isinstance(b.button.type, types.InlineButtonTypeWebView)
                    for m in messages
                    for line in m.buttons or []
                    for b in line
                ),
            )
        )


async def acquire(name, owner, row, first, save):
    def consent():
        return allowed(name) and enrolled(owner)

    if not consent():
        raise ValueError("disabled")
    async with asyncio.timeout(18), secure.lock:
        tg = secure.client()
        try:
            await tg.connect()
            if not await tg.is_user_authorized():
                raise ValueError("session")
            target = await tg.get_entity("@" + name)
            uid = target.id
            if (
                not target.bot
                or (target.username or "").lower() != name
                or uid != row.get("uid", uid)
                or any(
                    getattr(target, k, False)
                    for k in ("scam", "restricted", "deleted", "fake")
                )
                or not bot_partner.separate(dict(username=name, uid=uid), personal=True)
            ):
                log("identity_unavailable")
                raise ValueError("identity")
            db = secure.remote
            if first:
                if (
                    await tg.get_messages(target, limit=1)
                    or not consent()
                    or await db.exists("radar:v6:claimed:" + str(uid))
                    or not await db.set(
                        "radar:personal:tg-inbox:" + str(uid), "1", nx=True
                    )
                    or not await db.set("radar:v6:claimed:" + str(uid), "1", nx=True)
                ):
                    log("existing")
                    raise ValueError("used")
                row["uid"] = uid
                await save()
                if not consent():
                    raise ValueError("disabled")
                start = await tg.send_message(
                    target, "/start", parse_mode=None, link_preview=False
                )
                row["sent_id"] = start.id
                await save()
                log("started")
            if row.get("uid") != uid:
                raise ValueError("binding")
            await delivery(tg, target, row, save, lambda: first and consent())
        except errors.FloodWaitError as err:
            await secure.backoff(err.seconds)
            log("backoff")
            raise
        finally:
            await tg.disconnect()


async def fetch(name, owner, row, first, save):
    try:
        if not row.get("url"):
            await acquire(name, owner, row, first, save)
        if not row.get("url") or not enrolled(owner) or not allowed(name):
            raise ValueError("missing")
        records, end, remaining = await subscription.download(row["url"], private=True)
        log("records=%d expiry=%d" % (len(records), bool(end)))
        if not records or not end or end > time.time() + 366 * 86400:
            raise ValueError("invalid_feed")
        return end, remaining, list(records.values())
    except Exception as exc:
        log("stopped " + type(exc).__name__)
        raise
