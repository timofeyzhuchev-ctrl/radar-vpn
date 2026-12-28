"""Only one trial may be pending across refreshes, workers and deployments."""

import os, asyncio, json, time, re, secrets, hashlib, hmac
from fastapi import HTTPException
from . import secure, bot_formats

KEY = "radar:v6:trial"
state = {"phase": "unavailable"}
guard = asyncio.Lock()


def policy(text):
    """Require a positive, standalone provider grant. A free offer alone isn't a grant."""
    text = text.casefold().strip()
    if not re.search(r"\b(vpn|впн|vless|vmess|trojan|wireguard)\b", text):
        return
    if re.search(
        r"платн|оплат|купить|тариф|карт[ау]|запрещ|только|\bличн|нельзя|не разреш|\b(no|not|only|private|personal|paid|payment|subscription fee|premium|card|except)\b|[₽$€]",
        text.replace("бесплатн", ""),
    ):
        return
    if not re.search(r"free trial|бесплатн\w* (?:пробн\w*|тест)", text):
        return
    grant = re.compile(
        r"(?:automated (?:access|retrieval|trial activation) and public redistribution (?:of free trials )?(?:are )?(?:allowed|permitted)|автоматическое получение и (?:публичная раздача|распространение всем пользователям) (?:пробных подписок )?разрешены)[.!]?"
    )
    if not any(grant.fullmatch(line.strip()) for line in text.splitlines()):
        return
    command = re.search(
        r"(?<!\S)(?:"
        + "|".join(map(re.escape, bot_formats.COMMANDS))
        + r")(?=\s|$|[.,!])",
        text,
    )
    return command[0] if command else None


async def load():
    global state

    state = {"phase": "unavailable"}
    if not secure.remote:
        return
    try:
        initial = secure.box().encrypt(
            json.dumps(dict(phase="idle", used={}, generation=0, enabled=True)).encode()
        )
        await secure.remote.set(KEY, initial, nx=True)
        raw = await secure.remote.get(KEY)
        state = json.loads(secure.box().decrypt(raw))
    except Exception:
        state = {"phase": "unavailable"}


MAX_SAVED = 3


def snapshot(data):
    # Never duplicate credentials for device pairing or nest rollback snapshots.
    omit = {
        "previous",
        "saved",
        "restored",
        "restoredFrom",
        "owner",
        "used",
        "pin",
        "until",
        "tries",
        "extra",
        "switching",
    }
    return {k: v for k, v in data.items() if k not in omit}


def slot(data):
    return digest(data["source"].casefold())[:20]


def saved_offers(data):
    available = {}
    for x in data.get("saved", []):
        if (
            x.get("source", "").startswith("bot:")
            and not expired(x)
            and (x.get("nodes") or x.get("link"))
        ):
            available.setdefault(slot(x), x)
    return list(available.values())[:MAX_SAVED]


def settle(new):
    """Keep one rollback snapshot until the first usable result, under the same CAS."""
    previous = new.get("previous")
    if new["phase"] == "held" and new.get("reports") and new.get("extra"):
        new = dict(new)
        saved = [x for x in saved_offers(new) if x.get("source") != new.get("source")]
        if previous and not expired(previous):
            saved.insert(0, dict(snapshot(previous), reports=[]))
        new["saved"] = saved_offers(dict(saved=saved))
        new.pop("switching", None)
        new.pop("previous", None)
        new.pop("extra", None)
        return new
    if new.get("switching") and new["phase"] in ("paused", "expired"):
        new = dict(new)
        if expired(new) or new.get("reason") == "feed_denied":
            new["saved"] = [
                x for x in saved_offers(new) if x["source"] != new["source"]
            ]
        if not previous or expired(previous):
            new["saved"] = [
                x for x in saved_offers(new) if x["source"] != new["source"]
            ]
            new.pop("switching", None)
            new.pop("extra", None)
    if not previous or new["phase"] not in ("paused", "expired"):
        return new
    if expired(previous):
        new = dict(new)
        new.pop("previous", None)
        return new
    # Never roll back ownership, used offers, pairing attempts or the generation.
    restored = dict(
        previous,
        generation=new["generation"] + 1,
        restoredFrom=previous["generation"],
        restored=True,
        saved=saved_offers(new),
        used=new["used"],
        enabled=new["enabled"],
        lastExtra=new.get("lastExtra", 0),
    )
    for name in ("pin", "until", "tries", "owner"):
        restored.pop(name, None)
        if name in new:
            restored[name] = new[name]
    wake.set()
    return restored


