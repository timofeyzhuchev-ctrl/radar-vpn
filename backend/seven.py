"""Individual access adapter for https://7vpn.io/happ-key/ . No public feed."""

import asyncio, os, re, time
from urllib.parse import urlsplit, unquote
from telethon import types, functions, errors
from . import trials, secure

SOURCE = "bot:sevenvpn_bot"


async def schedule(ticket, sources, rules, persist):
    if (
        not re.fullmatch(r"\d{10}-[a-f0-9]{24}", ticket)
        or not 0 < int(ticket[:10]) - time.time() <= 1200
        or not secure.remote
        or not secure.shared
        or not secure.session
        or os.getenv("RADAR_PRIVATE_OFFERS") != "1"
    ):
        return False
    async with trials.guard:
        s = trials.state
        if (
            s["phase"] != "paused"
            or s.get("reason") != "handoff_unverified"
            or not s.get("enabled")
            or not s.get("operator")
            or s.get("clicked")
            or s.get("nodes")
            or s.get("link")
            or SOURCE in s.get("used", {})
            or SOURCE in rules
            or SOURCE in sources
        ):
            return False
        if not await secure.remote.set(
            "radar:v6:once:" + trials.digest(ticket), 1, nx=True, ex=1800
        ):
            return False
        from .discovery import blocked

        if SOURCE in {x.casefold() for x in blocked}:
            return False
        rules[SOURCE] = dict(auto=True, command="/start", adapter="seven")
        sources.append(SOURCE)
        await persist()
        new = dict(
            phase="seeking",
            generation=s["generation"] + 1,
            enabled=True,
            operator=True,
            only=SOURCE,
            since=int(time.time()),
            used=s["used"],
            country=s.get("country", ""),
        )
        if s.get("owner"):
            new["owner"] = s["owner"]
        await trials.commit(new)
        return True


def links(doc):
    result = []
    for url in re.findall(r'https://[^\s<>"\x27]+', doc):
        try:
            u = urlsplit(url)
            if (
                re.fullmatch(r"(?:[a-z0-9-]+\.)*7vpn\.io", u.netloc)
                and not u.fragment
                and not u.query
                and re.fullmatch(
                    r"/(?:[A-Za-z0-9_-]+/){0,3}[a-zA-Z0-9_=-]{12,256}/?", u.path
                )
                and not re.search(
                    "payment|checkout|buy|auth|login|invite|referral", u.path, re.I
                )
            ):
                result.append(url)
        except ValueError:
            pass
    return list(dict.fromkeys(result))


def payload(inbox):
    parts = []
    for m in inbox:
        if m.out or getattr(m, "fwd_from", None):
            continue
        parts.append(m.raw_text or "")
        for e in m.entities or []:
            if isinstance(e, types.MessageEntityTextUrl):
                parts.append(e.url)
        for row in m.buttons or []:
            for button in row:
                kind = button.button.type
                if isinstance(kind, types.InlineButtonTypeCopy):
                    parts.append(kind.copy_text)
                if isinstance(kind, types.InlineButtonTypeUrl) and re.search(
                    "happ|ключ|подключ|ссылк", button.text, re.I
                ):
                    parts.append(unquote(kind.url))
    return "\n".join(parts)


