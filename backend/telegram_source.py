import os, asyncio, re, time, json, base64, hashlib
from cryptography.fernet import Fernet
from telethon import TelegramClient, errors, types, functions
from telethon.sessions import StringSession


from . import secure, trials
from .secure import box, client, lock

rules = {}


async def permission(tg, target):
    data = (await tg(functions.users.GetFullUserRequest(target))).full_user
    info = getattr(data, "bot_info", None)
    text = (data.about or "") + "\n" + (getattr(info, "description", None) or "")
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
            if kind == "bot":
                if not getattr(target, "bot", False):
                    raise ValueError("telegram_bot")
                config = rules.get(src, {})
                if not config.get("auto"):
                    return ""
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
                    if command not in (
                        "/start",
                        "/free",
                        "/trial",
                        "/get_free",
                        "/free_trial",
                    ):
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
                    for m in await tg.get_messages(target, limit=2):
                        if m.out or re.search(
                            r"подпиш|приглас|покуп|renew|subscribe|join|оплат|купить|captcha|капч|авториз|подтверд|checkout|payment|invoice|карта|card|тариф|[₽$€]",
                            m.raw_text or "",
                            re.I,
                        ):
                            continue
                        # A direct trial command or a delivered config already completes the request.
                        if (
                            command != "/start"
                            or "://" in (m.raw_text or "")
                            or m.media
                        ):
                            continue
                        for row in m.buttons or []:
                            for b in row:
                                if (
                                    re.fullmatch(
                                        r"(?:бесплатная пробная подписка|попробовать бесплатно|пробный доступ|получить бесплатный доступ|бесплатный пробный период|free trial|получить пробный период|взять пробную подписку|пробный период|бесплатный тест|get free trial)",
                                        re.sub(r"^[^\w]+|[^\w]+$", "", b.text.lower()),
                                    )
                                    and (
                                        not config.get("button")
                                        or b.text.strip().casefold()
                                        == config["button"].strip().casefold()
                                    )
                                    and (
                                        isinstance(
                                            b.button.type, types.ButtonTypeDefault
                                        )
                                        or isinstance(
                                            b.button.type,
                                            types.InlineButtonTypeCallback,
                                        )
                                        and not b.button.type.requires_password
                                    )
                                ):
                                    if (
                                        not trials.state.get("enabled")
                                        or rules.get(src) != config
                                        or trials.state.get("source") != src
                                    ):
                                        return ""
                                    await b.click()
                                    await asyncio.sleep(3)
                                    return await collect(tg, target, diagnosis)
                if not pinned and trials.state.get("source") != src:
                    return ""
            elif not isinstance(target, types.Channel) or not target.broadcast:
                raise ValueError("channel")
            return await collect(tg, target, diagnosis)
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


async def collect(tg, target, diagnosis=None):
    parts = []
    files = 0
    for m in await tg.get_messages(target, limit=20):
        if not m.out and diagnosis is not None:
            diagnosis.add(delivery_type(m))
        if m.out or re.search(
            r"оплат|купить|(?<!бес)платная|тариф|руб|прайс|price|payment|\bличн|персональн|private|personal|captcha|капч|[₽$€]",
            m.raw_text or "",
            re.I,
        ):
            continue
        parts.append(m.raw_text or "")
        if diagnosis is not None:
            for row in getattr(m, "buttons", None) or []:
                for b in row:
                    url = getattr(b, "url", None)
                    if (
                        isinstance(url, str)
                        and url.startswith("https://")
                        and re.fullmatch(
                            r"ссылка на подписку|конфигурация|subscription link",
                            b.text.strip(),
                            re.I,
                        )
                    ):
                        parts.append(url)
        parts.extend(
            e.url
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
            parts.append(await asyncio.to_thread(extract, raw, mime))
        except errors.FloodWaitError:
            raise
        except Exception:
            continue
    return "\n".join(filter(None, parts))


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
    if getattr(m, "file", None):
        return "attachment"
    if getattr(m, "buttons", None):
        return "menu"
    return "text"
