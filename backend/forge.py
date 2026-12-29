"""Rate-aware discovery for public catalogues. Cache only reviewed candidate paths."""

import time, json, re
from email.utils import parsedate_to_datetime
import httpx
from . import secure, ai_search, public_insights

HOSTS = ("gitlab.com", "codeberg.org")
records = {}


def wait_until(headers, failures, now):
    deadline = now + min(86400, 900 * 2 ** min(7, failures - 1))
    value = headers.get("retry-after", "").strip()
    try:
        prescribed = (
            now + int(value)
            if value.isdecimal()
            else parsedate_to_datetime(value).timestamp()
        )
        deadline = max(deadline, prescribed)
    except (TypeError, ValueError, OverflowError):
        pass
    for k in ("ratelimit-reset", "x-ratelimit-reset"):
        v = headers.get(k, "")
        if v.isdecimal() and len(v) <= 11:
            t = int(v)
            deadline = max(deadline, t if t >= 1000000000 else now + t)
    return int(deadline)


async def restore():
    for kind in HOSTS:
        records[kind] = await secure.read("catalog:" + kind) or {}


def stats():
    return {
        name: {k: v for k, v in records.get(name, {}).items() if k != "items"}
        for name in HOSTS
    }


async def search(c, kind, log):
    from .discovery import load, FREE, PAID, urls, suggest, clean

    state = records.setdefault(kind, {})
    now = int(time.time())
    items = {
        k: v
        for k, v in state.get("items", {}).items()
        if now - v[1] < 86400 and clean(k)
    }
    name = kind.partition(".")[0]
    for link, (repo, ts) in items.items():
        suggest(link, kind + " · " + repo)
    if state.get("next", 0) > now:
        log(name + " cached " + str(len(items)))
        return
    # Reserve before network I/O, including operator-forced refreshes.
    slot = state.get("slot", 0)
    state.update(next=now + 3600, attempt=now, slot=(slot + 1) % 24)
    try:
        await secure.save("catalog:" + kind, state)
        term = ai_search.catalog_term(
            kind, slot, ("free vpn", "free vless", "free clash", "free xray")[slot % 4]
        )
        state["term"] = term
        gitlab = kind == "gitlab.com"
        if gitlab:
            entries = json.loads(
                await load(
                    c,
                    "https://gitlab.com/api/v4/projects",
                    params={
                        "search": term,
                        "visibility": "public",
                        "per_page": 6,
                        "simple": "true",
                    },
                )
            )
        else:
            entries = json.loads(
                await load(
                    c,
                    "https://codeberg.org/api/v1/repos/search",
                    params={"q": term, "limit": 6},
                )
            )["data"]
        reviewed = attempted = 0
        for entry in entries:
            repo = entry.get("path_with_namespace" if gitlab else "full_name", "")
            branch = entry.get("default_branch") or "main"
            if (
                entry.get("private")
                or entry.get("archived")
                or entry.get("visibility", "public") != "public"
                or not re.fullmatch(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+){1,4}", repo)
                or not re.fullmatch(r"[a-zA-Z0-9_.-]+", branch)
                or ".." in branch + repo
                or PAID.search(entry.get("description") or "")
            ):
                continue
            if attempted >= 2:
                break
            attempted += 1
            root = (
                "https://"
                + kind
                + "/"
                + repo
                + ("/-/raw/" if gitlab else "/raw/branch/")
                + branch
                + "/"
            )
            try:
                text = await load(c, root + "README.md")
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    continue
                raise
            reviewed += 1
            if not public_insights.record(
                kind + "/" + repo, entry.get("description"), text
            ):
                continue
            if FREE.search(text[:3000]) and not PAID.search(text[:1000]):
                for link in urls(text, root)[:5]:
                    if link.startswith(root):
                        items[link] = [repo, now]
                        suggest(link, kind + " · " + repo)
        state.update(status="ok", reviewed=reviewed, success=now, failures=0)
        log(name + " reviewed " + str(reviewed))
    except Exception as exc:
        headers = {}
        reason = type(exc).__name__
        if isinstance(exc, httpx.HTTPStatusError):
            headers = exc.response.headers
            reason = (
                "rate_limit"
                if exc.response.status_code == 429
                else "http_" + str(exc.response.status_code)
            )
        n = state.get("failures", 0) + 1
        state.update(
            next=wait_until(headers, n, int(time.time())), failures=n, status=reason
        )
        log(name + " " + reason)
    state.update(items=dict(list(items.items())[-64:]), count=min(len(items), 64))
    try:
        await secure.save("catalog:" + kind, state)
    except Exception:
        log(name + " storage_unavailable")
