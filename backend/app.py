import asyncio, time, os, re, sqlite3, json, hmac, collections, logging, ssl, shutil, statistics, ipaddress
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse
import httpx
from .protocols import parse, identity, resolve
from .daily import calendar
from tools.catalog_check import classify as classify_cascade
from .probe import probe, trace, XR
from .telegram_source import box, messages, rules
from . import (
    ai_search,
    cascade,
    tg_metrics,
    bot_formats,
    ios,
    search_terms,
    individual,
    public_insights,
    bot_partner,
)
from . import (
    forge,
    secure,
    discovery as discover,
    wireguard,
    trials,
    adapters,
    subscription,
)
from fastapi.exceptions import RequestValidationError
from starlette.responses import Response
import secrets

edge = os.getenv("RADAR_EDGE") == "1"
gemini_key = os.environ.pop("GEMINI_API_KEY", "").strip() if not edge else ""
gemini_next = 0.0
gemini_allowed = bool(gemini_key and os.getenv("GEMINI_AUTO") == "1" and not edge)
ai_search.enabled = gemini_allowed
full = collections.deque()
progress = {"done": 0, "total": 0}
owners = {}
cascade_hints = set()
scan_generation = 0
checks = collections.deque(maxlen=240)
gate = asyncio.Semaphore(3)
autofind = True

logging.basicConfig(level=logging.WARNING)
logging.getLogger("telethon").setLevel(logging.CRITICAL)
clock = lambda: int(time.time())
DB = sqlite3.connect(os.getenv("DB_PATH", "radar.db"))
DB.executescript(
    """CREATE TABLE IF NOT EXISTS cache (id text primary key, checked integer, payload blob);
CREATE TABLE IF NOT EXISTS stats (id text primary key,ok integer,total integer);
CREATE TABLE IF NOT EXISTS prefs (k text primary key,v text);"""
)


def put(k, v):
    with DB:
        DB.execute("insert or replace into prefs values(?,?)", (k, json.dumps(v)))


