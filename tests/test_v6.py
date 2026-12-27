import os, secrets, asyncio, unittest, base64
from unittest.mock import patch
import httpx

os.environ["DB_PATH"] = ":memory:"
os.environ.setdefault("DATA_SECRET", secrets.token_urlsafe())
from backend import app, secure, discovery
from backend.wireguard import public_key
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey


class Security(unittest.IsolatedAsyncioTestCase):
    async def test_admin(self):
        token = secrets.token_urlsafe()
        with patch.dict(os.environ, ADMIN_TOKEN=token):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.app), base_url="https://localhost"
            ) as c:
                for path in ("/admin/state", "/admin/telegram"):
                    r = await (
                        c.get(path)
                        if path.endswith("state")
                        else c.post(path, json={"step": "verify"})
                    )
                    self.assertEqual(r.status_code, 401)
                r = await c.post(
                    "/admin/auth", json={}, headers={"Authorization": "Bearer " + token}
                )
                self.assertEqual(r.status_code, 200)
                self.assertNotIn(token, r.headers["set-cookie"])
                self.assertIn("HttpOnly", r.headers["set-cookie"])
                self.assertIn("Secure", r.headers["set-cookie"])
                self.assertEqual((await c.get("/admin/state")).status_code, 401)
                c.headers["X-Radar"] = "admin"
                self.assertEqual((await c.get("/admin/state")).status_code, 200)
                self.assertEqual(
                    (
                        await c.post(
                            "/admin/action",
                            json=dict(action="add", source="bot:unapproved"),
                        )
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    (
                        await c.post(
                            "/admin/action",
                            json=dict(action="settings", discover=10, recheck=60),
                        )
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    (
                        await c.post(
                            "/admin/action",
                            json=dict(
                                action="add",
                                source="bot:unapproved",
                                authorized=True,
                                command="/buy",
                            ),
                        )
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    (
                        await c.post(
                            "/admin/telegram", json={"step": "code", "code": token}
                        )
                    ).text.find(token),
                    -1,
                )
                await c.post("/admin/end", json={})
                self.assertEqual((await c.get("/admin/state")).status_code, 401)

    async def test_telegram_state(self):
        self.assertEqual((await secure.authorize({"step": "code"}))["error"], "expired")
        self.assertEqual((await secure.authorize({"step": "send"}))["error"], "fields")
        with patch.object(secure, "remote", None), patch.object(secure, "db", app.DB):
            mark = secrets.token_hex()
            await secure.save("test", mark)
            value = app.DB.execute(
                "select v from prefs where k='vault:test'"
            ).fetchone()[0]
            self.assertNotIn(mark.encode(), value)
            self.assertEqual(await secure.read("test"), mark)

    def test_suspension(self):
        s = app.sources[0]
        with patch.dict(discovery.history, {}):
            for _ in range(3):
                discovery.mark(s, False)
            self.assertGreater(discovery.history[s]["until"], app.clock())
            discovery.mark(s, True)
            self.assertEqual(discovery.history[s]["until"], 0)

    def test_wg_key(self):
        pub = X25519PrivateKey.generate().public_key().public_bytes_raw()
        self.assertEqual(public_key(base64.b64encode(pub)), base64.b64encode(pub))
        with self.assertRaises(ValueError):
            public_key("AA==")

    def test_safe_urls(self):
        self.assertFalse(discovery.clean("https://localhost/file.txt?token=x"))
        self.assertFalse(discovery.clean("https://host/../keys.txt"))
        self.assertFalse(discovery.clean("https://user:pass@host/path"))
        self.assertTrue(discovery.clean(app.sources[0]))
