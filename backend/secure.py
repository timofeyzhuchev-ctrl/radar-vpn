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
preset = None
PRESET_KEY = "radar:v6:pending_login"
logging.getLogger("telethon").setLevel(logging.CRITICAL)


def credentials(data):
    phone = re.sub(r"[\s().-]", "", str(data.get("phone", "")))
    if not phone.startswith("+"):
        phone = "+" + phone
    h = str(data.get("hash", "")).strip()
    api = str(data.get("api", "")).strip()
    if (
        re.fullmatch(r"\+[1-9][0-9]{6,14}", phone)
        and re.fullmatch("[0-9a-fA-F]{32}", h)
        and re.fullmatch("[1-9][0-9]{0,9}", api)
        and int(api) <= 2147483647
    ):
        return dict(phone=phone, api=int(api), hash=h)


def prepared():
    global preset
    if session or not preset or preset["expires"] <= time.time():
        preset = None
        return False
    return True


async def load_preset():
    """Import once, before processing requests. Never send a code at boot."""
    global preset
    raw = os.environ.pop("RADAR_TG_SETUP", "")
    preset = None
    if session or not remote or not shared:
        return
    try:
        if raw:
            item = json.loads(raw)
            ttl = int(item["expires"] - time.time())
            fields = credentials(item)
            if fields and 0 < ttl <= 86400:
                value = box().encrypt(
                    json.dumps(dict(fields, expires=item["expires"])).encode()
                )
                await remote.set(PRESET_KEY, value, ex=ttl, nx=True)
        saved = await remote.get(PRESET_KEY)
        if saved:
            item = json.loads(box().decrypt(saved, ttl=86400))
            if credentials(item) and time.time() < item["expires"]:
                preset = dict(expires=item["expires"], sealed=saved)
                logging.warning("Radar Telegram setup ready")
    except Exception:
        logging.warning("Radar Telegram setup unavailable")


async def clear_preset():
    global preset
    preset = None
    if remote:
        try:
            await remote.delete(PRESET_KEY)
        except Exception:
            logging.warning("Radar Telegram setup cleanup deferred to expiry")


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
    await load_preset()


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
        # Telegram can redirect the initial request to the account's home DC.
        request_retries=2 if data else 0,
        raise_last_call_error=True,
        connection_retries=1,
        receive_updates=False,
        timeout=8,
    )


def status():
    return dict(
        status=current,
        prepared=prepared(),
        checked=checked,
        wait=max(0, int(cooldown - time.time())),
        storage="shared" if shared else "local",
    )


async def backoff(seconds):
    global cooldown
    cooldown = max(cooldown, int(time.time()) + max(1, seconds) + 1)
    try:
        async with asyncio.timeout(4):
            await save("cooldown", cooldown)
    except Exception:
        # Keep the process-wide deadline even when the shared store is offline.
        logging.warning("radar telegram_cooldown local_only")


async def discard():
    global flow
    old, flow = flow, None
    if old:
        timer = old.get("timer")
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        try:
            async with asyncio.timeout(4):
                await old["client"].disconnect()
        except Exception:
            logging.warning("radar telegram_login disconnect_failed")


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
                        await clear_preset()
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
                    if body.get("prepared") is True:
                        if not prepared():
                            return dict(error="setup_expired")
                        fields = credentials(
                            json.loads(box().decrypt(preset["sealed"], ttl=86400))
                        )
                    else:
                        fields = credentials(body)
                    if not fields:
                        return dict(error="fields")
                    phone, h, api = fields["phone"], fields["hash"], fields["api"]
                    await discard()
                    started = time.time()
                    attempts = 0
                    tg = client([int(api), h, ""])
                    await tg.connect()
                    sent = await tg.send_code_request(phone)
                    delivery = {
                        "SentCodeTypeApp": "app",
                        "SentCodeTypeSms": "sms",
                        "SentCodeTypeEmailCode": "email",
                        "SentCodeTypeCall": "call",
                    }.get(type(sent.type).__name__)
                    if not delivery:
                        return dict(error="delivery")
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
                    flow["timer"] = asyncio.create_task(expire_flow(nonce))
                    return dict(step="code", nonce=nonce, delivery=delivery)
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
                await clear_preset()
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
            try:
                await backoff(e.seconds)
            finally:
                await discard()
            return dict(status(), error="rate")
        except (errors.PhoneCodeExpiredError, errors.PhoneCodeHashEmptyError):
            await discard()
            return dict(error="expired")
        except (errors.ApiIdInvalidError, errors.ApiIdPublishedFloodError):
            return dict(error="api")
        except errors.PhoneNumberInvalidError:
            return dict(error="phone")
        except errors.PhoneNumberBannedError:
            return dict(error="banned")
        except errors.PhoneNumberFloodError:
            return dict(error="phone_limit")
        except errors.SendCodeUnavailableError:
            return dict(error="delivery")
        except Exception:
            return dict(error="connection")
        finally:
            if tg and (not flow or flow["client"] is not tg) and tg.is_connected():
                try:
                    async with asyncio.timeout(4):
                        await tg.disconnect()
                except Exception:
                    logging.warning("radar telegram_login disconnect_failed")


