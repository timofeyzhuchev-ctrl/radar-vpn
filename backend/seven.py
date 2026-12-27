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
    if activate:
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
    if (
        not links(doc)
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
        from .telegram_source import delivery_type

        diagnosis.update(delivery_type(m) for m in inbox if not m.out)
        if "https://" in doc:
            diagnosis.add("link")
    return doc
