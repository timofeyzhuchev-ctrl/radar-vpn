import os, unittest, time, copy
from email.utils import formatdate
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
import httpx

os.environ["DB_PATH"] = ":memory:"
from backend import (
    forge,
    secure,
    discovery,
    telegram_source as tg,
    trials,
    subscription,
    app,
)


class Catalogs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved = {}

        async def save(k, data):
            self.saved[k] = copy.deepcopy(data)

        async def read(k):
            return copy.deepcopy(self.saved.get(k))

        self.enterContext(patch.multiple(secure, save=save, read=read))
        self.enterContext(patch.object(forge, "records", {}))
        self.enterContext(patch.object(discovery, "queue", {}))

    async def test_rate_reset_and_dates(self):
        now = 1728000000
        for h in (
            {"retry-after": "7200"},
            {"retry-after": formatdate(now + 7200, usegmt=True)},
            {"x-ratelimit-reset": str(now + 7200)},
            {"ratelimit-reset": "7200"},
        ):
            self.assertEqual(forge.wait_until(h, 1, now), now + 7200)
        self.assertEqual(forge.wait_until({"retry-after": "bad"}, 2, now), now + 1800)

    async def test_limit_inside_readme_persists_after_restart(self):
        calls = []

        def respond(req):
            calls.append(req.url.host)
            if req.url.path.endswith("README.md"):
                return httpx.Response(429, headers={"retry-after": "7200"})
            if req.url.host == "codeberg.org":
                return httpx.Response(200, json={"data": []})
            return httpx.Response(
                200,
                json=[
                    {"path_with_namespace": "u/free"},
                    {"path_with_namespace": "u/next"},
                ],
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as c:
            await forge.search(c, "gitlab.com", lambda _: None)
            forge.records.clear()
            await forge.restore()
            for name in forge.HOSTS:
                await forge.search(c, name, lambda _: None)
        self.assertEqual(calls, ["gitlab.com", "gitlab.com", "codeberg.org"])
        self.assertGreater(forge.stats()["gitlab.com"]["next"], time.time() + 7190)
        self.assertEqual(forge.stats()["codeberg.org"]["status"], "ok")

    async def test_codeberg_keeps_only_public_candidates(self):
        def respond(req):
            if req.url.path.endswith("README.md"):
                return httpx.Response(
                    200,
                    text="free https://codeberg.org/unit/repo/raw/branch/main/feed.txt https://codeberg.org/unit/repo/raw/branch/main/a.txt?token=private",
                )
            return httpx.Response(200, json={"data": [{"full_name": "unit/repo"}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as c:
            await forge.search(c, "codeberg.org", lambda _: None)
            self.assertEqual(len(discovery.queue), 1)
            self.assertNotIn("private", str(self.saved))
            discovery.queue.clear()
            await forge.restore()
            await forge.search(c, "codeberg.org", lambda _: None)
            self.assertEqual(len(discovery.queue), 1)
            self.assertNotIn("items", forge.stats()["codeberg.org"])


class Private(unittest.IsolatedAsyncioTestCase):
    async def test_negotiated_offers_only(self):
        bot = AsyncMock(
            return_value=SimpleNamespace(
                full_user=SimpleNamespace(
                    about="VPN · бесплатный пробный доступ",
                    bot_info=SimpleNamespace(
                        description="",
                        commands=[
                            SimpleNamespace(command="trial", description="Free trial")
                        ],
                    ),
                )
            )
        )
        user = SimpleNamespace(username="vpnunitbot")
        with patch.dict(os.environ, RADAR_PRIVATE_OFFERS="0"):
            self.assertIsNone(await tg.permission(bot, user))
        with patch.dict(os.environ, RADAR_PRIVATE_OFFERS="1"):
            self.assertEqual(await tg.permission(bot, user), "/trial")
        for term in (
            "payment",
            "not allowed",
            "автопродление",
            "капча",
            "подпишись",
            "карта",
            "платный",
            "только",
            "оплата",
            "100 ₽",
            "subscribe",
            "checkout",
            "buy",
            "verification",
        ):
            self.assertIsNone(
                trials.private_offer("VPN free trial " + term, user.username, {})
            )
        self.assertIsNone(trials.private_offer("VPN /trial", user.username, {}))

    async def test_public_fetch_refuses_bots(self):
        with self.assertRaisesRegex(ValueError, "private_source"):
            await app.fetch("bot:unitvpn")

    async def test_ovpn_profile_boundaries(self):
        from backend.adapters import records

        profile = "client\ndev tun\nremote unit.invalid 1194\nproto udp\nremote-cert-tls server\n"
        for key in ("ca", "cert", "key", "tls-crypt"):
            profile += f"<{key}>\nUNIT\n</{key}>\n"
        self.assertEqual(
            next(iter(subscription.private_records(profile).values()))["proto"],
            "openvpn",
        )
        self.assertFalse(records(profile))
        for line in (
            "script-security 2",
            "remote other.invalid 443",
            "up /tmp/script",
            "key local.key",
            "auth-user-pass",
            "redirect-gateway",
            "route 0.0.0.0",
            "plugin test",
        ):
            self.assertFalse(subscription.private_records(profile + line))


class Menu(unittest.TestCase):
    def test_buttons(self):
        def count(label, recover=False, payload=b"trial", body="VPN", duplicate=False):
            item = SimpleNamespace(
                text=label,
                button=SimpleNamespace(
                    type=tg.types.InlineButtonTypeCallback(data=payload)
                ),
            )
            m = SimpleNamespace(
                raw_text=body,
                out=False,
                media=None,
                buttons=[[item, item] if duplicate else [item]],
            )
            return len(tg.menu_actions(m, {}, recover))

        self.assertEqual(count("🎁 Получить бесплатный пробный доступ на 3 дня"), 1)
        self.assertEqual(count("Free trial", True), 0)
        self.assertEqual(count("Claim free trial", True), 1)
        self.assertEqual(count("Claim free trial", False, b"checkout"), 0)
        self.assertEqual(
            count("Claim free trial", False, b"free", "Уже активирован"), 0
        )
        self.assertEqual(count("Пробный период за 1 ₽"), 0)
        self.assertEqual(count("Купить подписку"), 0)
