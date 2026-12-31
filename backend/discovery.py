"""Discover public catalogues without activating unreviewed operators or paying for trials."""

import asyncio, re, time, os, ssl, html, json
from urllib.parse import urlsplit, urljoin
import httpx
from . import secure, trials, forge, ai_search, public_insights, tg_metrics
from .telegram_source import rules

RAW = "https://raw.githubusercontent.com/"
# Fixed public subscriptions, never model-supplied URLs. Only the first feed
# advertises measured exit geography. Both still require our own exit check.
RU_FEEDS = (
    RAW + "0xRadikal/Free-v2ray-Configs/main/Countries/Russia.txt",
    RAW + "megaworld12345/cxua-proxy/main/Russia.txt",
)
MIRROR = RAW + "nikita29a/FreeProxyList/main/mirror/"
INDEX = RAW + "nikita29a/FreeProxyList/main/README.md"
PUBLIC = RAW + "MatinGhanbari/v2ray-configs/main/README.md"
FREE = re.compile("free|бесплат|пробн|public", re.I)
PAID = re.compile("premium|paid[ -]|buy |оплат|купить|платный тариф|продажа|[₽$]", re.I)
searches = [*tg_metrics.TRIAL_TERMS, "free vless", "впн", "vless", "vpn bot", "vless тест"]
custom_terms = []
queue = {}
blocked = set()
failures = {}
roots = set()
history = {}
last = 0
cursor = 0
telegram_stats = {}
ru_search_at = 0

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


async def search(sources, log, force=False, *, generate=None):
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
                global ru_search_at
                generated = (
                    await ai_search.refresh(generate, log, cursor) if generate else []
                )
                position = (
                    max(1, cursor - ai_search.state.get("first", 1) + 1)
                    if generated
                    else cursor
                )
                term = ai_search.select(position, custom_terms, generated)
                ru_mode = os.getenv("RADAR_RU_EXITS")
                focused = (ru_mode in ("1", "gemini")
                           and time.time() - ru_search_at >= 3600)
                if focused:
                    ru_search_at = int(time.time())
                    term, origin = ai_search.russian_term(
                        generated, cursor, scope=ru_mode == "gemini"
                    )
                    log("ru_search origin=" + origin)
                descriptions = {}
                tracking = origin != "default" if focused else term in generated
                if tracking:
                    log("gemini_query_selected")
                try:
                    doc = await load(
                        c,
                        "https://api.github.com/search/repositories",
                        params={
                            "q": term + " in:name,description,readme archived:false",
                            "sort": "updated",
                            "per_page": 12,
                        },
                    )
                    if tracking:
                        log("gemini_github_ok")
                    descriptions = {
                        x["full_name"]: x.get("description")
                        for x in json.loads(doc)["items"]
                    }
                    if focused:
                        log("ru_search repositories=" + str(len(descriptions)))
                    repos = [
                        (x["full_name"], x["default_branch"])
                        for x in json.loads(doc)["items"]
                        if not PAID.search(x.get("description") or "")
                    ]
                except Exception:
                    tracking = False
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

                additions = set()

                async def review(pair):
                    name, branch = pair
                    if not re.fullmatch(r"[\w.-]+/[\w.-]+", name) or not re.fullmatch(
                        r"[\w.-]+", branch
                    ):
                        return
                    url = RAW + name + "/" + branch + "/README.md"
                    try:
                        doc = await load(c, url)
                        if not public_insights.record(
                            name, descriptions.get(name), doc
                        ):
                            return
                        if not FREE.search(doc[:2500]) or PAID.search(doc[:750]):
                            return
                        for link in urls(doc, url)[:4]:
                            if (
                                link.startswith(RAW + name + "/")
                                and link not in sources
                            ):
                                known = link in queue
                                suggest(link, "GitHub · " + name)
                                if not known and link in queue:
                                    additions.add(link)
                    except Exception:
                        return

                # Rotate through more than the first five results without increasing load.
                start = (
                    ai_search.stats.get(term, {}).get("runs", 0) * 5 % len(repos)
                    if tracking and repos
                    else 0
                )
                await asyncio.gather(
                    *(review(pair) for pair in (repos[start:] + repos[:start])[:5])
                )
                if tracking:
                    ai_search.feedback(term, len(additions), int(time.time()))
                    log("gemini_candidates_" + str(len(additions)))

            async def telegram():
                from . import bot_partner

                if bot_partner.listed_only():
                    return
                if trials.state.get("phase") == "seeking" and not force:
                    return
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
                        tg_metrics.TRIAL_TERMS[
                            (
                                trials.state.get("round", 0)
                                + 4 * (trials.state.get("generation", 1) - 1)
                            )
                            % len(tg_metrics.TRIAL_TERMS)
                        ]
                        if trials.state.get("phase") == "seeking"
                        else searches[(cursor - 1) % len(searches)]
                    )
                    if trials.state.get("phase") == "seeking":
                        term = ai_search.trial_term(
                            trials.state.get("generation", 1),
                            trials.state.get("round", 0),
                            term,
                        )
                    elif ai_search.enabled and cursor % 2:
                        term = tg_metrics.choose(ai_search.state, cursor, term)
                    found = await asyncio.wait_for(secure.discover(term, skip), 30)
                    added = 0
                    for name, grant in found:
                        if name.casefold() in {
                            x.casefold() for x in [*sources, *blocked]
                        }:
                            continue
                        if (
                            grant
                            and trials.eligible(name)
                            and len(sources) < 20
                            and added == 0
                        ):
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

            if trials.state.get("phase") == "seeking" and force:
                await telegram()
                return
            await asyncio.gather(
                github(),
                *(forge.search(c, host, log) for host in forge.HOSTS),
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


def weighted_sample(keys, owners, count):
    """Prefer recently productive sources but keep exploration for new operators."""
    import random

    groups = {}
    for key in keys:
        groups.setdefault(owners.get(key, ""), []).append(key)
    result = []
    for group in groups.values():
        random.shuffle(group)
    while groups and len(result) < count:
        names = list(groups)
        weights = []
        for name in names:
            h = history.get(name, {})
            score = (h.get("passed", 0) + 1) / (h.get("tested", 0) + 2)
            weights.append((0.2 + score) / (1 + h.get("strikes", 0)))
        chosen = random.choices(names, weights=weights, k=1)[0]
        result.append(groups[chosen].pop())
        if not groups[chosen]:
            del groups[chosen]
    return result
