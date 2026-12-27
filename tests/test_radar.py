import os, time, unittest, json, asyncio, secrets, subprocess

os.environ["DB_PATH"] = ":memory:"
os.environ["DATA_SECRET"] = secrets.token_urlsafe()
from backend import app
from backend.protocols import *
from backend.probe import XR
import httpx


class Radar(unittest.TestCase):
    def test_private(self):
        for ip in ("0.0.0.0", "127.0.0.1", "169.254.169.254", "192.168.1.1", "::1"):
            with self.assertRaises(ValueError):
                goodip(ip)

    def test_access(self):
        async def test():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.app), base_url="https://test"
            ) as c:
                self.assertEqual((await c.get("/admin/state")).status_code, 401)
                self.assertEqual((await c.get("/v1/servers")).json()["servers"], [])

        asyncio.run(test())

    def test_expiry(self):
        x = {"expires": 1}
        db = app.DB
        db.execute(
            "insert into cache values(?,?,?)",
            ("expired", app.clock(), app.box().encrypt(json.dumps(x).encode())),
        )
        self.assertEqual(app.live(), [])

    def test_drop(self):
        for s in (
            "vless://broken",
            "http://localhost/",
            "ss://invalid",
            "trojan://a@abc:443?security=none",
        ):
            with self.assertRaises(Exception):
                parse(s)

    def test_links(self):
        from unittest.mock import patch

        prefix = (
            "https://raw.githubusercontent.com/nikita29a/FreeProxyList/main/mirror/"
        )
        url = prefix + "1.txt"
        with patch.dict(os.environ, PUBLIC_FEED_PREFIXES=prefix):
            self.assertEqual(
                app.subscription_links(
                    " ".join(
                        [
                            url,
                            url,
                            url + "?token=x",
                            prefix + "../private",
                            "https://localhost/file",
                        ]
                    )
                ),
                [url],
            )
        with patch.dict(os.environ, PUBLIC_FEED_PREFIXES=""):
            self.assertEqual(app.subscription_links(url), [])

    def test_live_parse(self):
        async def run():
            # Still require a live list and real Xray parsing if a mirror returns HTTP 503.
            for src in app.sources[:2]:
                try:
                    raw, _ = await app.fetch(src)
                    break
                except httpx.HTTPStatusError as e:
                    if e.response.status_code not in (502, 503, 504):
                        raise
                except httpx.TransportError:
                    pass
            else:
                async with httpx.AsyncClient(timeout=20) as c:
                    r = await c.get(
                        "https://api.github.com/repos/nikita29a/FreeProxyList/contents/mirror/1.txt?ref=main",
                        headers={"Accept": "application/vnd.github.raw+json"},
                    )
                    r.raise_for_status()
                    self.assertLessEqual(len(r.content), 8000000)
                    raw = r.text
            tested = set()
            for line in rows(raw):
                try:
                    n = parse(line)
                    ob = outbound(n, n["host"])
                except Exception:
                    continue
                kind = (n["proto"], n.get("security"))
                if kind in tested:
                    continue
                cfg = {
                    "outbounds": [ob],
                    "inbounds": [
                        {"protocol": "tun", "settings": {"name": "radar", "mtu": 1500}}
                    ],
                }
                r = subprocess.run(
                    [XR, "run", "-test", "-c", "stdin:"],
                    input=json.dumps(cfg).encode(),
                    capture_output=True,
                )
                if r.returncode == 0:
                    tested.add(kind)
            self.assertTrue(tested)

        asyncio.run(run())
