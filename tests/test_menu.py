import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace as Item
from backend import trials, telegram_source as tg


class MenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_copy(self):
        value = "https://unit.invalid/sub/opaque"
        b = Item(
            button=Item(type=tg.types.InlineButtonTypeCopy(copy_text=value)),
            text="Скопировать",
            click=AsyncMock(),
        )
        m = Item(
            out=False, raw_text="VPN", buttons=[[b]], entities=[], media=None, file=None
        )
        client = AsyncMock()
        client.get_messages.return_value = [m]
        self.assertIn(value, await tg.collect(client, None, set()))
        self.assertNotIn(value, await tg.collect(client, None))
        m.raw_text = "Оплата картой"
        self.assertNotIn(value, await tg.collect(client, None, set()))
        b.click.assert_not_awaited()

    async def test_pending_once(self):
        import time

        s = dict(
            enabled=True,
            source="bot:unit",
            used={"bot:unit": 123},
            phase="paused",
            reason="menu",
            menu_recovery=True,
            since=time.time() - 100,
        )

        async def save(new):
            s.update(new)

        with patch.object(trials, "state", s), patch.object(trials, "commit", save):
            self.assertTrue(await trials.inspect_pending())
            s["phase"] = "paused"
            self.assertFalse(await trials.inspect_pending())

    async def test_callback_alert(self):
        config = dict(auto=True)
        claim = Item(
            text="Free trial",
            button=Item(type=tg.types.InlineButtonTypeCallback(data=b"trial")),
            click=AsyncMock(
                return_value=Item(message="https://unit.invalid/sub/opaque")
            ),
        )
        msg = Item(raw_text="VPN", buttons=[[claim]], out=False, media=None)
        s = dict(phase="checking", enabled=True, source="bot:unit")
        with patch.object(trials, "state", s), patch.object(
            trials, "commit", AsyncMock()
        ), patch.dict(tg.rules, {"bot:unit": config}), patch.object(
            tg.asyncio, "sleep", AsyncMock()
        ):
            received = []
            self.assertTrue(
                await tg.accept_menu(msg, "bot:unit", config, received=received)
            )
            self.assertEqual(received, ["https://unit.invalid/sub/opaque"])

    async def test_connection_link(self):
        def parse(url, label="Подключить на 3 дня"):
            labels = set()
            b = Item(
                text=label, button=Item(type=tg.types.InlineButtonTypeUrl(url=url))
            )
            return tg.button_payload(b, labels), labels

        self.assertEqual(
            parse("https://t.me/unit?startapp=test"), ([], {"telegram_app"})
        )
        self.assertEqual(
            parse("https://unit.invalid/?sub=https%3A%2F%2Funit.invalid%2Fs"),
            (["https://unit.invalid/s"], {"embedded"}),
        )
        self.assertFalse(parse("https://unit.invalid/checkout")[0])
        self.assertFalse(parse("https://unit.invalid/test", "Купить")[0])
        from backend import app

        self.assertFalse(
            app.trial_links(parse("https://unit.invalid/sub/opaque")[0][0])
        )

    async def test_read_without_activation(self):
        from fastapi import HTTPException
        from backend import subscription as sub
        import asyncio

        s = dict(
            phase="paused",
            enabled=True,
            source="bot:unit",
            used={"bot:unit": 123},
            generation=1,
        )

        async def save(new):
            s.update(new)

        with patch.object(trials, "state", s), patch.object(
            trials, "commit", save
        ), patch.object(trials, "wake", asyncio.Event()), patch.dict(
            tg.rules, {"bot:unit": dict(auto=True)}
        ), patch.object(
            sub, "messages", AsyncMock(return_value="")
        ):
            await trials.setting("reread")
            await sub.cycle(
                ["bot:unit"], lambda text: [], lambda msg: None, AsyncMock()
            )
            self.assertEqual(sub.messages.await_args.args[:2], ("bot:unit", False))
            with self.assertRaises(HTTPException) as error:
                await trials.setting("reread")
            self.assertEqual(error.exception.status_code, 429)

    async def test_handoff_types(self):
        from backend.handoff import classify

        for path, expected in [
            ("unitbot?start=trial", "same_trial"),
            ("elsebot?start=trial", "other_trial"),
            ("unitbot?start=ref_123", "same_referral"),
            ("unitbot?start=buy", "restricted"),
            ("unitbot?start=free&start=buy", "special"),
            ("unitbot?startapp=trial", "app"),
            ("feed/123", "post"),
        ]:
            self.assertEqual(classify("https://t.me/" + path, "UnitBot"), expected)
        self.assertEqual(
            classify("https://t.me.invalid/unitbot?start=free", "UnitBot"), "restricted"
        )

    async def test_one_same_provider_trial(self):
        import asyncio
        from backend.handoff import follow_trial

        client = AsyncMock()
        user = Item(username="unitbot", bot=True, id=123)
        client.get_entity.return_value = user
        cfg = dict(auto=True, provider=123, command="/start")
        b = Item(
            text="Free trial",
            button=Item(
                type=tg.types.InlineButtonTypeUrl(
                    url="https://t.me/unitbot?start=trial"
                )
            ),
        )
        m = Item(out=False, media=None, raw_text="VPN", buttons=[[b]])
        s = dict(
            phase="checking",
            enabled=True,
            source="bot:unitbot",
            used={"bot:unitbot": 123},
        )

        async def save(new):
            s.update(new)

        with patch.object(trials, "state", s), patch.object(
            trials, "commit", save
        ), patch.dict(tg.rules, {"bot:unitbot": cfg}), patch.object(
            tg, "permission", AsyncMock(return_value="/start")
        ):
            args = (client, user, "bot:unitbot", cfg, [m])
            client.get_entity.return_value = Item(id=999, bot=True)
            self.assertFalse(await follow_trial(*args))
            client.get_entity.return_value = user
            self.assertEqual(
                sum(await asyncio.gather(*(follow_trial(*args) for _ in range(10)))), 1
            )
            client.send_message.assert_awaited_once_with(
                user, "/start trial", parse_mode=None
            )

    async def test_more_free_terms_do_not_authorize_payment(self):
        for text in [
            "Попробовать VPN бесплатно на 3 дня",
            "Test VPN free for 48 hours",
            "Забрать пробник на 24 часа бесплатно",
        ]:
            callback = tg.types.InlineButtonTypeCallback(data=b"trial")
            button = Item(text=text, button=Item(type=callback))
            msg = Item(out=False, media=None, raw_text="VPN", buttons=[[button]])
            self.assertEqual(tg.menu_actions(msg, {}), [button])
            callback.data = b"checkout_trial"
            self.assertEqual(tg.menu_actions(msg, {}), [])
