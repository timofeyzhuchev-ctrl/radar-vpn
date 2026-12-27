import os, asyncio, re, time, json, base64, hashlib
from cryptography.fernet import Fernet
from telethon import TelegramClient, errors, types
from telethon.sessions import StringSession


from . import secure
from .secure import box, client, lock

rules = {}


async def messages(src, activate=False):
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
                claim = "claimed:" + str(target.id)
                if (
                    activate
                    and not await secure.read(claim)
                    and not await tg.get_messages(target, limit=1)
                ):
                    config = rules.get(src, {})
                    command = config.get("command", "/start")
                    if command not in (
                        "/start",
                        "/free",
                        "/trial",
                        "/get_free",
                        "/free_trial",
                    ):
                        raise ValueError("command")
                    await secure.save(claim, int(time.time()))
                    await tg.send_message(target, command)
                    await asyncio.sleep(3)
                    for m in await tg.get_messages(target, limit=2):
                        if m.out or re.search(
                            r"оплат|купить|checkout|payment|[₽$]",
                            m.raw_text or "",
                            re.I,
                        ):
                            continue
                        for row in m.buttons or []:
                            for b in row:
                                if (
                                    re.fullmatch(
                                        r"(?:получить бесплатный доступ|бесплатный пробный период|free trial|получить пробный период|взять пробную подписку|пробный период|бесплатный тест|get free trial)",
                                        b.text.strip().lower(),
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
                                    await b.click()
                                    await asyncio.sleep(3)
                                    return await collect(tg, target)
            elif not isinstance(target, types.Channel) or not target.broadcast:
                raise ValueError("channel")
            return await collect(tg, target)
        except errors.FloodWaitError as e:
            await secure.backoff(e.seconds)
            raise ValueError("telegram_rate")
        finally:
            await tg.disconnect()


async def collect(tg, target):
    return "\n".join(
        m.raw_text or ""
        for m in await tg.get_messages(target, limit=20)
        if not m.out
        and not re.search(
            r"оплат|купить|платная|тариф|руб|прайс|price|payment|[₽$]",
            m.raw_text or "",
            re.I,
        )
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