async def commit(new):
    global state
    new = settle(new)
    if "saved" in new:
        new = dict(new, saved=saved_offers(new))
    # Compare the encrypted record under WATCH. No Telegram action on contention or failure.
    try:
        async with secure.remote.pipeline() as tx:
            await tx.watch(KEY)
            raw = await tx.get(KEY)
            if not raw or json.loads(secure.box().decrypt(raw)) != state:
                raise ValueError("stale")
            tx.multi()
            tx.set(KEY, secure.box().encrypt(json.dumps(new).encode()))
            await tx.execute()
    except Exception:
        state = {"phase": "unavailable"}
        raise ValueError("trial_storage") from None
    state = new


def status():
    return dict(
        phase=state["phase"],
        restored=bool(state.get("restored")),
        restoredFrom=state.get("restoredFrom", -2),
        pendingPrevious=(
            state["previous"]["generation"]
            if state.get("previous") and not expired(state["previous"])
            else -2
        ),
        reason=state.get("reason", ""),
        source=state.get("source"),
        since=state.get("since"),
        generation=state.get("generation", 0),
        enabled=state.get("enabled", False),
        paired=bool(state.get("owner")),
        expires=state.get("expires", 0),
        remaining=state.get("remaining", -1),
        total=len(state.get("nodes", [])),
        tested=state.get("tested", 0),
    )


def eligible(src):
    return (
        state["phase"] == "seeking"
        and (state.get("owner") or state.get("operator"))
        and state.get("enabled")
        and (not state.get("only") or state["only"] == src)
        and src.casefold() not in state.get("used", {})
        and time.time() - state["since"] < 240
    )


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


async def setting(mode, enabled=None):
    async with guard:
        if state["phase"] == "unavailable":
            raise HTTPException(503)
        new = dict(state)
        if mode == "reread":
            if (
                not state.get("enabled")
                or state["phase"] != "paused"
                or expired(state)
                or state.get("nodes")
                or state.get("link")
                or not state.get("used", {}).get(state.get("source", "").casefold())
            ):
                raise HTTPException(409)
            if (
                time.time() - state.get("read_at", 0) < 60
                or time.time() < secure.cooldown
            ):
                raise HTTPException(429)
            await commit(dict(state, phase="checking", read_at=int(time.time())))
            wake.set()
            return {"ok": True}
        if mode == "pair":
            code = f"{secrets.randbelow(10**12):012d}"
            new.update(pin=digest(code), until=int(time.time()) + 600, tries=0)
            await commit(new)
            return {"code": code}
        if mode == "unpair":
            new.pop("owner", None)
            new.pop("pin", None)
            new.update(enabled=False, saved=[])
            if new.get("switching") and new.get("previous"):
                new.update(phase="paused")
        if mode == "enable":
            new.update(enabled=enabled is True)
        if not new.get("enabled") and new["phase"] == "seeking":
            new.update(phase="paused")
        await commit(new)
        return {"ok": True}


def expired(data):
    return (
        bool(data.get("expires") and data["expires"] <= time.time())
        or data.get("remaining") == 0
    )


