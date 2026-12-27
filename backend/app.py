import asyncio, time, os, re, sqlite3, json, random, hmac, collections, logging, ssl, shutil, statistics, ipaddress
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse
import httpx
from .protocols import parse, rows, identity, resolve
from .probe import probe, trace, XR
from .telegram_source import box, messages

logging.basicConfig(level=logging.WARNING)
logging.getLogger("telethon").setLevel(logging.ERROR)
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
hosts = {"raw.githubusercontent.com", *os.getenv("FEED_HOSTS", "").lower().split(",")}
pool = {}
info = {}
events = collections.deque(maxlen=100)
counts = collections.Counter()
signals = asyncio.Event()
pending = {"discover"}
activate = set()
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
    return (
        u.scheme == "https"
        and u.hostname in hosts
        and u.hostname
        and not u.username
        and u.port in (443, None)
        and not u.query
        and not u.fragment
    )


async def fetch(src):
    if not valid(src):
        raise ValueError("source")
    if not src.startswith("https:"):
        do = src in activate
        activate.discard(src)
        return await messages(src, do), 0
    async with httpx.AsyncClient(
        verify=ssl.create_default_context(), timeout=15, follow_redirects=False
    ) as c:
        async with c.stream("GET", src) as r:
            r.raise_for_status()
            buf = bytearray()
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
            async for b in r.aiter_bytes():
                buf.extend(b)
                if len(buf) > 8000000:
                    break
            return buf.decode("utf-8-sig"), exp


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


async def source(s, nested=False):
    for i in range(2):
        try:
            data, expiry = await asyncio.wait_for(fetch(s), 35)

            def read():
                result = {}
                bad = 0
                for row in rows(data):
                    try:
                        n = parse(row)
                        result[identity(n)] = (n, expiry)
                    except Exception:
                        bad += 1
                    if len(result) >= 5000:
                        break
                return result, bad

            records, bad = await asyncio.to_thread(read)
            if nested:
                return records
            if s.startswith(("bot:", "channel:")):
                for link in subscription_links(data):
                    records.update(await source(link, nested=True))
            info[s] = dict(
                candidates=len(records), invalid=bad, time=clock(), status="ok"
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
    cutoff = clock() - settings["recheck"] - 60
    answer = []
    for k, t, b in DB.execute("select * from cache where checked>?", (cutoff,)):
        try:
            value = json.loads(box().decrypt(b))
            if not value["expires"] or value["expires"] > clock():
                answer.append(value)
        except Exception:
            continue
    return answer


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
        good = 1
    except Exception as e:
        counts[reason(e)] += 1
        good = 0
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


async def run():
    global stage, last
    gather = verify = 0
    while True:
        try:
            actions = pending.copy()
            pending.clear()
            signals.clear()
            if clock() >= gather or "discover" in actions:
                stage = "sources"
                sets = await asyncio.gather(*(source(s) for s in list(sources)))
                pool.clear()
                for result in sets:
                    pool.update(result)
                with DB:
                    for (k,) in DB.execute("select id from cache").fetchall():
                        if k not in pool:
                            DB.execute("delete from cache where id=?", (k,))
                gather = clock() + settings["discover"]
                verify = 0
            if clock() >= verify or actions:
                stage = "testing"
                counts.clear()
                verify = clock() + settings["recheck"]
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
                    order = [x["id"] for x in live()]
                    remaining = list(pool.keys() - set(order))
                    random.shuffle(remaining)
                    for batch in range(2):
                        offset = len(order) if batch else 0
                        order.extend(
                            remaining[batch * attempts : (batch + 1) * attempts]
                        )
                        for i in range(offset, len(order), 2):
                            await asyncio.gather(
                                *(check(k, direct) for k in order[i : i + 2])
                            )
                        if live() or signals.is_set() or len(order) >= len(pool):
                            break
                    log("checks " + str(len(order)) + " failures " + str(dict(counts)))
                last = clock()
            stage = "idle"
            try:
                await asyncio.wait_for(
                    signals.wait(), max(1, min(gather, verify) - clock())
                )
            except TimeoutError:
                pass
        except Exception as e:
            stage = "error"
            log("cycle " + reason(e))
            await asyncio.sleep(20)


@asynccontextmanager
async def life(_):
    t = asyncio.create_task(run())
    try:
        yield
    finally:
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)


app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
limits = {}


