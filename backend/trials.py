"""Only one trial may be pending across refreshes, workers and deployments."""

import asyncio, json, time, re, secrets, hashlib, hmac
from fastapi import HTTPException
from . import secure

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
    command = re.search(r"(?<!\S)/(free_trial|trial|get_free|free|start)\b", text)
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


async def commit(new):
    global state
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
        and state.get("owner")
        and state.get("enabled")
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
        if mode == "pair":
            code = f"{secrets.randbelow(10**12):012d}"
            new.update(pin=digest(code), until=int(time.time()) + 600, tries=0)
            await commit(new)
            return {"code": code}
        if mode == "unpair":
            new.pop("owner", None)
            new.pop("pin", None)
            new.update(enabled=False)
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
        elif action == "renew" or (action == "connect" and state["phase"] == "idle"):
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
            await commit(
                dict(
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
        if expired(state):
            data["phase"] = "expired"
        data["servers"] = (
            [x for x in state.get("reports", []) if time.time() - x["checked"] < 360]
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
