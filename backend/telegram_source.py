import os, asyncio, re, time, json, base64, hashlib
from cryptography.fernet import Fernet
from telethon import TelegramClient, errors, types, functions
from telethon.sessions import StringSession


from . import secure, trials, bot_formats
from .secure import box, client, lock

rules = {}


async def permission(tg, target, data=None):
    if data is None:
        data = (await tg(functions.users.GetFullUserRequest(target))).full_user
    info = getattr(data, "bot_info", None)
    text = (data.about or "") + "\n" + (getattr(info, "description", None) or "")
    # Never treat an installation-specific integration as a generic /start menu.
    if any(
        x.command in ("radar_trial", "radar_status")
        for x in getattr(info, "commands", None) or []
    ):
        return None
    direct = trials.policy(text)
    if direct or os.getenv("RADAR_PRIVATE_OFFERS") != "1":
        return direct
    commands = {x.command: x.description for x in getattr(info, "commands", None) or []}
    return trials.private_offer(
        text + "\n" + "\n".join(commands.values()), target.username or "", commands
    )


async def messages(src, activate=False, diagnosis=None):
    async with lock:
        if time.time() < secure.cooldown:
            raise ValueError("telegram_backoff")
        tg = client()
        try:
            await tg.connect()
            if not await tg.is_user_authorized():
                raise ValueError("telegram_login")
            secure.checked = int(time.time())
            secure.current = "online"
            kind, name = src.split(":")
            target = await tg.get_entity("@" + name)
            if getattr(target, "scam", False) or getattr(target, "fake", False):
                raise ValueError("telegram_entity")
            received = []
            if kind == "bot":
                if not getattr(target, "bot", False):
                    raise ValueError("telegram_bot")
                config = rules.get(src, {})
                if not config.get("auto"):
                    return ""
                if secure.remote is not None and await secure.remote.exists(
                    "radar:personal:tg-inbox:" + str(target.id)
                ):
                    raise ValueError("individual_inbox")
                if config.get("adapter") == "seven" and src == "bot:sevenvpn_bot":
                    from .seven import receive

                    return await receive(tg, target, activate, diagnosis)
                if config.get("provider"):
                    if (
                        target.id != config["provider"]
                        or await permission(tg, target) != config["command"]
                    ):
                        raise ValueError("permission")
                pinned = trials.state.get("used", {}).get(src.casefold())
                if pinned and target.id != pinned:
                    raise ValueError("telegram_entity")
                if (
                    activate
                    and config.get("auto")
                    and trials.eligible(src)
                    and not await tg.get_messages(target, limit=1)
                ):
                    command = config.get("command", "/start")
                    if command not in bot_formats.COMMANDS:
                        raise ValueError("command")
                    if not await trials.reserve(src, target.id):
                        return ""
                    await secure.save("claimed:" + str(target.id), int(time.time()))
                    if (
                        not trials.state.get("enabled")
                        or rules.get(src) != config
                        or trials.state.get("source") != src
                    ):
                        return ""
                    await tg.send_message(target, command)
                    await asyncio.sleep(3)
                    if command == "/start":
                        inbox = await tg.get_messages(target, limit=3)
                        if not any(not m.out for m in inbox):
                            await asyncio.sleep(4)
                            inbox = await tg.get_messages(target, limit=3)
                        from .handoff import follow_trial

                        if safe_inbox(inbox):
                            if await follow_trial(tg, target, src, config, inbox):
                                await asyncio.sleep(3)
                            else:
                                choices = [m for m in inbox if menu_actions(m, config)]
                                if len(choices) == 1:
                                    await accept_menu(
                                        choices[0], src, config, received=received
                                    )
                    if not received:
                        await open_access(tg, target, src, config, received)
                elif (
                    activate
                    and pinned == target.id
                    and config.get("command") == "/start"
                    and trials.state.get("menu_recovery")
                    and trials.state.get("source") == src
                ):
                    history = await tg.get_messages(target, limit=3)
                    if len(history) == 2:
                        answer, request = history
                        if (
                            request.out
                            and request.raw_text == "/start"
                            and not answer.out
                            and not answer.edit_date
                            and request.date.timestamp() >= trials.state["since"] - 5
                            and request.id < answer.id
                        ):
                            await accept_menu(answer, src, config, recover=True)
                if not pinned and trials.state.get("source") != src:
                    return ""
            elif not isinstance(target, types.Channel) or not target.broadcast:
                raise ValueError("channel")
            doc = await collect(tg, target, diagnosis)
            return (
                bot_formats.Delivery([*getattr(doc, "parts", (doc,)), *received])
                if received
                else doc
            )
        except errors.FloodWaitError as e:
            await secure.backoff(e.seconds)
            raise ValueError("telegram_rate")
        finally:
            await tg.disconnect()