def get(k, default):
    row = DB.execute("select v from prefs where k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


settings = get("intervals", dict(discover=900, recheck=300))
# Only explicitly shared public feeds. Additional sources require operator confirmation.
sources = get(
    "sources",
    [
        "https://raw.githubusercontent.com/nikita29a/FreeProxyList/main/mirror/1.txt",
        "https://raw.githubusercontent.com/nikita29a/FreeProxyList/main/mirror/2.txt",
    ],
)
hosts = {
    "raw.githubusercontent.com",
    "gitlab.com",
    "codeberg.org",
    *os.getenv("FEED_HOSTS", "").lower().split(","),
}
pool = {}
info = {}
events = collections.deque(maxlen=100)
counts = collections.Counter()
signals = asyncio.Event()
pending = {"discover"}
last = 0
stage = "startup"
attempts = max(1, min(48, int(os.getenv("BATCH", "12"))))


def log(label):
    events.appendleft([clock(), label])
    logging.warning("radar %s", label)


def reason(exc):
    s = str(exc)
    return (
        s
        if re.fullmatch("[a-z_]{1,32}", s) and type(exc) == ValueError
        else type(exc).__name__
    )


def valid(s):
    if re.fullmatch("(?:channel|bot):[A-Za-z0-9_]{4,32}", s):
        return True
    u = urlsplit(s)
    if u.hostname in ("gitlab.com", "codeberg.org") and (
        not discover.clean(s)
        or ("/-/raw/" if u.hostname == "gitlab.com" else "/raw/branch/") not in u.path
    ):
        return False
    return (
        u.scheme == "https"
        and u.hostname in hosts
        and u.hostname
        and not u.username
        and u.port in (443, None)
        and not u.query
        and not u.fragment
    )


async def feed_text(src, blocks):
    # Only the two built-in line feeds can be sampled at a record boundary.
    # Never truncate a manifest, structured subscription or unreviewed feed.
    line_feed = src in (discover.MIRROR + "1.txt", discover.MIRROR + "2.txt")
    limit = 4_000_000 if line_feed else 8_000_000
    buf = bytearray()
    async for chunk in blocks:
        if len(buf) + len(chunk) > limit:
            if not line_feed:
                raise ValueError("size")
            buf.extend(chunk[: limit - len(buf)])
            last = buf.rfind(b"\n")
            if last <= 0 or not re.match(
                rb"(?:vless|vmess|trojan|ss|hysteria2|hy2)://", buf
            ):
                raise ValueError("size")
            del buf[last + 1 :]
            break
        buf.extend(chunk)
    return buf.decode("utf-8-sig")


async def fetch(src):
    if not valid(src):
        raise ValueError("source")
    if not src.startswith("https:"):
        if src.startswith("bot:"):
            raise ValueError("private_source")
        return await messages(src, False), 0
    async with httpx.AsyncClient(
        verify=ssl.create_default_context(), timeout=15, follow_redirects=False
    ) as c:
        async with c.stream("GET", src) as r:
            r.raise_for_status()
            forkey = dict(
                re.findall(
                    r"(expire|upload|download|total)=(\d+)",
                    r.headers.get("subscription-userinfo", ""),
                )
            )
            exp = int(forkey.get("expire", 0))
            if exp and exp <= clock():
                raise ValueError("expired")
            if int(forkey.get("total", 0)) and int(forkey.get("download", 0)) + int(
                forkey.get("upload", 0)
            ) >= int(forkey["total"]):
                raise ValueError("exhausted")
            return await feed_text(src, r.aiter_bytes(chunk_size=65536)), exp


def subscription_links(text):
    # Only directories dedicated to public subscriptions can be enabled.
    # Never follow an arbitrary link from a bot or channel.
    prefixes = tuple(
        p
        for p in os.environ.get("PUBLIC_FEED_PREFIXES", "").split(",")
        if p.endswith("/") and valid(p) and len(urlsplit(p).path) > 1
    )
    found = []
    if not prefixes:
        return found
    for link in re.findall(r'https://[^<>"\s]+', text):
        if (
            link.startswith(prefixes)
            and len(link) < 400
            and re.fullmatch(r"https://[a-zA-Z0-9.-]+/[a-zA-Z0-9_./-]+", link)
            and ".." not in link
            and valid(link)
            and link not in found
        ):
            found.append(link)
            if len(found) == 3:
                break
    return found


class PublicBatch(dict):
    """Hints are process-local IDs. They never reach credentials, logs, caches or the API."""

    def __init__(self, nodes, expiry, hints):
        super().__init__((k, (v, expiry)) for k, v in nodes.items())
        self.hints = hints


async def source(s, nested=False):
    for i in range(2):
        try:
            data, expiry = await asyncio.wait_for(fetch(s), 35)

            hints = set()
            public = not nested and s.startswith("https://")
            parsed, compatibility = await asyncio.to_thread(
                adapters.inspect_feed, data, ru_hints=hints if public else None
            )
            if public and s in discover.RU_FEEDS:
                hints.update(k for k, n in parsed.items() if n["proto"] == "vless"
                             and n.get("network") in ("tcp", "raw"))
                log(f"ru_feed parsed={len(parsed)} vless={len(hints)}")
            records = PublicBatch(parsed, expiry, hints)
            bad = compatibility["rejected"] + compatibility["unsupported"]
            if nested:
                return records
            if s.startswith(("bot:", "channel:")):
                for link in subscription_links(data):
                    records.update(await source(link, nested=True))
            info[s] = dict(
                candidates=len(records), invalid=bad, time=clock(), status="ok",
                compatibility=compatibility
            )
            return records
        except Exception as e:
            if not i and isinstance(e, (TimeoutError, httpx.TransportError)):
                await asyncio.sleep(1)
                continue
            if not nested:
                info[s] = dict(status=reason(e), time=clock())
            log("source " + reason(e))
            return {}


def live():
    cutoff = clock() - min(360, settings["recheck"] + 60)
    answer = []
    for k, t, b in DB.execute("select * from cache where checked>?", (cutoff,)):
        try:
            value = json.loads(box().decrypt(b))
            if any(flag in value for flag in ("individual", "trial", "private")):
                continue
            if value.get("dnsLoss") is None or value["dnsLoss"] >= 1:
                continue
            if k in pool:
                end = pool[k][1]
                if end:
                    value["expires"] = min(value["expires"] or end, end)
            if not value["expires"] or value["expires"] > clock():
                answer.append(value)
        except Exception:
            continue
    return answer


async def collect(s):
    if discover.history.get(s, {}).get("until", 0) > clock():
        info[s] = {"status": "paused"}
        return {}
    async with gate:
        records = await source(s)
        discover.mark(s, bool(records))
        state = info.get(s, {})
        if state.get("status") == "ok":
            if not records:
                calendar.add("source_empty")
            elif state.get("compatibility", {}).get("status") == "partial":
                calendar.add("source_partial")
            else:
                calendar.add("source_ok")
        elif state.get("status") in ("expired", "exhausted"):
            calendar.add("source_" + state["status"])
        else:
            calendar.add("source_error")
        if not records and info[s].get("status") == "ok":
            info[s]["status"] = "empty"
        return records


def snapshot_stats():
    # Persist bounded counters only. Public reports already have a separate encrypted cache.
    return DB.execute(
        "select id,ok,total from stats where total>0 and ok between 0 and total "
        "order by (ok>0) desc, rowid desc limit 2048"
    ).fetchall()


def restore_stats(saved):
    rows = saved.get("node_stats")
    if not isinstance(rows, list):
        return
    with DB:
        for row in rows[:2048]:
            if not isinstance(row, (list, tuple)) or len(row) != 3:
                continue
            key, ok, total = row
            if not (isinstance(key, str) and re.fullmatch("[0-9a-f]{32}", key)
                    and type(ok) is int and type(total) is int
                    and 0 <= ok <= total < 2**63 and total > 0):
                continue
            DB.execute(
                "insert into stats values(?,?,?) on conflict(id) do update "
                "set ok=excluded.ok,total=excluded.total where stats.total<excluded.total",
                (key, ok, total),
            )


async def persist():
    await secure.save(
        "operator",
        dict(
            sources=sources,
            settings=settings,
            rules=rules,
            blocked=list(discover.blocked),
            history=discover.history,
            roots=list(discover.roots),
            autofind=autofind,
            checks=list(checks),
            node_stats=snapshot_stats(),
            cursor=discover.cursor,
            custom_terms=discover.custom_terms,
            term_stats=ai_search.stats,
            tg_metrics=tg_metrics.snapshot(),
            telegram_partners=bot_partner.directory,
            last_good=dict(sorted(last_good.items(), key=lambda pair: -pair[1])[:96]),
            gemini_auto=ai_search.enabled if gemini_allowed else None,
            public_cache=[
                [owners[row["id"]], row]
                for row in live()
                if owners.get(row["id"]) in sources
                and not owners[row["id"]].startswith("bot:")
            ][:48],
        ),
    )


async def check(key, direct):
    if key not in pool:
        return
    n, expiry = pool[key]
    if expiry and expiry <= clock():
        pool.pop(key, None)
        DB.execute("delete from cache where id=?", (key,))
        DB.commit()
        return
    try:
        report = await asyncio.wait_for(probe(n, direct), 24)
        if key not in pool:
            return
        good = 1
    except Exception as e:
        error = reason(e)
        counts[error] += 1
        good = 0
    calendar.probe(None if good else error)
    if good:
        retry_after.pop(key, None)
        last_good[key] = clock()
        if len(last_good) > 192:
            last_good.pop(min(last_good, key=last_good.get))
    else:
        last_good.pop(key, None)
        retry_after[key] = clock() + 1200
    name = owners.get(key)
    if name in discover.RU_FEEDS:
        result = ("ru" if report.get("country") == "RU" else "other") if good else error
        log(f"ru_check protocol={n['proto']} result={result}")
    if name in discover.history:
        h = discover.history[name]
        h["tested"] += 1
        h["passed"] += good
    checks.appendleft(
        dict(
            id=key[:10],
            checked=clock(),
            protocol=n["proto"],
            status="ok" if good else error,
            mbps=report["mbps"] if good else None,
            latency=report["latency"] if good else None,
        )
    )
    with DB:
        DB.execute(
            "insert into stats values(?,?,1) on conflict(id) do update set total=total+1,ok=ok+excluded.ok",
            (key, good),
        )
        if not good:
            DB.execute("delete from cache where id=?", (key,))
            return
        win, total = DB.execute(
            "select ok,total from stats where id=?", (key,)
        ).fetchone()
        report.update(id=key, expires=expiry, history=round(win / total, 3))
        DB.execute(
            "insert or replace into cache values(?,?,?)",
            (key, report["checked"], box().encrypt(json.dumps(report).encode())),
        )


# Failed probes are never advertised. Keep them out of the next exploration batches.
retry_after = {}
last_good = {}


def restore_hints(saved, now):
    # Hints are IDs only. A fresh feed must still contain the node and a new probe must pass.
    for key, at in saved.get("last_good", {}).items():
        if re.fullmatch("[0-9a-f]{32}", key) and 0 <= now - at < 86400:
            last_good[key] = at
    for origin, report in saved.get("public_cache", []):
        if (
            origin in sources
            and origin.startswith("https://")
            and not any(flag in report for flag in ("individual", "trial", "private"))
            and 0 <= now - report["checked"] < 86400
        ):
            last_good[report["id"]] = report["checked"]


def merge_source(name, records, now, limit=30000):
    """Merge hints from public duplicates without changing credentials or ownership."""
    for key, value in records.items():
        if len(pool) >= limit:
            break
        if key not in pool:
            pool[key], owners[key] = value, name
    if not isinstance(records, PublicBatch) or not name.startswith("https://"):
        return
    # Also consider a duplicate after the pool filled. Never extend either TTL.
    for key in records.hints:
        if key not in pool or not owners.get(key, "").startswith("https://"):
            continue
        node, expiry = records[key]
        original, end = pool[key]
        if (original == node and (not expiry or expiry > now) and (not end or end > now)
                and node.get("proto") == "vless" and node.get("network") in ("tcp", "raw")
                and (node.get("flow") or "") in ("", "xtls-rprx-vision")):
            cascade_hints.add(key)


def cascade_hosts(verified, now):
    served = set()
    for row in verified:
        if row.get("country") != "RU":
            continue
        try:
            if classify_cascade(row, now) == "ru":
                served.add(row["node"]["host"])
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        if len(served) >= 2:
            break
    return served


def cascade_priority(free, verified, now, budget):
    """Reserve up to two existing slots for separate RU hosts, including a spare."""
    if budget < 4 or not cascade_hints:
        return []
    served = cascade_hosts(verified, now)
    if len(served) >= 2:
        return []
    # Don't give a host extra priority for publishing many UUIDs or ports.
    # Other records remain available to the ordinary weighted sampler.
    representatives = {}
    def priority(key):
        owner = owners.get(key)
        return discover.RU_FEEDS.index(owner) if owner in discover.RU_FEEDS else len(discover.RU_FEEDS)

    for key in sorted(free.intersection(cascade_hints), key=priority):
        node = pool[key][0]
        host = (node.get("host") or key).lower()
        if host not in served:
            representatives.setdefault(host, key)
    if not representatives:
        return []
    slots = min(2 - len(served), budget // 3)
    keys = list(representatives.values())
    # Give each dedicated feed a chance before taking a second host from one.
    dedicated = [k for k in keys if owners.get(k) in discover.RU_FEEDS]
    first = {}
    for k in dedicated:
        first.setdefault(owners[k], k)
    preferred = list(dict.fromkeys([*first.values(), *dedicated]))[:slots]
    if len(preferred) == slots:
        return preferred
    return preferred + discover.weighted_sample(
        [k for k in keys if k not in preferred], owners, slots - len(preferred)
    )


def next_batch(now, verified, budget, force=False):
    interval = min(300, settings["recheck"])
    live_keys = {x["id"] for x in verified}
    due = [
        x["id"]
        for x in sorted(verified, key=lambda x: x["checked"])
        if x["id"] in pool and (force or now - x["checked"] >= max(1, interval - 55))
    ]
    available = {
        k
        for k, record in pool.items()
        if k not in live_keys
        and now >= retry_after.get(k, 0)
        and (not record or not record[1] or record[1] > now)
    }
    # Dedicate at least half the slots to new candidates even when old winners fail.
    previous = sorted(
        (k for k in available if 0 <= now - last_good.get(k, -86400) < 86400),
        key=last_good.get,
        reverse=True,
    )
    winners = list(
        dict.fromkeys(
            previous
            + [
                k
                for k, in DB.execute(
                    "select id from stats where ok>0 order by ok*1.0/total desc,ok desc"
                )
                if k in available
            ]
        )
    )[: budget // 2]
    free = available.difference(winners)
    priority = cascade_priority(free, verified, now, budget)
    free.difference_update(priority)
    fresh = discover.weighted_sample(
        list(free), owners, budget - len(winners) - len(priority)
    )
    return due, winners[:1] + priority + winners[1:] + fresh


def probe_order(due, fresh, verified, now, budget):
    """Keep the oldest renewal and a missing cascade leg in the first two lanes."""
    served = cascade_hosts(verified, now)
    slots = min(2 - len(served), budget // 3) if budget >= 4 else 0
    urgent = []
    for key in fresh:
        if len(urgent) >= slots:
            break
        if key not in cascade_hints or key not in pool:
            continue
        host = (pool[key][0].get("host") or key).lower()
        if host not in served:
            urgent.append(key)
            served.add(host)
    # Prioritise only already scheduled candidates. Never add a retry here.
    return list(dict.fromkeys(due[:1] + urgent + due[1:] + fresh))


async def check_queue(todo, direct, *, bounded, generation=None):
    """Finish the current pair on cancellation. Each probe has its own timeout."""
    deadline = time.monotonic() + 45
    count = 0
    for i in range(0, len(todo), 2):
        if generation is not None and generation != scan_generation:
            break
        if bounded and time.monotonic() >= deadline:
            break
        batch = todo[i:i + 2]
        await asyncio.gather(*(check(k, direct) for k in batch))
        count += len(batch)
    return count


async def run():
    global stage, last
    gather = verify = 0
    while True:
        try:
            generation = scan_generation
            actions = pending.copy()
            pending.clear()
            signals.clear()
            if clock() >= gather or actions.intersection({"discover", "search", "all"}):
                stage = "sources"
                # After a cold boot first validate known public feeds, then discover new ones.
                fast_boot = (
                    not last
                    and bool(last_good)
                    and not live()
                    and not pool
                    and "search" not in actions
                )
                if not fast_boot and (autofind or "search" in actions):
                    await discover.search(
                        sources,
                        log,
                        "search" in actions,
                        generate=(
                            (lambda: query_suggestions(daily=True))
                            if autofind and gemini_allowed and ai_search.enabled
                            else None
                        ),
                    )
                current = sorted(
                    (n for n in sources if not n.startswith("bot:")),
                    key=lambda n: (n not in discover.RU_FEEDS,
                                   discover.history.get(n, {}).get("strikes", 0)),
                )
                sets = await asyncio.gather(*(collect(s) for s in current))
                retry_after_copy = {k: t for k, t in retry_after.items() if t > clock()}
                retry_after.clear()
                retry_after.update(retry_after_copy)
                pool.clear()
                owners.clear()
                cascade_hints.clear()
                for name, result in zip(current, sets):
                    if name not in sources:
                        continue
                    merge_source(name, result, clock())
                try:
                    pool.update(wireguard.nodes())
                except Exception as e:
                    log("wireguard " + reason(e))
                if "all" in actions and generation == scan_generation:
                    full.clear()
                    full.extend(pool)
                    progress.update(done=0, total=len(full))
                with DB:
                    for (k,) in DB.execute("select id from cache").fetchall():
                        if k not in pool:
                            DB.execute("delete from cache where id=?", (k,))
                gather = clock() + (45 if fast_boot else settings["discover"])
                verify = 0
            if clock() >= verify or actions or full:
                stage = "testing"
                regular = clock() >= verify or bool(actions)
                if regular:
                    counts.clear()
                    verify = clock() + min(60, settings["recheck"])
                with DB:
                    DB.execute(
                        "delete from cache where checked<?",
                        (clock() - settings["recheck"] - 60,),
                    )
                if pool:
                    async with httpx.AsyncClient(
                        verify=ssl.create_default_context(), timeout=8
                    ) as c:
                        direct, _ = await trace(c)
                    if generation != scan_generation:
                        actions.discard("all")
                    verified = live()
                    budget = attempts if len(verified) < 8 else min(6, attempts)
                    due, fresh = next_batch(
                        clock(), verified, budget, bool(actions - {"discover"})
                    )
                    scanning = bool(full)
                    if scanning:
                        fresh = []
                        for _ in range(min(attempts, len(full))):
                            k = full.popleft()
                            if k in pool and k not in due:
                                fresh.append(k)
                            progress["done"] += 1
                        if not full:
                            progress["done"] = progress["total"]
                    todo = probe_order(due, fresh, verified, clock(), budget)
                    checked = await check_queue(
                        todo, direct, generation=generation if scanning else None,
                        bounded=not scanning and not actions.intersection({"check", "all"}),
                    )
                    if not live():
                        verify = min(verify, clock() + 15)
                    log("checks " + str(checked) + " failures " + str(dict(counts)))
                last = clock()
                if regular:
                    try:
                        await persist()
                    except Exception:
                        calendar.add("storage_error")
                        log("storage_unavailable")
                if not pool:
                    full.clear()
            stage = "idle"
            try:
                await asyncio.wait_for(
                    signals.wait(), 2 if full else max(1, min(gather, verify) - clock())
                )
            except TimeoutError:
                pass
        except Exception as e:
            stage = "error"
            calendar.add("cycle_error")
            log("cycle " + reason(e))
            await asyncio.sleep(20)


@asynccontextmanager
async def life(_):
    global autofind
    await secure.init(DB)
    await trials.load()
    await forge.restore()
    saved = await secure.read("operator")
    if saved:
        sources[:] = saved["sources"]
        settings.update(saved["settings"])
        restore_hints(saved, clock())
        restore_stats(saved)
        tg_metrics.restore(saved.get("tg_metrics", {}))
        rules.update(saved["rules"])
        discover.cursor = saved.get("cursor", 0)
        ai_search.stats.update(saved.get("term_stats", {}))
        bot_partner.directory.update(saved.get("telegram_partners", {}))
        try:
            discover.custom_terms[:] = search_terms.validated(
                saved.get("custom_terms", [])
            )
        except ValueError:
            log("invalid_search_terms")
        discover.blocked.update(saved["blocked"])
        discover.roots.update(saved["roots"])
        discover.history.update(saved["history"])
        checks.extend(saved["checks"])
        autofind = saved["autofind"]
        if saved.get("gemini_auto") is False:
            ai_search.enabled = False
        with DB:
            for origin, report in saved.get("public_cache", []):
                if (
                    origin not in sources
                    or origin.startswith("bot:")
                    or any(
                        flag in report for flag in ("individual", "trial", "private")
                    )
                    or not 0 <= clock() - report["checked"] < min(360, settings["recheck"] + 60)
                ):
                    continue
                if report.get("expires") and report["expires"] <= clock():
                    continue
                owners[report["id"]] = origin
                DB.execute(
                    "insert or replace into cache values(?,?,?)",
                    (
                        report["id"],
                        report["checked"],
                        box().encrypt(json.dumps(report).encode()),
                    ),
                )
    if os.getenv("RADAR_RU_EXITS") in ("1", "gemini"):
        for feed in discover.RU_FEEDS:
            if feed not in sources and feed not in discover.blocked and len(sources) < 20:
                sources.append(feed)
    if not edge:
        direct = os.environ.pop("RADAR_DIRECT_REQUEST", "")
        if direct:
            from . import seven

            try:
                started = await seven.schedule(direct, sources, rules, persist)
                log("trial_direct_requested" if started else "trial_direct_skipped")
            except Exception:
                log("trial_direct_error")
        ticket = os.environ.pop("RADAR_TRIAL_ONCE", "")
        if ticket:
            try:
                started = await trials.operator_request(ticket)
                log("trial_requested" if started else "trial_skipped")
            except Exception:
                log("trial_storage_error")
    reporter = None if edge else asyncio.create_task(calendar.worker(secure))
    t = asyncio.create_task(run())
    private = asyncio.create_task(
        subscription.worker(sources, trial_links, log, persist)
    )
    try:
        yield
    finally:
        t.cancel()
        private.cancel()
        await asyncio.gather(t, private, return_exceptions=True)
        if reporter:
            reporter.cancel()
            await asyncio.gather(reporter, return_exceptions=True)
        await secure.discard()
        if secure.remote:
            await secure.remote.aclose()


app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
limits = {}


@app.middleware("http")
async def headers(req, call_next):
    if edge and (
        req.url.path.startswith("/admin") or req.url.path in ("/v1/trial", "/v2/access")
    ):
        return Response(status_code=404)
    if req.method == "POST":
        size = req.headers.get("content-length", "")
        limit = 112640 if req.url.path in ("/admin/profile", "/admin/compatibility") else 8192
        if not size.isdigit() or int(size) > limit:
            return Response(status_code=413)
        if req.headers.get("content-type", "").split(";")[0] != "application/json":
            return Response(status_code=415)
    now = clock() // 60
    if now not in limits:
        limits.clear()
        limits[now] = collections.Counter()
    key = req.client.host if req.client else "local"
    limits[now][key] += 1
    if req.method == "POST" and req.url.path == "/v1/cascade":
        limits[now][("cascade", key)] += 1
        if limits[now][("cascade", key)] > 6:
            return JSONResponse({"status": "busy"}, 429, headers={"Cache-Control": "no-store", "Retry-After": "60"})
    if req.url.path.startswith("/v1/lease"):
        limits[now][("wg", key)] += 1
        if limits[now][("wg", key)] > 6:
            return Response(status_code=429)
    if limits[now][key] > 90 and req.url.path != "/health":
        return JSONResponse({"detail": "rate"}, 429)
    r = await call_next(req)
    if req.url.path.startswith("/v1/cascade"):
        r.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    r.headers.update(
        {
            "Cache-Control": "no-store",
            "Strict-Transport-Security": "max-age=31536000",
            "Permissions-Policy": "camera=(),microphone=(),geolocation=()",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": r.headers.get("Content-Security-Policy")
            or "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
        }
    )
    return r


@app.exception_handler(RequestValidationError)
async def invalid(req, e):
    return JSONResponse({"detail": "invalid"}, 422)


def admin(req: Request):
    token = os.getenv("ADMIN_TOKEN", "")
    if len(token) < 24:
        raise HTTPException(401)
    cookie = req.cookies.get("__Host-radar", "")
    if req.headers.get("x-radar") == "admin" and cookie:
        try:
            data = box().decrypt(cookie.encode(), ttl=1800)
            if hmac.compare_digest(data, ("admin:" + token).encode()):
                return
        except Exception:
            pass
    if not hmac.compare_digest(
        req.headers.get("authorization", "").encode(), ("Bearer " + token).encode()
    ):
        raise HTTPException(401)


@app.get("/health")
async def health():
    return dict(
        version="7.1.21",
        # Availability of a delivery channel only. Never expose partners or access data.
        offersListed=bool(
            not edge
            and secure.shared
            and secure.remote is not None
            and (individual.providers() or bot_partner.providers())
        ),
        openvpn=bool(shutil.which(os.getenv("RADAR_OPENVPN", "./radar-openvpn"))),
        stage=stage,
        last=last,
        found=len(pool),
        verified=len(live()),
        core=bool(shutil.which(XR)),
        sources=sum(x.get("status") == "ok" for x in info.values()),
    )


@app.get("/v1/servers")
async def servers():
    entries = live()
    state = await health()
    return dict(servers=entries, ttl=settings["recheck"] + 60, **state)



def cascade_inventory():
    """Only current, approved public feeds. Never traverse private subscriptions."""
    now = clock()
    for row in live():
        key = row["id"]
        owner = owners.get(key)
        if (key not in pool or retry_after.get(key, 0) > now
                or owner not in sources or not owner.startswith("https://")):
            continue
        original = pool[key][0]
        if not isinstance(row.get("node"), dict) or "host" not in row["node"]:
            continue
        # probe() replaces a DNS hostname with the actual tested address.
        if identity(original) == key and dict(original, host=row["node"]["host"]) == row["node"]:
            yield row


exporter = cascade.Exporter(
    cascade_inventory, clock, lambda: settings["recheck"] + 60,
    "https://radar-vpn-reserve.onrender.com" if edge else "https://radar-vpn-hub.onrender.com",
)


@app.get("/v1/iphone/public.json")
async def public_iphone(country: str = "", index: int = 0):
    """One recent, public VLESS node. Never consult a personal lease or Telegram."""
    if country and not re.fullmatch("[A-Z]{2}", country):
        raise HTTPException(422, "invalid_country")
    rows = [r for r in exporter.fresh() if not country or r["country"] == country]
    if not 0 <= index < len(rows):
        raise HTTPException(503, "no_public_node")
    best = sorted(rows, key=lambda r: (-r["mbps"], -r["stability"], r["latency"], r["id"]))[index]
    return JSONResponse(
        cascade.sing_box([cascade.leg(best, "exit")]),
        headers={
            "Content-Disposition": 'attachment; filename="RADAR-public.json"',
            "X-Robots-Tag": "noindex, noarchive",
            "X-Radar-Country": best["country"],
        },
    )


@app.get("/v1/cascade")
async def cascade_options():
    return dict(format="sing-box", countries=exporter.countries(), maxTtl=cascade.TTL,
                version="7.2.0-rc.28-web.2")


@app.post("/v1/cascade")
async def cascade_issue(body: dict):
    try:
        filters = cascade.selection(body)
    except ValueError:
        raise HTTPException(422, "invalid_selection") from None
    status, payload = await exporter.issue(filters)
    return JSONResponse(payload, status, headers={"Retry-After": "15"} if status == 429 else {})


@app.head("/v1/cascade/{slug}.json")
async def cascade_head(slug: str):
    if not exporter.resolve(slug):
        return Response(status_code=410)
    ttl = exporter.cache[slug].until - exporter.clock()
    if ttl <= 0:
        return Response(status_code=410)
    return Response(media_type="application/json", headers={"X-Radar-TTL": str(ttl)})


@app.get("/v1/cascade/{slug}.json")
async def cascade_json(slug: str):
    pair = exporter.resolve(slug)
    if not pair:
        return JSONResponse({"status": "expired"}, 410)
    return JSONResponse(cascade.profile(*pair))


@app.get("/v1/cascade/{slug}.png")
async def cascade_qr(slug: str):
    if exporter.resolve(slug):
        image = await asyncio.to_thread(exporter.qr, slug)
        if exporter.resolve(slug):
            return Response(image, media_type="image/png")
    return JSONResponse({"status": "expired"}, 410)


@app.post("/admin/ikev2/report")
async def report_ike(req: Request, body: dict):
    return ios.accept(body, req.headers.get("authorization", ""))


@app.get("/v1/ikev2")
async def verified_ike():
    return {"servers": ios.inventory()}


@app.get("/iphone")
async def mobile():
    return FileResponse(
        Path(__file__).with_name("mobile.html"),
        headers={
            "X-Radar-Shell": "1",
            "Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; worker-src 'self'; connect-src 'self' https://api.ipify.org https://speed.cloudflare.com; form-action 'none'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'",
        },
    )


@app.get("/iphone/sw.js")
async def sw():
    return FileResponse(
        Path(__file__).with_name("sw.js"),
        media_type="text/javascript",
        headers={"Service-Worker-Allowed": "/iphone"},
    )


@app.get("/iphone/manifest.webmanifest")
async def manifest():
    return FileResponse(
        Path(__file__).with_name("manifest.webmanifest"),
        media_type="application/manifest+json",
    )


@app.get("/profile")
async def iphone(gateway: str = ""):
    page = Path(__file__).with_name("iphone.html").read_text(encoding="utf-8")
    if gateway:
        match = next((n for n in ios.inventory() if n["id"] == gateway), None)
        if not match:
            return Response(
                "Проверка устарела. Вернись в RADAR и повтори поиск.",
                status_code=410,
                media_type="text/plain",
            )
        for key in ("host", "remote"):
            page = page.replace(
                f'id="{key}"', f'id="{key}" readonly value="{match[key]}"'
            )
    return Response(
        page,
        media_type="text/html",
        headers={
            "Content-Security-Policy": "default-src 'none'; img-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
        },
    )


@app.get("/globe.js")
async def globe():
    return FileResponse(
        Path(__file__).with_name("globe.js"), media_type="text/javascript"
    )


@app.get("/earth.json")
async def earth():
    return FileResponse(Path(__file__).with_name("earth.json"))


@app.get("/screens/{name}.png")
async def screens(name: str):
    if name not in {
        "phone",
        "find",
        "tv",
        "settings",
        "stats",
        "themes",
        "ios",
        "countries",
        "menu-tv",
        "windows",
    }:
        raise HTTPException(404)
    root = Path(__file__).resolve().parents[1] / "docs"
    file = root / "7.1.21" / (name + ".png")
    if not file.is_file():
        file = root / "7.1.20" / (name + ".png")
    if not file.is_file():
        file = root / "7.1.15" / (name + ".png")
    if not file.is_file():
        file = root / "7.0.14" / (name + ".png")
    if not file.is_file():
        raise HTTPException(404)
    return FileResponse(file)


@app.get("/v1/coverage")
async def coverage():
    groups = collections.defaultdict(list)
    for x in live():
        if x.get("trial") or not re.fullmatch("[A-Z]{2}", x.get("country", "")):
            continue
        groups[x["country"]].append(x)
    return {
        "countries": [
            dict(
                code=cc,
                count=len(nodes),
                latency=round(statistics.median(n["latency"] for n in nodes)),
                speed=round(statistics.median(n["mbps"] for n in nodes), 1),
                checked=max(n["checked"] for n in nodes),
            )
            for cc, nodes in sorted(groups.items())
        ]
    }


@app.get("/")
async def index():
    return FileResponse(Path(__file__).with_name("home.html"))


REPO = "timofeyzhuchev-ctrl/radar-vpn"
release_base = f"https://github.com/{REPO}/releases/download/"
release_url = release_base + "v7.1.21/RadarVPN.apk"
release_lock = asyncio.Lock()
release_until = 0


android_channels = {"stable": None, "beta": release_url}


def newest(releases, previous, channel=None):
    """Separate public APKs from web/desktop assets and unpublished build artifacts."""
    def order(tag):
        match = re.fullmatch(r"v7\.(\d{1,6})\.(\d{1,8})(?:-rc\.(\d{1,8}))?", tag)
        if not match:
            return None
        minor, patch, rc = match.groups()
        return int(minor), int(patch), rc is None, int(rc or 0)

    best = order(previous.split("/")[-2]) if previous else None
    for rel in releases:
        tag = rel.get("tag_name", "")
        version = order(tag)
        if not version or rel.get("draft") or (best and version <= best):
            continue
        if channel is not None:
            if rel.get("prerelease") is not (channel == "beta"):
                continue
            if channel == "stable" and "-rc." in tag:
                continue
        url = release_base + tag + "/RadarVPN.apk"
        assets = {a.get("browser_download_url") for a in rel.get("assets", [])
                  if a.get("state") == "uploaded"}
        if url not in assets:
            continue
        # The release workflow attaches both checksums only after the upgrade gate.
        if channel is not None and not {url + ".sha256", url + ".cert.sha256"} <= assets:
            continue
        best, previous = version, url
    return previous


@app.get("/v1/android/channels")
async def channels():
    global release_until
    async with release_lock:
        if clock() >= release_until:
            try:
                async with httpx.AsyncClient(timeout=4) as c:
                    response = await c.get(f"https://api.github.com/repos/{REPO}/releases")
                    response.raise_for_status()
                    releases = response.json()
                    updates = {k: newest(releases, v, k) for k, v in android_channels.items()}
                    android_channels.update(updates)
            except Exception as exc:
                log("release " + type(exc).__name__)
            release_until = clock() + 300
    return {name: url.split("/")[-2][1:] if url else None
            for name, url in android_channels.items()}


@app.get("/download")
async def download(channel: str = "beta"):
    if channel not in android_channels:
        raise HTTPException(400, "invalid_channel")
    await channels()
    url = android_channels[channel]
    if not url:
        raise HTTPException(404, "no_release")
    return RedirectResponse(url)


def trial_links(text):
    # Private feeds use a separate administrator allowlist. Tokens never enter a source or log.
    allowed = []
    for p in os.environ.get("PRIVATE_FEED_PREFIXES", "").split(","):
        if p.endswith("/") and len(urlsplit(p).path) > 1 and valid(p) and ".." not in p:
            allowed.append(p)
    links = subscription_links(text)
    for link in re.findall(r'https://[^<>"\s]+', text):
        if not link.startswith(tuple(allowed)) or len(link) > 1024:
            continue
        u = urlsplit(link)
        if (
            re.fullmatch(r"/[a-zA-Z0-9_.~/-]+", u.path)
            and ".." not in u.path
            and not u.fragment
            and re.fullmatch(r"[a-zA-Z0-9_.~%=&+-]*", u.query)
        ):
            links.append(link)
    return links[:3]


@app.get("/favicon.png")
@app.get("/radar.png")
async def icon(req: Request):
    return FileResponse(
        Path(__file__).with_name(
            "radar.png" if req.url.path == "/radar.png" else "favicon.png"
        )
    )


@app.post("/v2/access")
async def individual_access(req: Request, body: dict):
    return await individual.access(req.headers.get("authorization", ""), body)


@app.post("/v1/trial")
async def trial_device(req: Request, body: dict):
    bearer = req.headers.get("authorization", "")
    if not bearer.startswith("Bearer "):
        raise HTTPException(401)
    try:
        return await trials.device(
            bearer[7:], body, bool(secure.session) and secure.current != "expired"
        )
    except ValueError:
        raise HTTPException(503) from None


@app.post("/v1/lease/{key}")
async def provision(key: str, body: dict):
    if not any(x["id"] == key and x["node"]["proto"] == "wireguard" for x in live()):
        raise HTTPException(404)
    try:
        return await wireguard.issue(key, body["publicKey"])
    except Exception:
        raise HTTPException(503) from None


@app.get("/admin")
@app.get("/admin/telegram")
async def panel():
    return FileResponse(Path(__file__).with_name("panel.html"))


@app.post("/admin/auth", dependencies=[Depends(admin)])
async def signin(req: Request):
    if not req.headers.get("authorization"):
        raise HTTPException(401)
    token = os.environ["ADMIN_TOKEN"]
    r = JSONResponse({"ok": True})
    r.set_cookie(
        "__Host-radar",
        box().encrypt(("admin:" + token).encode()).decode(),
        max_age=1800,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return r


@app.post("/admin/end", dependencies=[Depends(admin)])
async def end():
    r = JSONResponse({"ok": True})
    r.delete_cookie(
        "__Host-radar", path="/", secure=True, httponly=True, samesite="strict"
    )
    return r


@app.post("/admin/telegram", dependencies=[Depends(admin)])
async def telegram(body: dict):
    try:
        if not secure.db:
            raise HTTPException(503)
        result = await secure.authorize(body)
        if result.get("status") == "online" and body.get("step") in (
            "code",
            "password",
        ):
            pending.add("search")
            signals.set()
        return result
    except Exception:
        return {"error": "connection"}


def source_summary(s, live_rows):
    report = discover.summary(s, info)
    report.update(
        kind=(s.split(":")[0] if not s.startswith("https:") else urlsplit(s).hostname),
        working=sum(owners.get(x["id"]) == s for x in live_rows),
    )
    if s.startswith("bot:"):
        report.update(status="standby")
        if s == trials.state.get("source"):
            report.update(
                status=trials.state["phase"],
                time=trials.state.get("since"),
                candidates=len(trials.state.get("nodes", [])),
                working=sum(
                    clock() - x["checked"] < 360
                    for x in trials.state.get("reports", [])
                    if not trials.expired(trials.state)
                ),
            )
    return report


@app.get("/admin/state", dependencies=[Depends(admin)])
async def status():
    a = live()
    return dict(
        api=await health(),
        intervals=settings,
        customTerms=discover.custom_terms,
        geminiConfigured=bool(gemini_key),
        geminiAllowed=gemini_allowed,
        geminiAuto=ai_search.enabled,
        geminiState=ai_search.state,
        partners=len(individual.providers()) + len(bot_partner.providers()),
        telegramPartners=len(bot_partner.providers()),
        telegramDelivery=bot_partner.enabled(),
        insights=public_insights.overview(ai_search.state.get("classes", [])),
        termStats=ai_search.stats,
        telegramReport=tg_metrics.report(ai_search.state),
        daily=calendar.reports(),
        autofind=autofind,
        telegram=secure.status(),
        trial=trials.status(),
        telegramSearch=discover.telegram_stats,
        catalogs=forge.stats(),
        sources={s: source_summary(s, a) for s in sources},
        suggestions=list(discover.queue.values())[:100],
        indexes=sorted(discover.roots),
        checks=[
            {k: v for k, v in x.items() if k != "node"}
            | {"protocol": x["node"]["proto"]}
            for x in a
        ],
        recent=list(checks),
        avgMbps=round(statistics.mean(x["mbps"] for x in a), 2) if a else None,
        failed=dict(counts),
        events=list(events),
        progress=dict(progress, remaining=len(full)),
        protocols=dict(collections.Counter(n["proto"] for n, _ in pool.values())),
    )


@app.post("/admin/compatibility", dependencies=[Depends(admin)])
async def compatibility(body: dict):
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > 98304:
        raise HTTPException(400)
    # No registration, verification, HTTP fetch, Telegram or model invocation.
    _, report = await asyncio.to_thread(adapters.inspect_feed, text, 16, personal=True)
    return report


@app.post("/admin/profile", dependencies=[Depends(admin)])
async def private_import(body: dict):
    delete = body.get("remove") is True
    if not delete:
        raw = body.get("text")
        if not isinstance(raw, str) or len(raw.encode()) > 98304:
            raise HTTPException(400)
        nodes = await asyncio.to_thread(subscription.private_records, raw.strip(), 16)
        if not nodes:
            raise HTTPException(400)
    async with trials.guard:
        state = trials.state
        if state["phase"] == "unavailable" or not secure.remote:
            raise HTTPException(503)
        if body.get("generation") != state.get("generation") or not state.get("owner"):
            raise HTTPException(409)
        if delete:
            if state.get("source") != "personal":
                raise HTTPException(409)
        elif state["phase"] not in ("idle", "paused", "expired") or (
            state["phase"] == "paused" and (state.get("nodes") or state.get("source"))
        ):
            raise HTTPException(409)
        new = dict(
            phase="paused" if delete else "checking",
            owner=state["owner"],
            saved=trials.saved_offers(state),
            used=state["used"],
            enabled=state.get("enabled", False),
            generation=state["generation"] + 1,
            since=clock(),
        )
        if not delete:
            new.update(nodes=list(nodes.values()), source="personal")
        try:
            await trials.commit(new)
        except ValueError:
            raise HTTPException(503) from None
        trials.wake.set()
        return {"count": len(new.get("nodes", []))}


def query_suggestions(*, daily=False):
    from tools.gemini_queries import suggest

    with httpx.Client(timeout=18, trust_env=False, follow_redirects=False) as client:
        classes = []
        telegram = {} if daily else None
        terms = suggest(
            client,
            gemini_key,
            **ai_search.guidance(),
            groups=public_insights.batch(),
            classifications=classes,
            telegram=telegram,
        )
        return ai_search.Queries(terms, classes, telegram)


@app.post("/admin/gemini", dependencies=[Depends(admin)])
async def gemini_preview(body: dict):
    global gemini_next
    if edge or not gemini_key:
        raise HTTPException(503)
    if body != {"adultFreeProject": True} or body.get("adultFreeProject") is not True:
        raise HTTPException(400)
    now = time.monotonic()
    if now < gemini_next:
        raise HTTPException(429)
    gemini_next = now + 60
    # Reuse successful scheduled suggestions, without an extra Google request.
    cached = ai_search.state
    if (
        cached.get("status") == "ok"
        and 0 <= time.time() - cached.get("at", 0) < ai_search.DAY
        and cached.get("terms")
    ):
        return {"terms": search_terms.validated(cached["terms"]),
                "insights": public_insights.overview(cached.get("classes", []))}
    try:
        async with asyncio.timeout(25):
            result = await asyncio.to_thread(query_suggestions)
        response = {"terms": search_terms.validated(result)}
        if getattr(result, "classes", None):
            response["insights"] = public_insights.overview(result.classes)
        return response
    except Exception:
        raise HTTPException(502, "provider_unavailable") from None


@app.post("/admin/action", dependencies=[Depends(admin)])
async def action(body: dict):
    global autofind, scan_generation
    generation = scan_generation
    mode = body.get("action")
    s = str(body.get("source", "")).strip()
    if mode in ("pair", "unpair", "enable", "reread"):
        try:
            return await trials.setting(mode, body.get("enabled"))
        except ValueError:
            raise HTTPException(503) from None
    if mode == "settings":
        if any(
            type(body.get(k)) != int or not 120 <= body[k] <= 86400 for k in settings
        ):
            raise HTTPException(400)
        if "customTerms" in body:
            try:
                discover.custom_terms[:] = search_terms.validated(body["customTerms"])
            except ValueError:
                raise HTTPException(400, "terms") from None
        if gemini_allowed and "geminiAuto" in body:
            ai_search.enabled = body["geminiAuto"] is True
        settings.update({k: body[k] for k in settings})
        autofind = body.get("autofind", True) is True
        mode = "discover"
    if mode in ("add", "index"):
        try:
            ok = valid(s)
        except Exception:
            ok = False
        if not ok or body.get("authorized") is not True or len(s) > 380:
            raise HTTPException(400)
        if mode == "index":
            if not discover.clean(s) or len(discover.roots) >= 5:
                raise HTTPException(400)
            discover.roots.add(s)
            mode = "search"
        else:
            if len(sources) >= 20 and s not in sources:
                raise HTTPException(400)
            if s.startswith("bot:"):
                command = body.get("command", "/start")
                prefix = str(body.get("feedPrefix", "")).strip()
                if command not in bot_formats.COMMANDS or (
                    prefix and not bot_formats.feed_scope(prefix)
                ):
                    raise HTTPException(400)
                if body.get("activate") and not secure.session:
                    raise HTTPException(409)
                if any(
                    existing != s and existing.casefold() == s.casefold()
                    for existing in sources
                ):
                    raise HTTPException(409)
                prior = rules.get(s, {})
                if prior.get("adapter") or s in (
                    trials.state.get("source"),
                    trials.state.get("previous", {}).get("source"),
                    *(x["source"] for x in trials.saved_offers(trials.state)),
                ):
                    raise HTTPException(409)
                rules[s] = dict(
                    feedPrefix=prefix,
                    auto=body.get("activate") is True,
                    command=command,
                    button=str(body.get("button", ""))[:90],
                )
            if s not in sources:
                sources.append(s)
            discover.blocked.discard(s)
            discover.queue.pop(s, None)
            discover.history.pop(s, None)
            mode = "discover"
    if mode == "remove" and s:
        async with trials.guard:
            changed = dict(trials.state)
            if changed.get("previous", {}).get("source") == s:
                changed["previous"] = {}
            if changed.get("saved"):
                changed["saved"] = [
                    x for x in trials.saved_offers(changed) if x["source"] != s
                ]
            if changed != trials.state:
                await trials.commit(changed)
        if trials.state.get("source") == s:
            async with trials.guard:
                if trials.state.get("source") == s:
                    await trials.commit(
                        dict(
                            trials.state,
                            phase="paused",
                            nodes=[],
                            reports=[],
                            link=None,
                        )
                    )
        if s in sources:
            sources.remove(s)
        discover.blocked.add(s)
        discover.roots.discard(s)
        discover.queue.pop(s, None)
        info.pop(s, None)
        rules.pop(s, None)
        with DB:
            for k in [k for k in pool if owners.get(k) == s]:
                pool.pop(k, None)
                DB.execute("delete from cache where id=?", (k,))
        mode = "discover"
    if mode == "cancel":
        scan_generation += 1
        full.clear()
        pending.discard("all")
        return {"queued": "cancel"}
    if mode not in ("search", "discover", "check", "all"):
        raise HTTPException(400)
    try:
        await persist()
    except Exception:
        raise HTTPException(503) from None
    if mode == "all" and generation != scan_generation:
        return {"queued": "cancel"}
    pending.add(mode)
    signals.set()
    return {"queued": mode}
