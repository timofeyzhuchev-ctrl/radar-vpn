"""Server-only encrypted state, independent of the web worker's ephemeral filesystem."""

import os, asyncio, time, json, secrets, re, base64, hashlib, logging
from cryptography.fernet import Fernet
from telethon import TelegramClient, errors, functions, types
from telethon.sessions import StringSession
import redis.asyncio as redis


def box():
    return Fernet(
        base64.urlsafe_b64encode(
            hashlib.sha256(os.environ["DATA_SECRET"].encode()).digest()
        )
    )


db = None
url = os.getenv("RADAR_REDIS")
remote = (
    redis.from_url(url, socket_timeout=3, socket_connect_timeout=3) if url else None
)
shared = False
session = None
current = "off"
checked = 0
lock = asyncio.Lock()
cooldown = 0
flow = None
started = 0
attempts = 0
logging.getLogger("telethon").setLevel(logging.CRITICAL)


async def read(name):
    global shared
    if remote:
        try:
            value = await remote.get("radar:v6:" + name)
            shared = True
            if value:
                return json.loads(box().decrypt(value))
            return None
        except Exception:
            shared = False
    r = db.execute("select v from prefs where k=?", ("vault:" + name,)).fetchone()
    return json.loads(box().decrypt(r[0])) if r else None


async def save(name, data):
    global shared
    value = box().encrypt(json.dumps(data).encode())
    if remote:
        try:
            await remote.set("radar:v6:" + name, value)
            shared = True
        except Exception:
            shared = False
            raise ValueError("storage_unavailable") from None
    with db:
        db.execute("insert or replace into prefs values(?,?)", ("vault:" + name, value))


async def init(conn):
    global db, session, current, cooldown
    db = conn
    session = await read("telegram")
    if session is None and os.getenv("TG_SESSION"):
        session = json.loads(box().decrypt(os.environ["TG_SESSION"].encode()))
    cooldown = await read("cooldown") or 0
    current = "saved" if session else "off"


def client(data=None):
    if not (data or session):
        raise ValueError("telegram_login")
    api, h, s = data or session
    return TelegramClient(
        StringSession(s),
        api,
        h,
        device_model="Radar VPN Admin",
        system_version="Server",
        app_version="6.0",
        flood_sleep_threshold=0,
        request_retries=0,
        connection_retries=1,
        receive_updates=False,
        timeout=8,
    )


def status():
    return dict(
        status=current,
        checked=checked,
        wait=max(0, int(cooldown - time.time())),
        storage="shared" if shared else "local",
    )


async def backoff(seconds):
    global cooldown
    cooldown = int(time.time()) + max(1, seconds)
    await save("cooldown", cooldown)


async def discard():
    global flow
    old, flow = flow, None
    if old:
        await old["client"].disconnect()


async def expire_flow(nonce):
    await asyncio.sleep(300)
    async with lock:
        if flow and flow["nonce"] == nonce:
            await discard()


