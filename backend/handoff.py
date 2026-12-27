"""Telegram handoffs. Never log URLs or infer permission from referral parameters."""

import re
from urllib.parse import urlsplit, parse_qsl


def classify(url, username):
    try:
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or u.netloc not in ("t.me", "telegram.me", "telegram.dog")
            or u.fragment
            or len(url) > 1024
        ):
            return "restricted"
        path = u.path.strip("/")
        if re.fullmatch(r"[A-Za-z0-9_]{4,32}/[0-9]+", path):
            return "post"
        if not re.fullmatch(r"[A-Za-z0-9_]{4,32}", path):
            return "special"
        args = parse_qsl(u.query, keep_blank_values=True, max_num_fields=4)
        if any(k == "startapp" for k, v in args):
            return "app"
        same = path.casefold() == (username or "").casefold()
        if not args:
            return "same_home" if same else "other_home"
        if len(args) != 1 or args[0][0] != "start":
            return "special"
        payload = args[0][1]
        if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", payload):
            return "restricted"
        category = "opaque"
        if payload in (
            "trial",
            "free_trial",
            "get_free",
            "free",
            "test",
            "activate_trial",
        ):
            category = "trial"
        elif re.search("ref|invite|promo|partner", payload, re.I):
            category = "referral"
        elif re.search("payment|buy|pay|captcha|verify|login|order", payload, re.I):
            return "restricted"
        return ("same_" if same else "other_") + category
    except ValueError:
        return "restricted"


async def recipient(client, url, target):
    from telethon import errors

    kind = classify(url, target.username)
    if kind not in ("same_trial", "other_trial", "same_opaque", "other_opaque"):
        return kind
    try:
        entity = await client.get_entity("@" + urlsplit(url).path.strip("/"))
        if (
            not getattr(entity, "bot", False)
            or getattr(entity, "scam", False)
            or getattr(entity, "fake", False)
        ):
            return "restricted"
        if entity.id == target.id:
            return "same_" + kind.split("_")[1]
        from .telegram_source import permission

        if not await permission(client, entity):
            return "unverified"
        return "other_" + kind.split("_")[1]
    except errors.FloodWaitError:
        raise
    except Exception:
        return "unresolved"


async def follow_trial(client, target, src, config, inbox):
    """Single explicit free action, only on a fresh /start from the pinned bot."""
    from . import trials
    from .telegram_source import rules, permission
    from telethon import types

    messages = [m for m in inbox if not m.out]
    if (
        len(messages) != 1
        or config.get("provider") != target.id
        or config.get("button")
    ):
        return False
    m = messages[0]
    if (
        m.media
        or getattr(m, "fwd_from", None)
        or getattr(m, "via_bot_id", None)
        or re.search(
            r"://|капч|оплат|купить|тариф|подпиш|подтверд|карт[ау]|уже|активирован|получен|запрещ|captcha|payment|checkout|already|subscribe|confirm|[₽$€]",
            m.raw_text or "",
            re.I,
        )
    ):
        return False
    buttons = [b for row in m.buttons or [] for b in row]
    if len(buttons) != 1:
        return False
    b = buttons[0]
    if not isinstance(b.button.type, types.InlineButtonTypeUrl):
        return False
    if not re.fullmatch(
        r"(?:получить |начать |активировать )?бесплатн(?:ый|ую) (?:пробный доступ|тест|пробную подписку|пробный период)|(?:get |start )?free trial",
        re.sub(r"^[^\w]+|[^\w]+$", "", b.text.casefold()),
    ):
        return False
    url = b.button.type.url
    if (
        await recipient(client, url, target) != "same_trial"
        or await permission(client, target) != "/start"
    ):
        return False
    payload = parse_qsl(urlsplit(url).query)[0][1]
    async with trials.guard:
        s = trials.state
        if (
            s["phase"] != "checking"
            or not s.get("enabled")
            or s.get("source") != src
            or s.get("clicked")
            or s.get("nodes")
            or s.get("link")
            or trials.expired(s)
            or s.get("used", {}).get(src.casefold()) != target.id
            or rules.get(src) != config
        ):
            return False
        await trials.commit(dict(s, clicked=True))
    await client.send_message(target, "/start " + payload, parse_mode=None)
    return True
