"""Bounded keyword expansion for public repository discovery only."""

import asyncio
import time

import httpx
from . import secure, search_terms

DAY = 86400
LEASE = "radar:v7:gemini:scheduled"
CACHE = "gemini-queries-v1"
enabled = False
state = {"status": "waiting", "terms": [], "at": 0}


def issue(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        r = exc.response
        for marker, reason in (
            ("API_KEY_INVALID", "key_invalid"),
            ("API_KEY_SERVICE_BLOCKED", "key_restricted"),
            ("reported as leaked", "key_leaked"),
            ("location is not supported", "region"),
            ("limit: 0", "quota_zero"),
        ):
            if marker.lower() in r.text[:4096].lower():
                return reason
        return "http_" + str(r.status_code)
    if isinstance(exc, (ValueError, KeyError, IndexError, TypeError)):
        return "format"
    return "network"


async def refresh(generate, log, cursor=1):
    global state
    if not enabled or secure.remote is None:
        return []
    now = int(time.time())
    try:
        cached = await secure.read(CACHE)
        if cached and 0 <= now - cached["at"] < DAY:
            state = dict(cached, terms=search_terms.validated(cached["terms"]))
            return state["terms"]
        # Reserve the daily attempt before contacting Google, even across redeploys.
        if not await secure.remote.set(LEASE, "1", nx=True, ex=DAY):
            return []
    except Exception:
        log("gemini_storage")
        return []
    if not enabled:
        return []
    try:
        async with asyncio.timeout(22):
            terms = search_terms.validated(await asyncio.to_thread(generate))
        if not terms:
            raise ValueError()
        state = dict(status="ok", terms=terms, at=now, first=cursor)
    except Exception as exc:
        state = dict(status=issue(exc), terms=[], at=now)
    log("gemini_" + state["status"] + "_" + str(len(state["terms"])))
    try:
        await secure.save(CACHE, state)
    except Exception:
        log("gemini_storage")
    return state["terms"] if enabled else []


def select(cursor, custom, generated):
    base = tuple(dict.fromkeys((*search_terms.DEFAULT, *custom)))
    extra = [s for s in generated if s not in base]
    if extra and (cursor - 1) % 3 == 0:
        return extra[((cursor - 1) // 3) % len(extra)]
    if extra:
        cursor -= (cursor + 2) // 3
    return base[(cursor - 1) % len(base)]
