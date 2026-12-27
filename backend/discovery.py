"""Discover public catalogues without activating unreviewed operators or paying for trials."""

import asyncio, re, time, os, ssl, html, json
from urllib.parse import urlsplit, urljoin
import httpx
from . import secure

RAW = "https://raw.githubusercontent.com/"
MIRROR = RAW + "nikita29a/FreeProxyList/main/mirror/"
INDEX = RAW + "nikita29a/FreeProxyList/main/README.md"
PUBLIC = RAW + "MatinGhanbari/v2ray-configs/main/README.md"
FREE = re.compile("free|бесплат|пробн|public", re.I)
PAID = re.compile("premium|paid[ -]|buy |оплат|купить|платный тариф|продажа|[₽$]", re.I)
searches = [
    "free vpn configs",
    "бесплатные конфиги vpn",
    "free vless",
    "бесплатный vpn бот",
    "free vpn trial",
]
queue = {}
blocked = set()
failures = {}
roots = set()
history = {}
last = 0
cursor = 0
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
            and (x.endswith((".txt", ".list", ".sub", ".base64")) or "/sub/" in x)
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
                        if link in blocked or link in sources:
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

            async def telegram():
                if not secure.session:
                    return
                try:
                    for name in await asyncio.wait_for(
                        secure.discover(searches[(cursor - 1) % len(searches)]), 24
                    ):
                        suggest(name, "Telegram")
                except Exception as e:
                    log("telegram_search " + type(e).__name__)

            await asyncio.gather(
                github(),
                telegram(),
                *(index(u) for u in [INDEX, PUBLIC, *sorted(roots)[:5]])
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
        quality=round(100 * h["passed"] / h["tested"]) if h.get("tested") else None
    )
