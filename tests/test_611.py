import asyncio, base64, time, unittest
from types import SimpleNamespace as Item
from unittest.mock import AsyncMock, patch
from backend import (
    telegram_source as tg,
    bot_formats as fmt,
    trials,
    subscription as sub,
)


def message(text="", buttons=None, **kw):
    return Item(
        raw_text=text,
        buttons=[buttons or []],
        file=None,
        media=None,
        out=False,
        entities=[],
        **kw
    )


def button(label, data=b"trial"):
    return Item(
        text=label,
        button=Item(type=tg.types.InlineButtonTypeCallback(data=data)),
        click=AsyncMock(),
    )


class Formats(unittest.TestCase):
    def test_wrappers(self):
        url = "https://feed.invalid/s/abcdefghijkl"
        for prefix in (
            "happ://add/",
            "v2raytun://import/",
            "streisand://import/",
            "v2rayng://install-config?url=",
            "sing-box://import-remote-profile?url=",
            "clash://install-config?url=",
        ):
            self.assertEqual(fmt.unwrap(prefix + url), url)
            self.assertEqual(
                fmt.unwrap(prefix + "https%3A%2F%2Ffeed.invalid%2Fs%2Fabcdefghijkl"),
                url,
            )
            self.assertFalse(fmt.unwrap(prefix + "file:///tmp/x"))
        self.assertFalse(fmt.unwrap("https-not-a-link"))
        self.assertFalse(fmt.unwrap("intent://unknown"))

    def test_directory(self):
        prefix = "https://feed.invalid/s/"
        link = prefix + "abcdefghijkl"
        self.assertEqual(fmt.scoped(link + "\n" + link, prefix), [link])
        for path in (
            "../../admin/test",
            "%2e%2e/admintests",
            "abc?x=%0a",
            "checkout/plans",
            "payment/download",
            "#abc",
            "/user/something",
        ):
            self.assertFalse(fmt.scoped(prefix + path, prefix))
        for bad in (
            "https://127.0.0.1/s/",
            "https://user@feed.invalid/a/",
            "https://feed.invalid/",
            "https://feed.invalid/a/?token",
            "http://feed.invalid/s/",
        ):
            self.assertFalse(fmt.feed_scope(bad))

    def test_offers(self):
        for label in (
            "🎁 Забрать бесплатный тест",
            "Бесплатный пробник",
            "3 дня бесплатно",
            "Try VPN for free",
            "Get 7-day free trial",
            "Kostenlos testen",
            "Essai gratuit",
            "Prueba gratis",
            "Спробувати безкоштовно",
            "Ücretsiz deneme",
        ):
            self.assertEqual(
                len(tg.menu_actions(message(buttons=[button(label)]), {})), 1, label
            )
        for label in (
            "Пробник 1 ₽",
            "Купить",
            "Free trial ⭐",
            "Free trial 10 USD",
            "Activate auto renewal",
            "Free trial + card",
        ):
            self.assertFalse(tg.menu_actions(message(buttons=[button(label)]), {}))
        for data in (
            b"payment",
            b"pay_now",
            b"renew",
            b"card_confirm",
            b"trial_invoice",
        ):
            self.assertFalse(
                tg.menu_actions(message(buttons=[button("Free trial", data)]), {})
            )

    def test_ambiguous_inbox(self):
        claim = message("VPN", [button("Free trial")])
        for other in (
            message("https://example.invalid"),
            message("Уже выдан"),
            message("CAPTCHA"),
            message("Отправлено", fwd_from=123),
            message("Оплатить"),
            message("Login required"),
        ):
            self.assertFalse(tg.safe_inbox([other, claim]))

    def test_commands(self):
        for c in fmt.COMMANDS:
            self.assertEqual(
                trials.private_offer(
                    "VPN free trial", "testvpnbot", {c[1:]: "free trial"}
                ),
                c,
            )
        self.assertNotIn("/buy", fmt.COMMANDS)

    def test_attachments(self):
        a = "trojan://unit@edge.invalid:443"
        b = "trojan://unit@backup.invalid:443"
        doc = fmt.Delivery(
            ["URL https://example.invalid", base64.b64encode(a.encode()).decode(), b, b]
        )
        self.assertEqual(len(sub.private_records(doc)), 2)
        self.assertEqual(len(sub.private_records(doc, 1)), 1)


class Flow(unittest.IsolatedAsyncioTestCase):
    async def test_reuse(self):
        now = int(time.time())
        state = dict(
            phase="paused",
            generation=7,
            enabled=True,
            owner=trials.digest("a" * 72),
            nodes=[{"id": 1}],
            used={"bot:unit": 71},
        )

        async def save(new):
            state.update(new)

        with patch.object(trials, "state", state), patch.object(
            trials, "commit", save
        ), patch.object(trials, "wake", asyncio.Event()):
            for _ in range(10):
                result = await trials.device(
                    "a" * 72, {"action": "connect", "generation": 7}, False
                )
                self.assertEqual(result["phase"], "checking")
                self.assertEqual(result["generation"], 7)
            self.assertEqual(state["used"], {"bot:unit": 71})
            self.assertGreaterEqual(state["retry_at"], now)

    async def test_feed_no_ambiguous_fetch(self):
        prefix = "https://feed.invalid/sub/"
        src = "bot:unit"
        a, b = prefix + "abcdefghijkl", prefix + "mnopqrstuvwx"
        with patch.object(trials, "state", dict(source=src)), patch.dict(
            tg.rules, {src: dict(feedPrefix=prefix)}
        ), patch.object(
            sub, "messages", AsyncMock(return_value=a + "\n" + b)
        ), patch.object(
            sub, "download", AsyncMock(return_value=({}, 0, -1))
        ) as download:
            self.assertEqual(
                (await sub.acquire(src, False, lambda text: []))["reason"], "ambiguous"
            )
            download.assert_not_awaited()
            sub.messages.return_value = a
            await sub.acquire(src, False, lambda text: [])
            download.assert_awaited_once_with(a, True)

    async def test_forwarded_key(self):
        client = AsyncMock()
        client.get_messages.return_value = [
            message("trojan://unit@edge.invalid:443", via_bot_id=123)
        ]
        self.assertEqual(await tg.collect(client, None, set()), "")

    async def test_latched_click(self):
        state = dict(enabled=True, phase="checking", source="bot:unit")

        async def save(new):
            state.update(new)

        cfg = dict(auto=True)
        act = button("Забрать бесплатный тест")
        with patch.object(trials, "state", state), patch.object(
            trials, "commit", save
        ), patch.object(trials, "guard", asyncio.Lock()), patch.dict(
            tg.rules, {"bot:unit": cfg}
        ), patch.object(
            asyncio, "sleep", AsyncMock()
        ):
            results = await asyncio.gather(
                *(
                    tg.accept_menu(message("VPN", [act]), "bot:unit", cfg)
                    for _ in range(10)
                )
            )
            self.assertEqual(sum(results), 1)
            act.click.assert_awaited_once()