def extract(raw, mime):
    if len(raw) > 1048576:
        return ""
    if mime in ("image/jpeg", "image/png", "image/webp"):
        from PIL import Image
        import io, zxingcpp

        with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as img:
            if img.width * img.height > 4000000:
                return ""
            result = zxingcpp.read_barcode(
                img.convert("L"), formats=zxingcpp.BarcodeFormat.QRCode
            )
            return result.text if result else ""
    return raw.decode("utf-8-sig")


def safe_inbox(inbox):
    # Never consume another offer when the same reply batch contains a delivery or a gate.
    for m in inbox:
        if m.out:
            continue
        if getattr(m, "via_bot_id", None) or getattr(m, "fwd_from", None):
            return False
        body = m.raw_text or ""
        if (
            bot_formats.RISK.search(body)
            or "://" in body
            or (
                getattr(m, "file", None)
                and (
                    len([item for item in inbox if not item.out]) != 1
                    or not isinstance(m.media, types.MessageMediaPhoto)
                )
            )
            or re.search(
                "issued|already|выдан|активирован|действует|осталось|получен",
                body,
                re.I,
            )
            or any(
                isinstance(e, types.MessageEntityTextUrl)
                for e in getattr(m, "entities", None) or []
            )
        ):
            return False
        for row in m.buttons or []:
            for b in row:
                k = b.button.type
                if isinstance(k, types.InlineButtonTypeCopy):
                    return False
                if isinstance(k, types.InlineButtonTypeUrl) and button_payload(
                    b, set()
                ):
                    return False
    return True


async def collect(tg, target, diagnosis=None):
    parts = []
    files = 0
    resolved = False
    for m in await tg.get_messages(target, limit=20):
        if diagnosis is not None:
            if m.out or getattr(m, "via_bot_id", None) or getattr(m, "fwd_from", None):
                continue
            diagnosis.add(delivery_type(m))
            if bot_formats.RISK.search(m.raw_text or ""):
                continue
        if m.out or re.search(
            r"оплат|купить|(?<!бес)платная|тариф|руб|прайс|price|payment|\bличн|персональн|private|personal|captcha|капч|[₽$€]",
            m.raw_text or "",
            re.I,
        ):
            continue
        parts.append(m.raw_text or "")
        if diagnosis is not None:
            for token in (m.raw_text or "").split()[:128]:
                if "://" in token and not token.startswith(bot_formats.SCHEMES):
                    parts.append(bot_formats.unwrap(token))
            for row in getattr(m, "buttons", None) or []:
                for b in row:
                    kind = getattr(getattr(b, "button", None), "type", None)
                    if isinstance(kind, types.InlineButtonTypeCopy):
                        if not bot_formats.RISK.search(b.text):
                            parts.append(bot_formats.unwrap(kind.copy_text))
                    if isinstance(
                        kind, types.InlineButtonTypeUrl
                    ) and kind.url.startswith(
                        (
                            "https://t.me/",
                            "https://telegram.me/",
                            "https://telegram.dog/",
                        )
                    ):
                        from .handoff import recipient

                        if not resolved and getattr(target, "username", None):
                            resolved = True
                            diagnosis.add(
                                "handoff_" + await recipient(tg, kind.url, target)
                            )
                    parts.extend(button_payload(b, diagnosis))
        parts.extend(
            bot_formats.unwrap(e.url) if diagnosis is not None else e.url
            for e in (m.entities or [])
            if isinstance(e, types.MessageEntityTextUrl)
        )
        if not m.file or not m.file.size or m.file.size > 1048576 or files >= 2:
            continue
        mime = m.file.mime_type or ""
        if mime not in (
            "image/jpeg",
            "image/png",
            "image/webp",
            "text/plain",
            "application/json",
            "application/yaml",
            "text/yaml",
            "application/octet-stream",
            "application/x-openvpn-profile",
            "application/x-openvpn",
        ):
            continue
        files += 1
        try:
            raw = await m.download_media(file=bytes)
            decoded = await asyncio.to_thread(extract, raw, mime)
            parts.append(decoded)
            if diagnosis is not None and not decoded.startswith(bot_formats.SCHEMES):
                parts.append(bot_formats.unwrap(decoded))
        except errors.FloodWaitError:
            raise
        except Exception:
            continue
    return (
        bot_formats.Delivery(parts)
        if diagnosis is not None
        else "\n".join(filter(None, parts))
    )


