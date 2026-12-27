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
