"""Run from the repository root with PYTHONPATH=. python tests/integration/redis_restart.py.

Use a disposable Redis instance, no credentials, Telegram connection or external VPN.
"""

import asyncio, json, tempfile, subprocess, sqlite3, os, socket, secrets
from unittest.mock import patch, AsyncMock
import redis.asyncio as redis


async def test(port):
    from backend import app, secure, tg_metrics

    secure.remote = redis.Redis(host="127.0.0.1", port=port)
    for i in range(50):
        try:
            if await secure.remote.ping():
                break
        except Exception:
            await asyncio.sleep(0.05)
    await secure.init(app.DB)
    stamp = app.clock()
    for i in range(4):
        k = str(i) * 32
        app.owners[k] = app.sources[0]
        row = dict(
            id=k,
            checked=stamp - (400 if i == 2 else 0),
            dnsLoss=0,
            expires=stamp - 9 if i == 3 else 0,
        )
        if i == 1:
            row.update(individual=True)
        app.DB.execute(
            "insert into cache values(?,?,?)",
            (k, row["checked"], app.box().encrypt(json.dumps(row).encode())),
        )
    app.DB.execute("insert into stats values(?,?,?)", ("0" * 32, 7, 14))
    tg_metrics.count("reviewed", 4)
    await app.persist()
    blob = await secure.remote.get("radar:v6:operator")
    assert b"node_stats" not in blob
    assert len(json.loads(secure.box().decrypt(blob))["public_cache"]) == 1
    schema = list(app.DB.execute("select sql from sqlite_master where type='table'"))
    app.DB.close()
    app.DB = sqlite3.connect(":memory:")
    for (sql,) in schema:
        app.DB.execute(sql)
    app.owners.clear()
    tg_metrics.hours.clear()
    with patch.object(app, "run", AsyncMock()), patch.object(
        app.subscription, "worker", AsyncMock()
    ):
        async with app.life(None):
            assert len(app.live()) == 1 and app.live()[0]["id"] == "0" * 32
            assert app.DB.execute("select ok,total from stats").fetchone() == (7, 14)
            assert tg_metrics.totals()["reviewed"] == 4
            print(
                "Redis encrypted snapshot -> empty SQLite: active 1, private/expired/stale excluded, stats 7/14, counters 4 OK"
            )


if __name__ == "__main__":
    for name in list(os.environ):
        if name.startswith(("RADAR_", "GEMINI_", "TG_")):
            del os.environ[name]
    os.environ.update(DATA_SECRET=secrets.token_hex(32), DB_PATH=":memory:")
    with tempfile.TemporaryDirectory() as d:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = subprocess.Popen(
            [
                "redis-server",
                "--bind",
                "127.0.0.1",
                "--port",
                str(port),
                "--save",
                "",
                "--dir",
                d,
            ],
            stdout=subprocess.DEVNULL,
        )
        try:
            asyncio.run(test(port))
        finally:
            proc.terminate()
            proc.wait()