async def receive(tg, target, activate, diagnosis):
    if target.username.casefold() != "sevenvpn_bot":
        raise ValueError("identity")
    state = trials.state
    continuation = activate == "membership"
    if activate and not continuation:
        if not trials.eligible(SOURCE) or state.get("only") != SOURCE:
            raise ValueError("not_requested")
        data = (await tg(functions.users.GetFullUserRequest(target))).full_user
        desc = (
            (data.about or "")
            + " "
            + (getattr(data.bot_info, "description", None) or "")
        )
        if re.search(
            "captcha|капч|запрещ|автопродл|обязательн.*карт|отменён|отменен|больше не доступ",
            desc,
            re.I,
        ):
            raise ValueError("conditions")
        if await tg.get_messages(target, limit=1):
            raise ValueError("prior_contact")
        if not await trials.reserve(SOURCE, target.id):
            raise ValueError("already_reserved")
        if not trials.state.get("enabled"):
            return ""
        await tg.send_message(target, "/start", parse_mode=None)
        await asyncio.sleep(5)
    if (
        trials.state.get("used", {}).get(SOURCE) != target.id
        or trials.state.get("source") != SOURCE
    ):
        raise ValueError("identity")
    inbox = await tg.get_messages(target, limit=10)
    doc = payload(inbox)
    if continuation and not copied(inbox) and not links(doc) and "vless://" not in doc:
        await membership(tg, inbox)
        inbox = await tg.get_messages(target, limit=10)
        doc = payload(inbox)
    if (
        not links(doc)
        and not copied(inbox)
        and activate
        and not re.search(
            "captcha|капч|подтверд|авториз|подпиш|согласи|vless://", doc, re.I
        )
    ):
        options = [
            b
            for m in inbox
            if not m.out and not m.fwd_from
            for row in m.buttons or []
            for b in row
            if re.sub(r"^[^\w]+|[^\w]+$", "", b.text.casefold())
            in ("мой доступ", "моя подписка")
            and (
                isinstance(b.button.type, types.ButtonTypeDefault)
                or isinstance(b.button.type, types.InlineButtonTypeCallback)
                and not b.button.type.requires_password
            )
        ]
        if len(options) == 1 and trials.state.get("enabled"):
            await options[0].click()
            await asyncio.sleep(3)
            inbox = await tg.get_messages(target, limit=10)
            doc = payload(inbox)
    if diagnosis is not None:
        describe(inbox)
        from .telegram_source import delivery_type

        diagnosis.update(delivery_type(m) for m in inbox if not m.out)
        if "https://" in doc:
            diagnosis.add("link")
    result = Delivery(doc)
    result.feed = copied(inbox)
    return result


def gate(inbox):
    names = set()
    checks = []
    for m in inbox:
        if m.out or getattr(m, "fwd_from", None):
            continue
        text = m.raw_text or ""
        if re.search(
            "captcha|капч|оплат|платн.{0,3} канал|покуп|карт[ау]|тариф|подтвердить личность|авториз|пригласи|[₽$€]",
            text.replace("бесплатн", ""),
            re.I,
        ):
            return None
        if not re.search("подпиш|подписаться|подписк.{1,3} на канал", text, re.I):
            continue
        for url in [
            text,
            *[
                e.url
                for e in m.entities or []
                if isinstance(e, types.MessageEntityTextUrl)
            ],
        ]:
            names.update(
                re.findall(r"(?:https://t\.me/|(?<!\w)@)([a-zA-Z0-9_]{4,32})\b", url)
            )
        for row in m.buttons or []:
            for b in row:
                kind = b.button.type
                if isinstance(kind, types.InlineButtonTypeUrl):
                    hit = re.fullmatch(
                        r"https://t\.me/([a-zA-Z0-9_]{4,32})/?", kind.url
                    )
                    if hit:
                        names.add(hit[1])
                if (
                    isinstance(kind, types.InlineButtonTypeCallback)
                    and not kind.requires_password
                    and re.fullmatch(
                        r"проверить(?: подписку| подписки)?|я подписался|подписался|проверка подписки",
                        re.sub(r"^[^\w]+|[^\w]+$", "", b.text.casefold()),
                    )
                    and not re.search(
                        b"pay|buy|invoice|renew|checkout", kind.data, re.I
                    )
                ):
                    checks.append(b)
    names = {n.lower() for n in names if n.lower() != "sevenvpn_bot"}
    if len(names) == 1 and len(checks) == 1:
        return names.pop(), checks[0]