if __name__ == "__main__":
    from getpass import getpass
    from pathlib import Path

    async def login():
        api = int(input("API ID: "))
        h = getpass("API Hash: ")
        phone = getpass("Телефон: ")
        tg = TelegramClient(StringSession(), api, h)
        await tg.connect()
        try:
            code = await tg.send_code_request(phone)
            try:
                await tg.sign_in(
                    phone,
                    getpass("Код Telegram: "),
                    phone_code_hash=code.phone_code_hash,
                )
            except errors.SessionPasswordNeededError:
                await tg.sign_in(password=getpass("Облачный пароль: "))
            if not os.getenv("DATA_SECRET"):
                os.environ["DATA_SECRET"] = getpass("DATA_SECRET из Render: ")
            with open(
                os.open("telegram.env", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                "w",
            ) as f:
                f.write(
                    "TG_SESSION="
                    + box()
                    .encrypt(json.dumps([api, h, tg.session.save()]).encode())
                    .decode()
                )
        finally:
            await tg.disconnect()

    asyncio.run(login())


def delivery_type(m):
    text = (
        (m.raw_text or "")
        + " "
        + " ".join(
            str(b.text) for row in getattr(m, "buttons", None) or [] for b in row
        )
    )
    if re.search("captcha|капч|не робот|проверка на робота", text, re.I):
        return "captcha"
    if re.search("подпиш|подписаться на канал|join channel|subscribe to", text, re.I):
        return "membership"
    if re.search("подтверд|авториз|verify|login|agree|соглас", text, re.I):
        return "consent"
    if re.search("оплат|купить|тариф|рубл|payment|checkout|[₽$€]", text, re.I):
        return "payment"
    if re.search("https://", text, re.I):
        return "link"
    if getattr(m, "file", None) and not isinstance(
        getattr(m, "media", None), types.MessageMediaPhoto
    ):
        return "attachment"
    if getattr(m, "buttons", None):
        if re.search("бесплат|пробн|тестов|trial|free", text, re.I):
            return "menu_trial"
        if any(
            isinstance(
                b.button.type,
                (types.InlineButtonTypeWebView, types.InlineButtonTypeUrl),
            )
            for row in m.buttons
            for b in row
        ):
            return "menu_web"
        return "menu_other"
    return "text"


LEGACY_LABEL = r"(?:бесплатная пробная подписка|попробовать бесплатно|пробный доступ|получить бесплатный доступ|бесплатный пробный период|free trial|получить пробный период|взять пробную подписку|пробный период|бесплатный тест|get free trial)"
TRIAL_LABEL = re.compile(
    r"(?:получить |активировать |взять |начать |запустить |включить )?(?:бесплатн(?:ая|ый|ое|ую|о) )?(?:пробн(?:ая|ый|ую|ое)|тестов(?:ая|ый|ую|ое)) (?:доступ|период|подписк[ау]|подключение)(?: на \d{1,2} (?:день|дня|дней|суток|часа|часов))?(?: бесплатно)?|(?:получить |начать |активировать )?(?:бесплатный тест|бесплатный vpn|тест бесплатно|попробовать бесплатно|тестовый период бесплатно)|(?:activate |start |get |claim )?(?:a )?free (?:vpn )?trial(?: for \d{1,2} days?)?"
)


def menu_actions(m, config, recover=False):
    if m.out or getattr(m, "via_bot_id", None) or getattr(m, "fwd_from", None):
        return []
    if m.media and not isinstance(m.media, types.MessageMediaPhoto):
        return []
    body = m.raw_text or ""
    if bot_formats.RISK.search(body):
        return []
    if re.search(
        r"подпиш|приглас|покуп|renew|subscribe|join|оплат|купить|captcha|капч|авториз|подтверд|согласи|checkout|payment|invoice|карт[ауы]|card|тариф|[₽$€]|://|уже|выдан|активирован|подключён|подключен|получен|действует|already|issued|activated|active until|осталось|баланс|продли|личн|только|запрещ",
        body,
        re.I,
    ):
        return []
    if any(
        isinstance(e, types.MessageEntityTextUrl)
        for e in getattr(m, "entities", None) or []
    ):
        return []
    actions = []
    for row in m.buttons or []:
        for b in row:
            if bot_formats.RISK.search(b.text):
                continue
            import unicodedata

            normalized = unicodedata.normalize("NFKC", b.text).casefold()
            if bot_formats.RISK.search(normalized) or any(
                unicodedata.category(ch) == "Cf" and ch != "\u200d" for ch in normalized
            ):
                continue
            label = re.sub(r"^[^\w]+|[^\w]+$", "", normalized)
            kind = b.button.type
            if not (
                isinstance(kind, types.ButtonTypeDefault)
                or isinstance(kind, types.InlineButtonTypeCallback)
                and not kind.requires_password
            ):
                continue
            if (
                config.get("button")
                and b.text.strip().casefold() != config["button"].strip().casefold()
            ):
                continue
            if re.fullmatch(LEGACY_LABEL, label):
                if recover and not m.media:
                    return []
            elif not (
                TRIAL_LABEL.fullmatch(" ".join(label.split()))
                or bot_formats.LABEL.fullmatch(" ".join(label.split()))
            ):
                continue
            payload = getattr(kind, "data", b"") or b""
            if bot_formats.RISK.search(
                payload.decode("utf-8", "ignore").replace("_", " ")
            ):
                continue
            if re.search(
                rb"paid|payment|checkout|invoice|purchase|buy|renew|deposit|confirm|subscribe|join|captcha",
                payload,
                re.I,
            ):
                continue
            actions.append(b)
    return actions


async def accept_menu(m, src, config, recover=False, received=None):
    actions = menu_actions(m, config, recover)
    if len(actions) != 1:
        return False
    if recover:
        if not re.search(
            "бесплат|free", actions[0].text + " " + (m.raw_text or ""), re.I
        ):
            return False
        if m.media and await asyncio.to_thread(
            extract, await safe_photo(m), "image/jpeg"
        ):
            return False
    else:
        if m.media:
            photo = await safe_photo(m)
            if not photo or await asyncio.to_thread(extract, photo, "image/jpeg"):
                return False
    async with trials.guard:
        s = trials.state
        if (
            not s.get("enabled")
            or rules.get(src) != config
            or s.get("source") != src
            or s["phase"] != "checking"
            or s.get("clicked")
            or s.get("nodes")
            or s.get("link")
            or trials.expired(s)
        ):
            return False
        await trials.commit(dict(s, clicked=True))
    response = await actions[0].click()
    # A callback may show a transient alert instead of a new chat message.
    note = getattr(response, "message", None)
    if (
        received is not None
        and isinstance(note, str)
        and len(note) <= 8192
        and not re.search(
            r"оплат|купить|тариф|captcha|капч|checkout|payment|invoice|[₽$€]",
            note,
            re.I,
        )
    ):
        received.append(note)
    await asyncio.sleep(3)
    return True


async def safe_photo(m):
    if not m.file or not m.file.size or m.file.size > 1048576:
        raise ValueError("menu_image")
    return await m.download_media(file=bytes)


def button_payload(button, diagnosis):
    """Extract data only. Network access remains subject to trial_links."""
    from urllib.parse import urlsplit, parse_qs, unquote

    kind = getattr(getattr(button, "button", None), "type", None)
    if not isinstance(kind, types.InlineButtonTypeUrl):
        return []
    url = kind.url
    if not isinstance(url, str) or len(url) > 8192:
        return []
    if re.search(
        r"buy|payment|checkout|invoice|subscribe|captcha|оплат|купить|картой|авториз|подтверд|[₽$€]",
        button.text + " " + unquote(url),
        re.I,
    ):
        return []
    if not url.startswith("https://"):
        value = bot_formats.unwrap(url)
        if value:
            diagnosis.add("embedded")
            return [value]
        return []
    try:
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username
            or u.password
            or u.port not in (443, None)
        ):
            return []
        if u.hostname in ("t.me", "telegram.me", "telegram.dog"):
            diagnosis.add("telegram_app" if "startapp" in u.query else "telegram_link")
            return []
        if not re.search(
            "подключ|получить ключ|конфигурац|ссылка на подписку|subscription link|connect|import|vpn|настроить",
            button.text,
            re.I,
        ):
            return []
        params = parse_qs(u.query, max_num_fields=16)
        candidates = []
        for k in ("config", "url", "sub", "subscription", "link"):
            if len(params.get(k, [])) == 1:
                candidates.append(params[k][0])
        if u.fragment:
            candidates.append(unquote(u.fragment))
        result = [
            s
            for s in map(bot_formats.unwrap, candidates)
            if s.startswith(
                (
                    "https://",
                    "vless://",
                    "ss://",
                    "vmess://",
                    "trojan://",
                    "hy2://",
                    "hysteria2://",
                )
            )
            and not re.search(r"\s", s)
        ]
        if len(set(result)) == 1:
            diagnosis.add("embedded")
            return result[:1]
        diagnosis.add("provider_url")
        return [url] if not result else []
    except ValueError:
        return []


