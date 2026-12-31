"""Bounded keyword expansion for public catalogue discovery only."""

import asyncio
import time

import httpx
from . import secure, search_terms, tg_metrics

DAY = 86400
LEASE = "radar:v7:gemini:scheduled"
CACHE = "gemini-queries-v1"
enabled = False
state = {"status": "waiting", "terms": [], "at": 0}


class Queries(list):
    def __init__(self, terms, classes, telegram=None):
        super().__init__(terms)
        self.classes = classes
        self.telegram = telegram or {}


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
            state = dict(cached, terms=prioritize(cached["terms"]))
            return state["terms"] if enabled else []
        # Reserve the daily attempt before contacting Google, even across redeploys.
        if not await secure.remote.set(LEASE, "1", nx=True, ex=DAY):
            return []
    except Exception:
        log("gemini_storage")
        return []
    if not enabled:
        return []
    counts = tg_metrics.totals()
    try:
        async with asyncio.timeout(22):
            result = await asyncio.to_thread(generate)
            terms = prioritize(result)
        if not terms:
            raise ValueError()
        state = dict(
            status="ok",
            terms=terms,
            at=now,
            first=cursor,
            classes=getattr(result, "classes", []),
            **getattr(result, "telegram", {}),
        )
    except Exception as exc:
        from .daily import calendar
        calendar.add("gemini_error")
        state = dict(status=issue(exc), terms=[], at=now)
    state["counterSnapshot"] = counts
    log("gemini_" + state["status"] + "_" + str(len(state["terms"])))
    try:
        await secure.save(CACHE, state)
    except Exception:
        log("gemini_storage")
    return state["terms"] if enabled else []


stats = {}


def feedback(term, added, now):
    # Track only public search terms and new suggestions, never feed URLs or credentials.
    previous = stats.pop(term, {})
    stats[term] = {
        "runs": previous.get("runs", 0) + 1,
        "new": previous.get("new", 0) + added,
        "last": now,
    }
    while len(stats) > 96:
        stats.pop(next(iter(stats)))


def select(cursor, custom, generated):
    base = tuple(dict.fromkeys((*search_terms.DEFAULT, *custom)))
    extra = [s for s in generated if s not in base]
    if extra and (cursor - 1) % 3 == 0:
        index = (cursor - 1) // 3
        fresh = [s for s in extra if s not in stats]
        if fresh:
            return fresh[index % len(fresh)]
        if index % 2:
            return min(extra, key=lambda s: stats[s]["last"])
        # Alternate the oldest candidate and a productive query with a one-hour cooldown.
        due = [s for s in extra if time.time() - stats[s]["last"] >= 3600] or extra
        return max(
            due,
            key=lambda s: (
                (stats[s]["new"] + 1) / (stats[s]["runs"] + 2),
                -stats[s]["last"],
            ),
        )
    if extra:
        cursor -= (cursor + 2) // 3
    return base[(cursor - 1) % len(base)]


def guidance():
    valid = {}
    for term, results in list(stats.items()):
        try:
            clean = search_terms.validated([term])[0]
        except (ValueError, IndexError):
            continue
        valid[clean] = results
    ranked = sorted(
        valid, key=lambda x: valid[x]["new"] / max(1, valid[x]["runs"]), reverse=True
    )
    return dict(
        successful=[x for x in ranked if valid[x]["new"]][:5],
        exhausted=[x for x in reversed(ranked) if not valid[x]["new"]][:5],
    )


def russian_term(terms, cursor, *, scope=False):
    """Return a validated public query and its origin, without another model call."""
    terms = search_terms.validated(list(terms))
    country = [q for q in terms if {"russia", "russian"}.intersection(q.split())]
    if country:
        return country[cursor % len(country)], "gemini"
    if scope:
        # Stay within the same vocabulary and length limits as a direct model reply.
        scoped = []
        for term in terms:
            words = term.split()
            if set(words) & {"trial", "trials", "api", "documentation"}:
                continue
            words = [w for w in words if w != "global"]
            if len(words) < 2:
                continue
            if len(words) == 6:
                words.pop(0 if words[-1] in ("free", "public") else -1)
            try:
                scoped.extend(search_terms.validated(["russia " + " ".join(words)]))
            except ValueError:
                continue
        preferred = [q for q in scoped if {"vless", "reality"}.intersection(q.split())]
        options = preferred or scoped
        if options:
            return options[cursor % len(options)], "gemini_scoped"
    return "free russia vless", "default"


def prioritize(terms):
    """Place both search goals in the next round. Keep other legal queries in rotation."""
    terms = search_terms.validated(terms)
    ranked = []
    for words in (
        {"reality", "russia", "russian", "multihop"},
        {"trial", "trials", "api"},
    ):
        pick = next(
            (q for q in terms if q not in ranked and set(q.split()) & words), None
        )
        if pick:
            ranked.append(pick)
    return ranked + [q for q in terms if q not in ranked]


def catalog_term(kind, slot, default):
    """Reuse existing verified terms across catalogues. No new model calls."""
    if not enabled or not state.get("terms") or slot % 2 == 0:
        return default
    try:
        terms = search_terms.validated(state["terms"])
    except ValueError:
        return default
    if not terms or not 0 <= time.time() - state.get("at", 0) < DAY:
        return default
    index = slot // 2 + (1 if kind == "codeberg.org" else 0)
    return terms[index % len(terms)]


def trial_term(generation, attempt, default):
    """Use one existing public keyword suggestion, never a model-supplied bot or action."""
    if not enabled or attempt != 2 or not 0 <= time.time() - state.get("at", 0) < DAY:
        return default
    try:
        terms = search_terms.validated(state.get("terms"))
    except ValueError:
        return default
    protocols = (
        "vless",
        "wireguard",
        "openvpn",
        "vmess",
        "shadowsocks",
        "hysteria2",
        "vpn",
    )
    choices = []
    for term in terms:
        words = set(term.split())
        if "free" in words and words.intersection(
            ("trial", "trials", "provider", "providers")
        ):
            protocol = next((p for p in protocols if p in words), None)
            if protocol and protocol not in choices:
                choices.append(protocol)
    if not choices:
        return default
    return choices[(generation - 1) % len(choices)] + " trial"
