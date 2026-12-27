"""Discover public catalogues without activating unreviewed operators or paying for trials."""

import asyncio, re, time, os, ssl, html, json
from urllib.parse import urlsplit, urljoin
import httpx
from . import secure, trials
from .telegram_source import rules

RAW = "https://raw.githubusercontent.com/"
MIRROR = RAW + "nikita29a/FreeProxyList/main/mirror/"
INDEX = RAW + "nikita29a/FreeProxyList/main/README.md"
PUBLIC = RAW + "MatinGhanbari/v2ray-configs/main/README.md"
FREE = re.compile("free|бесплат|пробн|public", re.I)
PAID = re.compile("premium|paid[ -]|buy |оплат|купить|платный тариф|продажа|[₽$]", re.I)
searches = [
    "vpn пробный",
    "free vpn configs",
    "бесплатные конфиги vpn",
    "free vless",
    "бесплатный vpn бот",
    "free vpn trial",
    "vpn trial",
    "впн бесплатно",
]
queue = {}
blocked = set()
failures = {}
roots = set()
history = {}
last = 0
cursor = 0
telegram_stats = {}
retry_at = {}
lock = asyncio.Lock()


def clean(link):
    try:
        u = urlsplit(link)
        return (
            len(link) <= 380
            and u.scheme == "https"
            and u.hostname
            and u.netloc == u.hostname
            and not u.fragment
            and not u.query
            and ".." not in link
            and re.fullmatch(r"[a-zA-Z0-9./_-]+", u.path)
            and not PAID.search(link)
            and not re.search("token|secret|password|/user/", link, re.I)
        )
    except Exception:
        return False


def urls(text, base):
    links = []
    for x in re.findall(
        r'https://[^\s"\'<>\]\)]+|(?<=href=")/[a-zA-Z0-9._/-]+', html.unescape(text)
    ):
        x = urljoin(base, x)
        x = re.sub(
            r"https://github.com/([\w.-]+/[\w.-]+)/(?:raw|blob)/(?:refs/heads/)?",
            RAW + r"\1/",
            x,
        )
        if (
            clean(x)
            and (
                x.endswith(
                    (".txt", ".list", ".sub", ".base64", ".yaml", ".yml", ".json")
                )
                or "/sub/" in x
            )
            and x not in links
        ):
            links.append(x)
        if len(links) >= 80:
            break
    return links


async def load(c, url, **kwargs):
    async with c.stream("GET", url, **kwargs) as r:
        r.raise_for_status()
        b = bytearray()
        async for chunk in r.aiter_bytes():
            b.extend(chunk)
            if len(b) > 1200000:
                raise ValueError("index_size")
        return b.decode("utf-8", errors="replace")


def suggest(link, origin):
    if (
        link.startswith(("bot:", "channel:"))
        and link not in queue
        and len(queue) >= 180
    ):
        queue.pop(next(iter(queue)))
    if link not in blocked and (len(queue) < 180 or link in queue):
        queue[link] = {"source": link, "from": origin, "seen": int(time.time())}