async def discover(term, skip=None, *, individual_only=False, menus=None, report=None):
    from .telegram_source import permission
    from . import trials, bot_partner, tg_metrics

    global current, checked
    manual_search = individual_only and report is not None
    if manual_search:
        report.update(found=0, reviewed=0, existing=0, restricted=0, unsupported=0,
                      errors=0, paid=0, publicBots=[])

    def record(reason):
        tg_metrics.count(reason)
        if manual_search and reason in report:
            report[reason] += 1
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
            tg_metrics.results(term, res.users, individual_only)
            out = []
            reviewed = 0
            entries = [*res.chats, *res.users]
            listed = set(bot_partner.trial_candidates())
            if individual_only:

                def public_bots(result, *, exact=None):
                    return [
                        u
                        for u in result.users
                        if getattr(u, "bot", False)
                        and getattr(u, "username", None)
                        and not any(
                            getattr(u, attr, False)
                            for attr in ("scam", "fake", "deleted", "restricted")
                        )
                        and ("bot:" + u.username.casefold()) not in (skip or ())
                        and (u.username.casefold() == exact if exact
                             else u.username.casefold() not in listed)
                    ]

                entries = public_bots(res)
                tg_metrics.count("blocked", sum(bool(getattr(u, "bot", False)) for u in res.users)-len(entries))
                # SearchRequest is a name search. A long phrase can match no usernames.
                # This is still one discovery window with one profile review budget.
                if (
                    not entries
                    and term.strip().casefold() != "vpn"
                    and bot_partner.enabled()
                    and time.time() >= cooldown
                ):
                    fallback = await tg(functions.contacts.SearchRequest(q="vpn", limit=18))
                    tg_metrics.results("vpn", fallback.users, True)
                    entries = public_bots(fallback)
                    tg_metrics.count("blocked", sum(bool(getattr(u, "bot", False)) for u in fallback.users)-len(entries))
                    logging.warning(
                        "radar individual_short_search matches=%d", len(entries)
                    )
                # A supplied handle is only a lead. Resolve one exact match
                # per explicit search, with the same checks and total budget.
                preferred = None
                if manual_search and listed:
                    name = await bot_partner.next_candidate(skip or ())
                    if name:
                        report["listed"] = "missing"
                        try:
                            resolved = await tg(functions.contacts.ResolveUsernameRequest(name))
                            match = public_bots(resolved, exact=name)
                            tg_metrics.results("", match, True)
                            if len(match) == 1:
                                preferred = match[0].id
                                entries.append(match[0])
                                report["listed"] = "found"
                        except (errors.UsernameInvalidError, errors.UsernameNotOccupiedError):
                            pass
                        except errors.FloodWaitError:
                            raise
                        except errors.RPCError:
                            report["listed"] = "error"
                            report["errors"] += 1
                            tg_metrics.count("error")
                # Rotate by actual reviews, even if the same bots change order
                # or are returned by different phrases across worker restarts.
                def review_key(entry):
                    return "radar:personal:review:" + str(entry.id)

                entries = list({u.id: u for u in entries}.values())
                if manual_search:
                    report["found"] = len(entries)
                tg_metrics.count("candidates", len(entries))
                paid_names = 0
                if entries:
                    stamps = await remote.mget([review_key(u) for u in entries])
                    last = {u.id: int(t or 0) for u, t in zip(entries, stamps)}
                    def priority(u):
                        label = u.username + " " + (getattr(u, "first_name", "") or "")
                        signal = bool(re.search("trial|free|тест|пробн|бесплат", label, re.I))
                        return (u.id != preferred, bool(last[u.id]), last[u.id],
                                not signal if manual_search else False)
                    entries.sort(key=priority)
            for entry in entries:
                name = getattr(entry, "username", None)
                if (
                    not name
                    or getattr(entry, "scam", False)
                    or getattr(entry, "fake", False)
                ):
                    continue
                if getattr(entry, "bot", False):
                    if not manual_search and name.casefold() in listed:
                        continue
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
                    if individual_only:
                        paid_names += 1
                        tg_metrics.count("paid_name")
                        record("paid")
                    continue
                src = kind + ":" + name
                grant = None
                if (
                    kind == "bot"
                    and skip is not None
                    and src.casefold() not in skip
                    and (trials.eligible(src) or bot_partner.enabled())
                    and reviewed < (12 if manual_search else 3)
                ):
                    reviewed += 1
                    if individual_only:
                        tg_metrics.record_review(entry.id)
                        await remote.set(review_key(entry), time.time_ns(), ex=86400)
                    try:
                        profile = (
                            await tg(functions.users.GetFullUserRequest(entry))
                        ).full_user
                        tg_metrics.observe(name, profile)
                        if manual_search:
                            report["reviewed"] += 1
                            if entry.id == preferred:
                                report["listed"] = "reviewed"
                            if len(report["publicBots"]) < 3 and bot_partner.public_trial(entry, profile):
                                report["publicBots"].append(name)
                        if bot_partner.enabled() and not trials.eligible(src):
                            item = bot_partner.descriptor(entry, profile)
                            # Discovery is read-only. /start may itself consume the trial.
                            if (
                                individual_only
                                and not item
                                and menus is not None
                                and len(menus) < 2
                            ):
                                candidate = bot_partner.menu_candidate(entry, profile)
                                if candidate:
                                    if (
                                        await remote.exists(
                                            "radar:v6:claimed:" + str(entry.id)
                                        )
                                        or await remote.exists(
                                            "radar:personal:tg-inbox:" + str(entry.id)
                                        )
                                        or await tg.get_messages(entry, limit=1)
                                    ):
                                        record("existing")
                                        continue
                                    tg_metrics.count("menu_candidate")
                                    menus.append(dict(candidate, single="start"))
                                    continue
                            if (
                                item
                                and item.get("single")
                                and (
                                    await remote.exists(
                                        "radar:v6:claimed:" + str(entry.id)
                                    )
                                    or await tg.get_messages(entry, limit=1)
                                )
                            ):
                                if individual_only:
                                    record("existing")
                                continue
                        if not trials.eligible(src) and bot_partner.register(
                            entry, profile
                        ):
                            if individual_only:
                                tg_metrics.count("approved")
                                tg_metrics.count("compatible")
                                break
                            continue
                        if individual_only:
                            about = (getattr(profile, "about", "") or "") + " " + (
                                getattr(getattr(profile, "bot_info", None), "description", "") or "")
                            record("restricted" if bot_partner.restricted(about) else "unsupported")
                            continue
                        cmd = (
                            await permission(tg, entry, profile)
                            if trials.eligible(src)
                            else None
                        )
                        if cmd and not await tg.get_messages(entry, limit=1):
                            grant = dict(command=cmd, provider=entry.id, auto=True)
                    except errors.FloodWaitError:
                        raise
                    except Exception:
                        if individual_only:
                            tg_metrics.count("error")
                            if manual_search:
                                report["errors"] += 1
                out.append((src, grant))
            if individual_only:
                if manual_search:
                    report["complete"] = True
                    logging.warning(
                        "radar individual_review existing=%d restricted=%d unsupported=%d errors=%d",
                        report["existing"], report["restricted"], report["unsupported"], report["errors"])
                # These were not inspected this round (budget or early success).
                # They are not rejections and may appear again in later searches.
                tg_metrics.count("deferred", len(entries) - reviewed - paid_names)
                logging.warning(
                    "radar individual_profiles matches=%d reviewed=%d",
                    len(entries),
                    reviewed,
                )
            return out
        except errors.FloodWaitError as e:
            if individual_only:
                tg_metrics.count("flood")
                if manual_search:
                    report["limited"] = True
            await backoff(e.seconds)
            return []
        finally:
            await tg.disconnect()