class Sources(unittest.TestCase):
    def test_free_public_api(self):
        import json
        from backend.adapters import records

        item = dict(
            server="edge.invalid", port=443, type="trojan", password="unit", free=True
        )
        msg = dict(
            free_public=True,
            redistribution=True,
            servers=[
                item,
                item,
                dict(item, server="b.invalid", paid=True),
                dict(item, server="c.invalid", private=True),
                dict(item, free=False, uri="trojan://unit@d.invalid:443"),
            ],
        )
        self.assertEqual(len(records(json.dumps(msg))), 1)
        self.assertFalse(records(json.dumps(dict(msg, redistribution=False))))
        self.assertFalse(records(json.dumps(dict(msg, free_public="yes"))))

    def test_weights(self):
        from backend import discovery

        entries = {
            "a": dict(passed=9, tested=10),
            "b": dict(passed=0, tested=10, strikes=2),
        }

        def choose(names, weights, k):
            if len(names) == 2:
                self.assertGreater(weights[0], weights[1])
            return names[:1]

        with patch.object(discovery, "history", entries), patch(
            "random.choices", choose
        ):
            self.assertEqual(
                discovery.weighted_sample([1, 2], {1: "a", 2: "b"}, 10), [1, 2]
            )
            self.assertEqual(discovery.weighted_sample([], {}, 8), [])


class IPhone(unittest.IsolatedAsyncioTestCase):
    async def test_offline_generator(self):
        import httpx
        from backend import app

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app), base_url="https://localhost"
        ) as client:
            page = await client.get("/profile")
            self.assertEqual(page.status_code, 200)
            self.assertIn("connect-src 'none'", page.headers["content-security-policy"])
            self.assertIn("application/x-apple-aspen-config", page.text)
            self.assertNotIn("AuthPassword", page.text)
            self.assertEqual((await client.post("/profile", json={})).status_code, 405)


class SecondStep(unittest.IsolatedAsyncioTestCase):
    async def test_second_step_is_private_and_once(self):
        client = AsyncMock()
        source = "bot:unit"
        state = dict(phase="checking", source=source, used={source: 72}, enabled=True)

        async def save(new):
            state.update(new)

        config = dict(auto=True)
        btn = button("Моя подписка", b"show_subscription")
        btn.click.return_value = Item(message="happ://add/https://unit.invalid/abc")
        m = message("Подписка активирована", [btn])
        client.get_messages.return_value = [m]
        result = []
        with patch.object(trials, "state", state), patch.object(
            trials, "commit", save
        ), patch.dict(tg.rules, {source: config}), patch.object(
            asyncio, "sleep", AsyncMock()
        ):
            for uid, expected in [(73, False), (72, True), (72, False)]:
                self.assertEqual(
                    await tg.open_access(client, Item(id=uid), source, config, result),
                    expected,
                )
            btn.click.assert_awaited_once()
            self.assertEqual(result, ["https://unit.invalid/abc"])

    async def test_no_gate_or_new_activation(self):
        for text, data in (
            ("Оплата", b"my_key"),
            ("Trial is active", b"pay"),
            ("Trial is active", b"free_trial"),
            ("Подписка активна https://unit.invalid", b"my_key"),
        ):
            client = AsyncMock()
            b = button("Мой ключ", data)
            client.get_messages.return_value = [message(text, [b])]
            self.assertFalse(
                await tg.open_access(client, Item(id=22), "bot:unit", {}, [])
            )
            b.click.assert_not_awaited()


class Revalidation(unittest.IsolatedAsyncioTestCase):
    def test_stale_reports(self):
        self.assertTrue(
            sub.lost_reports(dict(phase="held", reports=[dict(checked=640)]), 1000)
        )
        self.assertFalse(
            sub.lost_reports(dict(phase="held", reports=[dict(checked=641)]), 1000)
        )
        self.assertFalse(sub.lost_reports(dict(phase="paused"), 1000))

    async def test_expiry_during_test(self):
        state = dict(phase="checking", generation=4, nodes=[{"proto": "trojan"}])

        async def probe(*args):
            state["remaining"] = 0
            return dict(country="DE", checked=time.time())

        async def save(new):
            state.update(new)

        with patch.object(trials, "state", state), patch.object(
            trials, "commit", save
        ), patch.object(sub, "probe", probe), patch.object(
            sub, "trace", AsyncMock(return_value=("ip", "DE"))
        ):
            await sub.validate(4)
            self.assertEqual(state["phase"], "expired")
            self.assertFalse(state["reports"])
