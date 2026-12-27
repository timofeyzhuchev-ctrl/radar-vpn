import json, os, secrets, time, unittest
from unittest.mock import AsyncMock, patch
from backend import secure


class LoginTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.item = dict(
            phone="1 (202) 555-0142",
            api=" 12345 ",
            hash=secrets.token_hex(16),
            expires=int(time.time()) + 3600,
        )
        self.remote = AsyncMock()
        self.enterContext(
            patch.multiple(
                secure,
                remote=self.remote,
                shared=True,
                preset=None,
                session=None,
                started=0,
                cooldown=0,
            )
        )
        self.enterContext(
            patch.dict(
                os.environ,
                DATA_SECRET=secrets.token_hex(32),
                RADAR_TG_SETUP=json.dumps(self.item),
            )
        )

    def test_format(self):
        fields = secure.credentials(self.item)
        self.assertEqual(fields["phone"], "+12025550142")
        self.assertEqual(secure.credentials(fields), fields)
        for number in ("++1234567", "++", "01 12345678", "12x3456789"):
            self.assertIsNone(secure.credentials(dict(self.item, phone=number)))
        self.assertEqual(
            secure.client([fields["api"], fields["hash"], ""])._request_retries, 2
        )

    async def test_import(self):
        self.remote.get.side_effect = lambda key: self.remote.set.await_args.args[1]
        with patch.object(secure, "client") as client:
            await secure.load_preset()
            client.assert_not_called()
        self.assertNotIn("RADAR_TG_SETUP", os.environ)
        self.assertTrue(secure.status()["prepared"])
        self.assertLessEqual(self.remote.set.await_args.kwargs["ex"], 3600)
        for value in (self.item["hash"], "12025550142"):
            self.assertNotIn(value, json.dumps(secure.status()))
            self.assertNotIn(value.encode(), self.remote.set.await_args.args[1])
        await secure.load_preset()
        self.assertTrue(secure.prepared())
        self.remote.set.assert_awaited_once()
        await secure.clear_preset()
        self.remote.delete.assert_awaited_once_with(secure.PRESET_KEY)
        self.assertFalse(secure.prepared())

    async def test_expiration(self):
        secure.preset = dict(self.item, expires=0)
        self.assertEqual(
            await secure.authorize(dict(self.item, step="send", prepared=True)),
            {"error": "setup_expired"},
        )
        self.assertIsNone(secure.preset)

    async def test_active_session(self):
        secure.session = [1]
        await secure.load_preset()
        self.remote.set.assert_not_awaited()
        self.assertFalse(secure.prepared())
