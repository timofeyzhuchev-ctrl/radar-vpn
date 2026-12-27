import unittest, time
from types import SimpleNamespace as Item
from unittest.mock import AsyncMock, patch
from backend import seven, trials


class TestDirect(unittest.IsolatedAsyncioTestCase):
    def test_private_host(self):
        link = "https://sub.7vpn.io/sub/abcdefghijklmnop"
        self.assertEqual(seven.links(link), [link])
        for bad in [
            link.replace("io/", "io.invalid/"),
            link.replace("sub/", "login/"),
            link + "?bill",
            link.replace("https", "http"),
            link.replace("sub.", "user@"),
        ]:
            self.assertFalse(seven.links(bad))

    async def test_history_and_one(self):
        client = AsyncMock()
        client.return_value = Item(full_user=Item(about="VPN", bot_info=None))
        target = Item(username="sevenvpn_bot", id=123)
        state = dict(
            phase="seeking",
            operator=True,
            enabled=True,
            since=time.time(),
            only=seven.SOURCE,
            used={},
        )

        async def commit(new):
            state.update(new)

        with patch.object(trials, "state", state), patch.object(
            trials, "commit", commit
        ), patch.object(
            seven.secure, "remote", AsyncMock(exists=AsyncMock(return_value=False))
        ), patch.object(
            seven.asyncio, "sleep", AsyncMock()
        ):
            client.get_messages.side_effect = [[1], [], [], []]
            with self.assertRaisesRegex(ValueError, "prior_contact"):
                await seven.receive(client, target, True, set())
            client.send_message.assert_not_awaited()
            await seven.receive(client, target, True, set())
            await seven.receive(client, target, False, set())
            with self.assertRaises(ValueError):
                await seven.receive(client, target, True, set())
            client.send_message.assert_awaited_once_with(
                target, "/start", parse_mode=None
            )
            self.assertFalse(trials.eligible("bot:other"))

    def test_gate(self):
        def check(body):
            b = Item(
                text="Проверить подписку",
                button=Item(type=seven.types.InlineButtonTypeCallback(data=b"check")),
            )
            return seven.gate(
                [Item(out=False, raw_text=body, entities=[], buttons=[[b]])]
            )

        self.assertEqual(
            check("Подпишись на канал https://t.me/unitfeed")[0], "unitfeed"
        )
        self.assertFalse(check("Подпишись на канал https://t.me/unitfeed и @sponsor"))
        self.assertFalse(check("Подпишись на канал @unitfeed за 10 ₽"))

    async def test_copy_only(self):
        url = "https://feed.example/private/token-12345"
        btn = Item(
            text="Скопировать ссылку",
            button=Item(type=seven.types.InlineButtonTypeCopy(copy_text=url)),
        )
        msg = Item(out=False, buttons=[[btn]])
        self.assertEqual(seven.copied([msg]), url)
        msg.fwd_from = True
        self.assertIsNone(seven.copied([msg]))
        for bad in (
            "https://localhost/12345678912345",
            "https://127.0.0.1/12345678912345",
            "https://unit.invalid/checkout/123456789",
            "https://abc@unit.invalid/sub/abcdefghijklmnop",
        ):
            self.assertFalse(seven.valid_feed(bad))
        with patch("backend.protocols.resolve", AsyncMock(return_value="1.1.1.1")):
            address, options = await seven.pinned(url)
            self.assertEqual(address.host, "1.1.1.1")
            self.assertEqual(options["extensions"]["sni_hostname"], "feed.example")
