"""Offline regression tests. No external requests or trial activations."""

import asyncio
import json
import sqlite3
import subprocess
import time
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch
import httpx
from backend import secure, tg_metrics as metrics, app, bot_partner
from tools.gemini_queries import suggest


class TelegramLogin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scope = patch.multiple(
            secure,
            session=None,
            started=0,
            attempts=0,
            cooldown=0,
            flow=None,
            lock=asyncio.Lock(),
            shared=True,
            remote=AsyncMock(),
        )
        scope.start()
        self.addCleanup(scope.stop)
        self.tg = AsyncMock()
        self.tg.is_connected = lambda: False
        self.tg.send_code_request.return_value = Obj(
            type=type("SentCodeTypeApp", (), {})(), phone_code_hash="fixture"
        )
        with patch.object(secure, "client", return_value=self.tg):
            self.response = await secure.authorize(
                dict(step="send", phone="+1234567890", api="1", hash="1" * 32)
            )
        self.timer = secure.flow["timer"]
        self.addAsyncCleanup(secure.discard)

    async def test_flood_with_redis_offline(self):
        self.tg.sign_in.side_effect = secure.errors.FloodWaitError(
            request=None, capture=89
        )
        secure.remote.set.side_effect = OSError()
        with patch.dict("os.environ", DATA_SECRET="test-only"):
            out = await secure.authorize(
                dict(step="code", nonce=self.response["nonce"], code="1234")
            )
            self.assertEqual(out["error"], "rate")
            self.assertGreaterEqual(out["wait"], 87)
            before = secure.cooldown
            await secure.backoff(2)
            self.assertEqual(secure.cooldown, before)
            self.assertEqual(
                (await secure.authorize({"step": "send"}))["error"], "rate"
            )
        await asyncio.sleep(0)
        self.assertTrue(self.timer.cancelled())
        self.assertIsNone(secure.flow)
        self.tg.disconnect.assert_awaited_once()

    async def test_old_timer_cannot_close_new_login(self):
        with patch.object(secure.asyncio, "sleep", AsyncMock()) as sleep:
            await secure.expire_flow("other")
            sleep.assert_awaited_once_with(300)
        self.assertIs(secure.flow["timer"], self.timer)
        await secure.authorize({"step": "cancel"})
        await asyncio.sleep(0)
        self.assertTrue(self.timer.cancelled())
        self.tg.disconnect.assert_awaited_once()

    async def test_expiry_does_not_cancel_itself(self):
        self.timer.cancel()
        with patch.object(secure.asyncio, "sleep", AsyncMock()):
            timer = asyncio.create_task(secure.expire_flow(self.response["nonce"]))
            secure.flow["timer"] = timer
            await timer
        self.assertIsNone(secure.flow)
        self.tg.disconnect.assert_awaited_once()


class Restart(unittest.TestCase):
    def test_bounded_idempotent_stats_restore(self):
        def db():
            conn = sqlite3.connect(":memory:")
            self.addCleanup(conn.close)
            conn.execute(
                "create table stats(id text primary key,ok integer,total integer)"
            )
            return conn

        with patch.object(app, "DB", db()):
            app.DB.executemany(
                "insert into stats values(?,?,?)",
                [(f"{i:032x}", i % 2, 5) for i in range(2060)],
            )
            saved = json.loads(json.dumps(dict(node_stats=app.snapshot_stats())))
            self.assertEqual(len(saved["node_stats"]), 2048)
        with patch.object(app, "DB", db()):
            app.DB.execute(
                "insert into stats values(?,?,?)", (saved["node_stats"][0][0], 9, 10)
            )
            saved["node_stats"][1] = ["not-a-hash", 5, 3]
            app.restore_stats(saved)
            app.restore_stats(saved)
            self.assertEqual(
                app.DB.execute("select count(*),max(total) from stats").fetchone(),
                (2047, 10),
            )