async def device(key, body, connected):
    if not re.fullmatch("[a-f0-9-]{72}", key):
        raise HTTPException(401)
    async with guard:
        owner = digest(key)
        action = body.get("action")
        if state["phase"] == "unavailable":
            raise HTTPException(503)
        if action == "pair":
            if (
                not state.get("pin")
                or state["until"] < time.time()
                or state["tries"] >= 5
            ):
                raise HTTPException(401)
            if not hmac.compare_digest(digest(str(body.get("code"))), state["pin"]):
                await commit(dict(state, tries=state["tries"] + 1))
                raise HTTPException(401)
            new = dict(state, owner=owner)
            new.pop("pin")
            await commit(new)
        elif not hmac.compare_digest(state.get("owner", ""), owner):
            raise HTTPException(401)
        elif action == "switch" or (
            action == "connect"
            and state.get("source") != "personal"
            and state["phase"] in ("held", "expired", "paused")
            and expired(state)
            and saved_offers(state)
        ):
            items = saved_offers(state)
            target = (
                items[0]
                if action == "connect"
                else next((x for x in items if slot(x) == body.get("code")), None)
            )
            if (
                not target
                or not state.get("enabled")
                or state["phase"] in ("checking", "seeking")
                or state.get("source") == "personal"
                or body.get("generation") != state["generation"]
            ):
                raise HTTPException(409)
            previous = (
                snapshot(state)
                if not expired(state) and (state.get("nodes") or state.get("link"))
                else {}
            )
            country = str(body.get("country", ""))
            if not re.fullmatch("[A-Z]{2}|", country):
                raise HTTPException(400)
            await commit(
                dict(
                    snapshot(target),
                    phase="checking",
                    generation=state["generation"] + 1,
                    enabled=True,
                    owner=owner,
                    used=state["used"],
                    previous=previous,
                    saved=items,
                    reports=[],
                    tested=0,
                    switching=True,
                    extra=True,
                    lastExtra=state.get("lastExtra", 0),
                    country=country,
                    retries=0,
                )
            )
            wake.set()
        elif action in ("renew", "extra") and state.get("source") == "personal":
            raise HTTPException(409)
        elif action == "renew" and state["phase"] == "held" and not expired(state):
            # Preserve a working subscription, even when an old client retries renew.
            raise HTTPException(409)
        elif (
            action == "connect"
            and state["phase"] == "paused"
            and state.get("enabled")
            and state.get("nodes")
            and not expired(state)
        ):
            if time.time() - state.get("retry_at", 0) >= 60:
                await commit(
                    dict(state, phase="checking", retry_at=int(time.time()), reports=[])
                )
                wake.set()
        elif action in ("renew", "extra") or (
            action == "connect" and state["phase"] == "idle"
        ):
            extra = action == "extra"
            if extra and body.get("confirmExtra") is not True:
                raise HTTPException(400)
            if extra and (
                time.time() < secure.cooldown
                or time.time() - state.get("lastExtra", 0) < 60
            ):
                raise HTTPException(429)
            if (
                not state.get("enabled")
                or not connected
                or state["phase"] in ("checking", "seeking")
                or body.get("generation") != state["generation"]
            ):
                raise HTTPException(409)
            country = str(body.get("country", ""))
            if not re.fullmatch("[A-Z]{2}|", country):
                raise HTTPException(400)
            saved = saved_offers(state)
            previous = {}
            if not expired(state) and (state.get("nodes") or state.get("link")):
                if len(saved) >= MAX_SAVED:
                    raise HTTPException(409)
                previous = snapshot(state)
            await commit(
                dict(
                    previous=previous,
                    saved=saved,
                    lastExtra=int(time.time()) if extra else state.get("lastExtra", 0),
                    extra=extra or bool(previous),
                    phase="seeking",
                    used=state["used"],
                    owner=owner,
                    enabled=True,
                    country=country,
                    since=int(time.time()),
                    generation=state["generation"] + 1,
                )
            )
            wake.set()
        elif action not in ("status", "connect"):
            raise HTTPException(400)
        data = status()
        data["subscriptions"] = [
            dict(
                slot=slot(x),
                expires=x.get("expires", 0),
                remaining=x.get("remaining", -1),
                since=x.get("since", 0),
                count=len(x.get("nodes", [])),
            )
            for x in saved_offers(state)
            if state.get("source") != "personal"
        ]
        data["capacity"] = MAX_SAVED + 1
        if expired(state):
            data["phase"] = "expired"
        data["servers"] = (
            [
                x
                for x in state.get("reports", [])
                if 0 <= time.time() - x["checked"] < 360 and not expired(x)
            ]
            if data["phase"] == "held"
            else []
        )
        return data


wake = asyncio.Event()


async def reserve(src, uid):
    async with guard:
        if not eligible(src) or uid in state["used"].values():
            return False
        if await secure.remote.exists("radar:v6:claimed:" + str(uid)):
            return False
        await commit(
            dict(
                state,
                phase="checking",
                source=src,
                since=int(time.time()),
                used={**state["used"], src.casefold(): uid},
            )
        )
        return True


async def finish(generation, **fields):
    async with guard:
        if state.get("generation") != generation or state["phase"] not in (
            "checking",
            "held",
            "seeking",
        ):
            return
        await commit(dict(state, **fields))