async def continue_once():
    ticket = os.environ.pop("RADAR_CONTINUE_ACCESS", "")
    if (
        not re.fullmatch(r"[0-9]{10}", ticket)
        or not 0 < int(ticket) - time.time() < 1000
    ):
        return False
    async with trials.guard:
        s = trials.state
        if (
            s.get("source") != SOURCE
            or s["phase"] != "paused"
            or not s.get("enabled")
            or s.get("nodes")
            or s.get("link")
            or trials.expired(s)
            or s.get("gate_request") == ticket
        ):
            return False
        await trials.commit(dict(s, phase="checking", gate_request=ticket))
        return True


async def membership(tg, inbox):
    from logging import warning

    action = gate(inbox)
    if not action:
        warning("radar trial_gate_unknown")
        return
    name, button = action
    channel = await tg.get_entity("@" + name)
    if not (
        isinstance(channel, types.Channel)
        and channel.broadcast
        and not channel.scam
        and not channel.fake
        and (channel.username or "").lower() == name
        and re.search(r"7\s*vpn|sevenvpn", channel.title, re.I)
    ):
        warning("radar trial_gate_unverified")
        return
    more = (await tg(functions.channels.GetFullChannelRequest(channel))).full_chat
    if not re.search(
        r"@sevenvpn_bot\b|t\.me/sevenvpn_bot\b|https://7vpn\.io(?:/|\s|$)",
        more.about or "",
        re.I,
    ):
        warning("radar trial_gate_unlinked")
        return
    async with trials.guard:
        s = trials.state
        if (
            s.get("source") != SOURCE
            or not s.get("enabled")
            or s.get("membership")
            or s["phase"] != "checking"
        ):
            return
        await trials.commit(dict(s, membership=channel.id))
    if channel.left:
        await tg(functions.channels.JoinChannelRequest(channel))
        warning("radar trial_gate_joined")
    await button.click()
    warning("radar trial_gate_checked")
    await asyncio.sleep(4)


def describe(inbox):
    from logging import warning

    for m in inbox[:4]:
        if m.out:
            continue
        for row in (m.buttons or [])[:6]:
            for b in row[:3]:
                tags = [
                    x
                    for x in (
                        "канал",
                        "подпис",
                        "провер",
                        "доступ",
                        "получ",
                        "тест",
                        "копир",
                        "проб",
                        "бесплат",
                        "дней",
                        "подключ",
                        "далее",
                        "vpn",
                        "подар",
                        "продолж",
                        "ключ",
                        "ссыл",
                        "тариф",
                        "клиент",
                        "меню",
                        "забрать",
                        "готов",
                        "я ",
                        "устройств",
                    )
                    if x in b.text.casefold()
                ]
                warning(
                    "radar trial_seven_%s_%s",
                    type(b.button.type).__name__,
                    "_".join(tags).replace(" ", "") or "other",
                )


def valid_feed(url):
    try:
        u = urlsplit(url)
        return bool(
            len(url) <= 2048
            and u.scheme == "https"
            and u.hostname == u.netloc
            and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,24}", u.netloc)
            and not u.fragment
            and len(u.path + u.query) >= 12
            and not re.search(
                r"\.\.|[\s\\]|checkout|payment|invoice|login|purchase|/buy/",
                unquote(url),
                re.I,
            )
        )
    except ValueError:
        return False


class Delivery(str):
    feed = None


def copied(inbox):
    for m in inbox:
        if m.out or getattr(m, "fwd_from", None) or getattr(m, "via_bot_id", None):
            continue
        for row in m.buttons or []:
            for b in row:
                kind = b.button.type
                if isinstance(kind, types.InlineButtonTypeCopy) and re.search(
                    "скопировать ссылку|копировать ссылку|copy link", b.text, re.I
                ):
                    url = kind.copy_text.strip()
                    if valid_feed(url):
                        return url
    return None


async def pinned(url):
    from .protocols import resolve
    import httpx

    if not valid_feed(url):
        raise ValueError("invalid_feed")
    host = urlsplit(url).hostname
    ip = await resolve(host)
    return httpx.URL(url).copy_with(host=ip), dict(
        headers={
            "Host": host,
            "User-Agent": "RadarVPN/6.1.13",
            "Accept": "text/plain, application/json, */*",
        },
        extensions={"sni_hostname": host},
    )