class Search(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scope = patch.multiple(metrics, hours={}, seen={}, performance={}, profiles={})
        scope.start()
        self.addCleanup(scope.stop)

    def test_one_request_only_signals_and_counts(self):
        metrics.observe(
            "SecretBot",
            Obj(about="бесплатный пробный период https://example.invalid/raw-private"),
        )
        metrics.count("searches")
        metrics.count("timeout")
        terms = [
            "vpn",
            "впн",
            "wireguard",
            "vless",
            "proxy",
            "прокси",
            "xray",
            "v2ray",
            "shadowsocks",
            "openvpn",
        ]
        terms += [t + " bot" for t in terms]

        def reply(req):
            payload = json.loads(req.content)
            prompt = payload["contents"][0]["parts"][0]["text"]
            self.assertNotIn("SecretBot", prompt)
            self.assertNotIn("raw-private", prompt)
            self.assertIn('"timeout": 1', prompt)
            data = dict(
                queries=["free vpn servers"],
                telegram=terms
                + ["@bot", "vpn /start", "free vpn trial", "vpn.example"],
                botClasses=["trial"],
                diagnosis="timeout",
            )
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": json.dumps(data)}]}}]
                },
            )

        result = {}
        with httpx.Client(transport=httpx.MockTransport(reply)) as client:
            self.assertEqual(
                suggest(client, "fixture", telegram=result), ["free vpn servers"]
            )
        self.assertEqual(result["telegram"], terms)
        self.assertEqual(metrics.report(result)["bots"][0]["kind"], "trial")
        self.assertEqual(metrics.category("trial", ["payment"]), "unknown")
        self.assertEqual(metrics.category("partner_api", ["api"]), "unknown")
        self.assertEqual(metrics.category("paid_only", ["payment"]), "unknown")

    def test_distinct_reviews_survive_restart_without_public_ids(self):
        with patch.dict(metrics.review_hours, clear=True):
            for uid in (729123456, 729123456, 129654321):
                metrics.record_review(uid)
            saved = json.loads(json.dumps(metrics.snapshot()))
            self.assertNotIn("729123456", json.dumps(saved))
            metrics.review_hours.clear()
            metrics.restore(saved)
            report = metrics.report({})
            self.assertEqual(report["uniqueReviews"], 2)
            self.assertEqual(report["counts"]["reviewed"], 3)
            self.assertNotIn("reviewHours", report)
            with patch.object(metrics.time, "time", return_value=time.time()+86400):
                self.assertEqual(metrics.report({})["uniqueReviews"], 0)

    def test_short_telegram_fallbacks(self):
        from backend import discovery
        for term in (*discovery.searches, *metrics.TRIAL_TERMS):
            self.assertEqual(metrics.terms([term]), [term])

    def test_rotation_persistence_and_age(self):
        state = dict(telegram=["vpn", "впн"], at=int(time.time()))
        users = [Obj(username="NewVpnBot", bot=True)] * 2
        self.assertEqual(metrics.choose(state, 1, "fallback"), "vpn")
        metrics.results("vpn", users, True)
        self.assertEqual(metrics.choose(state, 2, "fallback"), "впн")
        metrics.results("впн", users, True)
        snapshot = json.loads(json.dumps(metrics.snapshot()))
        metrics.hours.clear()
        metrics.performance.clear()
        metrics.restore(snapshot)
        self.assertEqual(metrics.totals()["new"], 1)
        self.assertEqual(metrics.totals()["matches"], 2)
        self.assertEqual(metrics.choose(state, 5, "fallback"), "vpn")
        with patch.object(metrics.time, "time", return_value=time.time() + 90000):
            self.assertEqual(metrics.totals()["new"], 0)
            self.assertEqual(metrics.choose(state, 5, "fallback"), "fallback")

    async def test_timeout_separate_from_rpc_failure(self):
        for exc in (TimeoutError(), OSError()):
            with patch.object(bot_partner, "enabled", return_value=True), patch.object(
                secure, "discover", AsyncMock(side_effect=exc)
            ), patch.object(secure, "cooldown", 0):
                await bot_partner.discover_for_claim(AsyncMock())
        self.assertEqual(metrics.totals()["timeout"], 1)
        self.assertEqual(metrics.totals()["error"], 1)


class Signing(unittest.TestCase):
    def test_no_random_key_for_release_or_incomplete_setup(self):
        for env, ok in [
            ({}, False),
            (dict(STORE_B64="test", STORE_PASSWORD="fixture"), False),
            (dict(RADAR_SIGNING_MODE="preview", STORE_PASSWORD="fixture"), False),
            (dict(RADAR_SIGNING_MODE="preview"), True),
            (
                dict(
                    STORE_B64="test",
                    STORE_PASSWORD="fixture",
                    RADAR_CERT_SHA256="a" * 64,
                ),
                True,
            ),
        ]:
            result = subprocess.run(
                ["bash", "tools/signing-mode.sh"],
                env=env,
                capture_output=True,
                timeout=4,
            )
            self.assertEqual(result.returncode == 0, ok)
            self.assertNotIn(b"fixture", result.stderr)