@app.middleware("http")
async def headers(req, call_next):
    now = clock() // 60
    if now not in limits:
        limits.clear()
        limits[now] = collections.Counter()
    key = req.client.host if req.client else "local"
    limits[now][key] += 1
    if limits[now][key] > 90 and req.url.path != "/health":
        return JSONResponse({"detail": "rate"}, 429)
    r = await call_next(req)
    r.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        }
    )
    return r


def admin(req: Request):
    token = os.getenv("ADMIN_TOKEN", "")
    if len(token) < 24 or not hmac.compare_digest(
        req.headers.get("authorization", "").encode(), ("Bearer " + token).encode()
    ):
        raise HTTPException(401)


@app.get("/health")
async def health():
    return dict(
        version="5.0",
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


@app.get("/")
async def index():
    return FileResponse(Path(__file__).with_name("home.html"))


REPO = "timofeyzhuchev-ctrl/radar-vpn"
release_url = f"https://github.com/{REPO}/releases/download/v5.0.6/RadarVPN.apk"
release_until = 0
release_lock = asyncio.Lock()


@app.get("/download")
async def download():
    global release_url, release_until
    async with release_lock:
        if release_until < clock():
            try:
                async with httpx.AsyncClient(timeout=7) as c:
                    r = await c.get(f"https://api.github.com/repos/{REPO}/releases")
                    r.raise_for_status()
                    urls = [
                        a["browser_download_url"]
                        for release in r.json()
                        if not release["draft"]
                        for a in release["assets"]
                        if a["name"] == "RadarVPN.apk"
                        and a["state"] == "uploaded"
                        and re.fullmatch(
                            r"https://github\.com/"
                            + REPO
                            + r"/releases/download/v5\.0\.[0-9]+/RadarVPN\.apk",
                            a["browser_download_url"],
                        )
                    ]
                    if urls:
                        release_url = max(
                            urls, key=lambda u: int(u.split("/")[-2].split(".")[-1])
                        )
            except Exception as e:
                log("release " + reason(e))
                # Shared egress IPs can hit the unauthenticated GitHub API quota.
                try:
                    async with httpx.AsyncClient(timeout=5) as c:
                        feed = await c.get(f"https://github.com/{REPO}/releases.atom")
                        feed.raise_for_status()
                        versions = re.findall(
                            r"/releases/tag/v5\.0\.([0-9]{1,8})[^0-9]", feed.text
                        )
                        if versions:
                            build = max(map(int, versions))
                            direct = f"https://github.com/{REPO}/releases/download/v5.0.{build}/RadarVPN.apk"
                            if build >= int(
                                release_url.split("/")[-2].split(".")[-1]
                            ) and (await c.head(direct)).status_code in (200, 302):
                                release_url = direct
                except Exception as exc:
                    log("release_fallback " + reason(exc))
            release_until = clock() + 90
    return RedirectResponse(release_url)


@app.get("/admin")
async def panel():
    return FileResponse(Path(__file__).with_name("panel.html"))


@app.get("/admin/state", dependencies=[Depends(admin)])
async def status():
    a = live()
    return dict(
        api=await health(),
        intervals=settings,
        sources=info,
        telegram="configured" if os.getenv("TG_SESSION") else "not configured",
        checks=[{k: v for k, v in x.items() if k != "node"} for x in a],
        avgMbps=round(statistics.mean(x["mbps"] for x in a), 2) if a else None,
        failed=dict(counts),
        events=list(events),
    )


@app.post("/admin/action", dependencies=[Depends(admin)])
async def action(body: dict):
    mode = body.get("action")
    s = body.get("source", "").strip()
    if mode == "settings":
        for k in ("discover", "recheck"):
            if type(body.get(k)) != int or not 120 <= body[k] <= 86400:
                raise HTTPException(400)
        settings.update({k: body[k] for k in settings})
        put("intervals", settings)
        mode = "discover"
    if mode == "add":
        if not valid(s) or body.get("authorized") != True or len(sources) >= 20:
            raise HTTPException(400)
        if s not in sources:
            sources.append(s)
            put("sources", sources)
        if s.startswith("bot:") and body.get("activate") is True:
            activate.add(s)
        mode = "discover"
    if mode == "remove" and s in sources:
        sources.remove(s)
        info.pop(s, None)
        put("sources", sources)
        mode = "discover"
    if mode not in ("discover", "check"):
        raise HTTPException(400)
    pending.add(mode)
    signals.set()
    return {"queued": mode}