async def authorize(body):
    global flow, session, current, checked, started, attempts
    action = body.get("step")
    async with lock:
        if action == "cancel":
            await discard()
            return status()
        if cooldown > time.time():
            return dict(status(), error="rate")
        tg = None
        try:
            async with asyncio.timeout(32):
                if action in ("verify", "logout"):
                    if not session:
                        return status()
                    tg = client()
                    await tg.connect()
                    if action == "logout":
                        if await tg.is_user_authorized() and not await tg.log_out():
                            return dict(error="logout")
                        await save("telegram", [])
                        session = None
                        current = "off"
                    else:
                        current = (
                            "online"
                            if await tg.is_user_authorized() and await tg.get_me()
                            else "expired"
                        )
                    checked = int(time.time())
                    return status()
                if action == "send":
                    if session and current != "expired":
                        return dict(error="already")
                    if time.time() - started < 65:
                        return dict(
                            error="rate", wait=int(65 - (time.time() - started))
                        )
                    phone = str(body.get("phone", "")).strip()
                    h = str(body.get("hash", "")).strip()
                    api = str(body.get("api", ""))
                    if (
                        not re.fullmatch(r"\+[1-9]\d{6,14}", phone)
                        or not re.fullmatch("[0-9a-fA-F]{32}", h)
                        or not re.fullmatch("[1-9][0-9]{0,9}", api)
                        or int(api) > 2147483647
                    ):
                        return dict(error="fields")
                    await discard()
                    started = time.time()
                    attempts = 0
                    tg = client([int(api), h, ""])
                    await tg.connect()
                    sent = await tg.send_code_request(phone)
                    nonce = secrets.token_urlsafe(24)
                    flow = dict(
                        client=tg,
                        nonce=nonce,
                        phone=phone,
                        api=int(api),
                        h=h,
                        code_hash=sent.phone_code_hash,
                        step="code",
                    )
                    asyncio.create_task(expire_flow(nonce))
                    return dict(step="code", nonce=nonce)
                if (
                    not flow
                    or time.time() - started > 300
                    or action != flow["step"]
                    or not secrets.compare_digest(
                        flow["nonce"], str(body.get("nonce", ""))
                    )
                ):
                    return dict(error="expired")
                attempts += 1
                if attempts > 5:
                    await discard()
                    return dict(error="expired")
                tg = flow["client"]
                if action == "code":
                    code = str(body.get("code", "")).strip()
                    if not re.fullmatch("[0-9]{4,9}", code):
                        return dict(error="code")
                    await tg.sign_in(
                        flow["phone"], code, phone_code_hash=flow["code_hash"]
                    )
                elif action == "password":
                    await tg.sign_in(password=str(body.get("password", "")))
                if not await tg.is_user_authorized():
                    return dict(error="expired")
                saved = [flow["api"], flow["h"], tg.session.save()]
                try:
                    await save("telegram", saved)
                except Exception:
                    await tg.log_out()
                    await discard()
                    return dict(error="storage")
                session = saved
                current = "online"
                checked = int(time.time())
                await discard()
                return status()
        except errors.SessionPasswordNeededError:
            flow["step"] = "password"
            return dict(step="password", nonce=flow["nonce"])
        except errors.PhoneCodeInvalidError:
            return dict(error="code")
        except errors.PasswordHashInvalidError:
            return dict(error="password")
        except errors.FloodWaitError as e:
            await backoff(e.seconds)
            await discard()
            return dict(status(), error="rate")
        except (errors.PhoneCodeExpiredError, errors.PhoneCodeHashEmptyError):
            await discard()
            return dict(error="expired")
        except (
            errors.ApiIdInvalidError,
            errors.PhoneNumberInvalidError,
            errors.PhoneNumberBannedError,
        ):
            return dict(error="fields")
        except Exception:
            return dict(error="connection")
        finally:
            if tg and (not flow or flow["client"] is not tg) and tg.is_connected():
                await tg.disconnect()


async def discover(term):
    global current, checked
    if not session or time.time() < cooldown:
        return []
    async with lock:
        tg = client()
        try:
            await tg.connect()
            if not await tg.is_user_authorized():
                current = "expired"
                return []
            current = "online"
            checked = int(time.time())
            res = await tg(functions.contacts.SearchRequest(q=term, limit=18))
            out = []
            for entry in [*res.chats, *res.users]:
                name = getattr(entry, "username", None)
                if (
                    not name
                    or getattr(entry, "scam", False)
                    or getattr(entry, "fake", False)
                ):
                    continue
                if getattr(entry, "bot", False):
                    kind = "bot"
                elif getattr(entry, "broadcast", False):
                    kind = "channel"
                else:
                    continue
                if re.search(
                    "vip|premium|paid|оплат|покуп|купить",
                    name + " " + str(getattr(entry, "title", "")),
                    re.I,
                ):
                    continue
                out.append(kind + ":" + name)
            return out
        except errors.FloodWaitError as e:
            await backoff(e.seconds)
            return []
        finally:
            await tg.disconnect()