async def search(sources, log, force=False):
    global last, cursor
    if lock.locked() or (not force and time.time() - last < 850):
        return
    async with lock:
        last = int(time.time())
        cursor += 1
        async with httpx.AsyncClient(
            timeout=9, verify=ssl.create_default_context(), follow_redirects=False
        ) as c:

            async def index(u):
                try:
                    doc = await load(c, u)
                    for link in urls(doc, u):
                        if (
                            link in blocked
                            or link in sources
                            or (
                                u in roots
                                and not link.startswith(u.rsplit("/", 1)[0] + "/")
                            )
                        ):
                            continue
                        if (
                            link.startswith(MIRROR)
                            and u == INDEX
                            and re.fullmatch(r"[0-9]{1,3}\.txt", link[len(MIRROR) :])
                            and sum(s.startswith(MIRROR) for s in sources) < 5
                        ):
                            sources.append(link)
                        elif (
                            u in roots
                            and link.startswith(u.rsplit("/", 1)[0] + "/")
                            and len(sources) < 20
                        ):
                            sources.append(link)
                        else:
                            suggest(link, "Каталог " + urlsplit(u).hostname)
                except Exception as e:
                    log("index " + type(e).__name__)

            async def github():
                try:
                    doc = await load(
                        c,
                        "https://api.github.com/search/repositories",
                        params={
                            "q": "free vless subscription in:name,description,readme archived:false",
                            "sort": "updated",
                            "per_page": 12,
                        },
                    )
                    repos = [
                        (x["full_name"], x["default_branch"])
                        for x in json.loads(doc)["items"]
                        if not PAID.search(x.get("description") or "")
                    ]
                except Exception:
                    try:
                        doc = await load(c, "https://github.com/topics/free-vpn")
                        repos = [
                            (v, "HEAD")
                            for v in dict.fromkeys(
                                re.findall(r'href="/([\w.-]+/[\w.-]+)"', doc)
                            )
                            if not v.startswith(
                                (
                                    "topics/",
                                    "sponsors/",
                                    "collections/",
                                    "features/",
                                    "orgs/",
                                    "marketplace/",
                                )
                            )
                        ]
                    except Exception as e:
                        log("github " + type(e).__name__)
                        return

                async def review(pair):
                    name, branch = pair
                    if not re.fullmatch(r"[\w.-]+/[\w.-]+", name) or not re.fullmatch(
                        r"[\w.-]+", branch
                    ):
                        return
                    url = RAW + name + "/" + branch + "/README.md"
                    try:
                        doc = await load(c, url)
                        if not FREE.search(doc[:2500]) or PAID.search(doc[:750]):
                            return
                        for link in urls(doc, url)[:4]:
                            if link.startswith(RAW + name + "/"):
                                suggest(link, "GitHub · " + name)
                    except Exception:
                        return

                await asyncio.gather(*(review(pair) for pair in repos[:5]))

            async def forge(kind):
                if retry_at.get(kind, 0) > time.time():
                    return
                gitlab = kind == "gitlab.com"
                try:
                    term = ("free vpn", "free vless", "free clash", "free xray")[
                        (cursor - 1) % 4
                    ]
                    if gitlab:
                        doc = json.loads(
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
                        doc = json.loads(
                            await load(
                                c,
                                "https://codeberg.org/api/v1/repos/search",
                                params={"q": term, "limit": 6},
                            )
                        )["data"]
                    reviewed = 0
                    for entry in doc:
                        repo = entry.get(
                            "path_with_namespace" if gitlab else "full_name", ""
                        )
                        branch = entry.get("default_branch") or "main"
                        if (
                            entry.get("private")
                            or entry.get("archived")
                            or not re.fullmatch(
                                r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+){1,4}", repo
                            )
                            or not re.fullmatch(r"[a-zA-Z0-9_.-]+", branch)
                            or ".." in branch + repo
                        ):
                            continue
                        if PAID.search(entry.get("description") or ""):
                            continue
                        root = (
                            "https://"
                            + kind
                            + "/"
                            + repo
                            + ("/-/raw/" if gitlab else "/raw/branch/")
                            + branch
                            + "/"
                        )
                        reviewed += 1
                        try:
                            text = await load(c, root + "README.md")
                            if FREE.search(text[:3000]) and not PAID.search(
                                text[:1000]
                            ):
                                for link in urls(text, root)[:5]:
                                    if link.startswith(root):
                                        suggest(link, kind + " · " + repo)
                        except Exception:
                            pass
                        if reviewed >= 3:
                            break
                    log(
                        ("gitlab" if gitlab else "codeberg")
                        + " reviewed "
                        + str(reviewed)
                    )
                except Exception as exc:
                    if (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code == 429
                    ):
                        wait = exc.response.headers.get("retry-after", "")
                        retry_at[kind] = time.time() + max(
                            3600, int(wait) if wait.isdecimal() and len(wait) < 9 else 0
                        )
                        log(("gitlab" if gitlab else "codeberg") + " rate_limit")
                    else:
                        log(
                            ("gitlab" if gitlab else "codeberg")
                            + " "
                            + type(exc).__name__
                        )

            async def telegram():
                if not secure.session or trials.state.get("phase") in (
                    "checking",
                    "held",
                    "paused",
                    "expired",
                ):
                    return
                try:
                    skip = {x.casefold() for x in [*sources, *blocked]}
                    term = (
                        [
                            "vpn trial",
                            "бесплатный vpn бот",
                            "free vpn trial",
                            "vpn пробный",
                        ][(cursor - 1) % 4]
                        if trials.state.get("phase") == "seeking"
                        else searches[(cursor - 1) % len(searches)]
                    )
                    found = await asyncio.wait_for(secure.discover(term, skip), 30)
                    added = 0
                    for name, grant in found:
                        if name.casefold() in {
                            x.casefold() for x in [*sources, *blocked]
                        }:
                            continue
                        if grant and trials.eligible(name) and len(sources) < 20:
                            rules[name] = grant
                            sources.append(name)
                            added += 1
                        else:
                            suggest(name, "Telegram · требуется разрешение на раздачу")
                    bots = sum(n.startswith("bot:") for n, _ in found)
                    telegram_stats.update(
                        at=int(time.time()),
                        term=term,
                        bots=bots,
                        channels=len(found) - bots,
                        added=added,
                    )
                    log(
                        f"telegram_search session={secure.current} bots={bots} channels={len(found)-bots} added={added} trial={trials.state['phase']}"
                    )
                except Exception as e:
                    log("telegram_search " + type(e).__name__)

            await asyncio.gather(
                github(),
                forge("gitlab.com"),
                forge("codeberg.org"),
                telegram(),
                *(index(u) for u in [INDEX, PUBLIC, *sorted(roots)[:5]]),
            )
            for src in sources:
                queue.pop(src, None)
            log("discovery " + str(len(queue)))


def mark(source, ok):
    h = history.setdefault(
        source,
        {"fetches": 0, "read": 0, "passed": 0, "tested": 0, "strikes": 0, "until": 0},
    )
    h["fetches"] += 1
    h["read"] += int(ok)
    h["strikes"] = 0 if ok else h["strikes"] + 1
    h["until"] = (
        int(time.time()) + min(86400, 1800 * 2 ** min(h["strikes"] - 3, 5))
        if h["strikes"] >= 3
        else 0
    )


def summary(s, info):
    h = history.get(s, {})
    return dict(
        info.get(s, {}),
        **h,
        quality=round(100 * h["passed"] / h["tested"]) if h.get("tested") else None,
    )