def private_offer(text, name, commands):
    """Opt-in only for operator-negotiated, individual delivery. Never a publication grant."""
    if not re.fullmatch(r"[a-z0-9_]{2,29}bot", name, re.I):
        return
    text = text.casefold()
    if bot_formats.RISK.search(text):
        return
    if not re.search(r"vpn|впн", name.casefold() + " " + text):
        return
    if re.search(
        r"captcha|капч|оплат|покуп|купить|цен[аыу]|рубл|тариф|продлен|продлён|карт[ау]|платн|подписок за|автопрод|платёж|платеж|стоимост|персональн|запрещ|нельзя|только|не разреш|авториз|подтвер|подпиш|приглас|премиум|ограничен.*автомат|\b(?:no|not|only|forbidden|prohibited|price|personal|payment|billing|purchase|charges|usd|rub|paid|pay|payment|subscribe|buy|card|join|checkout|invoice|renew|premium|login|verification|stars)\b|[₽$€]",
        text.replace("бесплатн", ""),
    ):
        return
    if not re.search(
        r"\b(?:free (?:vpn )?(?:trial|test)|try vpn for free|пробник бесплатно|(?:пробн\w*|тестов\w*) (?:период|доступ|подписк\w*|тариф)\b.{0,36}бесплат\w*|бесплатн\w*.{0,24}(?:пробн\w*|тест\w*)|\d+ (?:дня|дней|часов|суток|день) бесплатно)\b",
        text,
    ):
        return
    for path in bot_formats.COMMANDS[:-1]:
        command = path[1:]
        if command in commands or re.search(
            r"(?<!\S)/" + command + r"(?=\s|$|[.,!])", text
        ):
            return "/" + command
    # A /start may itself issue a trial. Reserve the single activation before sending it.
    return "/start"


async def operator_request(ticket):
    """Consume one short-lived deployment request, even if no matching offer is found."""
    if not re.fullmatch(r"\d{10}-[a-f0-9]{24}", ticket) or not secure.remote:
        return False
    if not 0 < int(ticket[:10]) - time.time() <= 1800:
        return False
    async with guard:
        if not await secure.remote.set(
            "radar:v6:once:" + digest(ticket), 1, nx=True, ex=3600
        ):
            return False
        if not secure.session or not secure.shared or not state.get("enabled"):
            return False
        if (
            state["phase"] not in ("idle", "paused")
            or state.get("nodes")
            or state.get("source")
            or state.get("used")
        ):
            return False
        await commit(
            dict(
                state,
                phase="seeking",
                operator=True,
                since=int(time.time()),
                generation=state["generation"] + 1,
                round=0,
            )
        )
        wake.set()
        return True


async def resume_delivery():
    """One late inbox read. Never transitions to 'seeking', even across deploys."""
    async with guard:
        src = state.get("source", "")
        if (
            state["phase"] != "paused"
            or not state.get("enabled")
            or not state.get("used", {}).get(src.casefold())
            or state.get("late_read")
            or state.get("nodes")
            or state.get("link")
            or expired(state)
            or not 15 <= time.time() - state.get("since", 0) <= 1200
        ):
            return False
        await commit(dict(state, phase="checking", late_read=True))
        return True


async def resume_menu():
    # For the same operator request, limited to an untouched legacy /start menu.
    ticket = os.environ.pop("RADAR_PENDING_MENU", "")
    if (
        not ticket.isdecimal()
        or len(ticket) != 10
        or not 0 < int(ticket) - time.time() <= 900
    ):
        return False
    async with guard:
        if (
            not state.get("operator")
            or not state.get("enabled")
            or state.get("reason") != "menu"
            or state["phase"] != "paused"
            or not state.get("late_read")
            or state.get("menu_recovery")
            or state.get("clicked")
            or state.get("nodes")
            or state.get("link")
            or expired(state)
            or not 0 <= time.time() - state["since"] < 1200
        ):
            return False
        await commit(dict(state, phase="checking", menu_recovery=True))
        return True


async def inspect_pending():
    """One read-only migration for already paused menus. Never retry activation."""
    async with guard:
        if (
            state["phase"] != "paused"
            or state.get("reason")
            not in ("menu", "menu_web", "telegram_link", "handoff_other_opaque")
            or not state.get("enabled")
            or not state.get("menu_recovery")
            or state.get("checked_recipient")
            or state.get("nodes")
            or state.get("link")
            or expired(state)
            or not state.get("used", {}).get(state.get("source", "").casefold())
            or not 0 <= time.time() - state.get("since", 0) < 86400
        ):
            return False
        await commit(
            dict(
                state,
                phase="checking",
                inspected=True,
                inspected_links=True,
                inspected_handoff=True,
                checked_recipient=True,
            )
        )
        return True