async def open_access(tg, target, src, config, received):
    """Read a single explicitly issued access card. Never retry this after a restart."""
    inbox = await tg.get_messages(target, limit=4)
    answers = [m for m in inbox if not m.out]
    if not answers:
        return False
    for m in answers:
        body = m.raw_text or ""
        if (
            getattr(m, "via_bot_id", None)
            or getattr(m, "fwd_from", None)
            or getattr(m, "file", None)
            or bot_formats.RISK.search(body)
            or "://" in body
            or getattr(m, "entities", None)
            and any(isinstance(e, types.MessageEntityTextUrl) for e in m.entities)
            or any(
                isinstance(b.button.type, types.InlineButtonTypeCopy)
                for row in m.buttons or []
                for b in row
            )
        ):
            return False
    latest = answers[0]
    if not re.search(
        r"(?i)(?:доступ|тест|подписка|период)\s+(?:выдан[а]?|активирован[а]?|актив(?:ен|на))\b|(?:trial|subscription|access) (?:is )?(?:issued|active|activated)\b",
        latest.raw_text or "",
    ):
        return False
    choices = []
    for row in latest.buttons or []:
        for b in row:
            kind = b.button.type
            if (
                not isinstance(kind, types.InlineButtonTypeCallback)
                or kind.requires_password
            ):
                continue
            if bot_formats.RISK.search(b.text):
                continue
            label = re.sub(r"^[^\w]+|[^\w]+$", "", b.text.casefold())
            if label in {
                "моя подписка",
                "мой ключ",
                "показать ключ",
                "мои ключи",
                "мои конфигурации",
                "моя конфигурация",
                "show key",
                "my subscription",
                "my keys",
                "show config",
            } and re.fullmatch(
                rb"(?i)(?:my|show|view|get)?[_:-]?(?:subscription|access|keys?|configs?|profile|sub)",
                kind.data or b"",
            ):
                choices.append(b)
    if len(choices) != 1:
        return False
    async with trials.guard:
        state = trials.state
        if (
            not state.get("enabled")
            or state.get("source") != src
            or state["phase"] != "checking"
            or state.get("opened")
            or state.get("link")
            or state.get("nodes")
            or trials.expired(state)
            or state.get("used", {}).get(src.casefold()) != target.id
            or rules.get(src) != config
        ):
            return False
        await trials.commit(dict(state, opened=True))
    reply = await choices[0].click()
    note = getattr(reply, "message", None)
    if (
        isinstance(note, str)
        and len(note) <= 8192
        and not bot_formats.RISK.search(note)
    ):
        received.append(bot_formats.unwrap(note) or note)
    await asyncio.sleep(2)
    return True
