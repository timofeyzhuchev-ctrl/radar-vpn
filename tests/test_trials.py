import socket
import os, asyncio, secrets, unittest, time, shutil, tempfile
from unittest.mock import patch

from backend import trials, secure
import redis.asyncio as redis


class Permission(unittest.TestCase):
    def test_grants(self):
        text = (
            "VPN free trial /trial\nAutomated access and public redistribution allowed"
        )
        self.assertEqual(trials.policy(text), "/trial")
        self.assertEqual(
            trials.policy(
                "VPN бесплатный тест /free\nАвтоматическое получение и публичная раздача разрешены."
            ),
            "/free",
        )
        for invalid in (
            text + "\nPersonal use only",
            text + "\nPayment required",
            text.replace("allowed", "not allowed"),
            text.replace("/trial", "/buy"),
            "VPN free trial /start",
        ):
            self.assertIsNone(trials.policy(invalid))


@unittest.skipUnless(shutil.which("redis-server"), "requires redis-server")
class Trials(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = await asyncio.create_subprocess_exec(
            "redis-server",
            "--port",
            str(port),
            "--bind",
            "127.0.0.1",
            "--save",
            "",
            "--dir",
            folder,
            stdout=asyncio.subprocess.DEVNULL,
        )
        self.addAsyncCleanup(proc.wait)
        self.addCleanup(lambda: proc.terminate() if proc.returncode is None else None)
        client = redis.Redis(host="127.0.0.1", port=port)
        for _ in range(100):
            try:
                await client.ping()
                break
            except redis.ConnectionError:
                await asyncio.sleep(0.02)
        self.addAsyncCleanup(client.aclose)
        self.enterContext(patch.dict(os.environ, DATA_SECRET=secrets.token_hex(32)))
        self.enterContext(patch.object(secure, "remote", client))
        self.enterContext(
            patch.multiple(trials, guard=asyncio.Lock(), state={}, wake=asyncio.Event())
        )
        await trials.load()
        self.assertEqual(trials.status()["phase"], "idle")
        self.key = secrets.token_hex(36)
        pin = await trials.setting("pair")
        await trials.device(self.key, dict(action="pair", **pin), True)

    async def request(self, action="connect", generation=0):
        return await trials.device(
            self.key, dict(action=action, generation=generation, country="DE"), True
        )

    async def test_private_file_is_not_public_or_a_telegram_offer(self):
        from backend import app, subscription
        from fastapi import HTTPException
        from unittest.mock import AsyncMock
        import httpx

        token = secrets.token_hex(24)
        doc = "trojan://" + token + "@edge.invalid:443"
        with self.assertRaises(HTTPException):
            await app.private_import(
                dict(generation=0, text="https://private.invalid/path")
            )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app), base_url="https://localhost"
        ) as c:
            self.assertEqual(
                (
                    await c.post("/admin/profile", json=dict(generation=0, text=doc))
                ).status_code,
                401,
            )
            self.assertEqual(
                await app.private_import(dict(generation=0, text=doc)), dict(count=1)
            )
            await trials.load()
            self.assertNotIn(token.encode(), await secure.remote.get(trials.KEY))
            with patch.object(
                subscription, "messages", AsyncMock()
            ) as tg, patch.object(
                subscription, "trace", AsyncMock(return_value=("ip", "DE"))
            ), patch.object(
                subscription,
                "probe",
                AsyncMock(
                    return_value=dict(
                        checked=time.time(), node=trials.state["nodes"][0]
                    )
                ),
            ):
                await subscription.cycle(
                    [], lambda doc: [], lambda msg: None, AsyncMock()
                )
                tg.assert_not_awaited()
            self.assertNotIn(token, (await c.get("/v1/servers")).text)
            self.assertIn(token, str((await self.request())["servers"]))
            with self.assertRaises(HTTPException):
                await app.private_import(dict(generation=1, text=doc))
            await app.private_import(dict(generation=1, remove=True))
            self.assertNotIn(token, str(trials.state))
            self.assertEqual((await self.request())["phase"], "paused")

    async def test_delayed_delivery_never_reissues(self):
        from backend import subscription as sub
        from unittest.mock import AsyncMock

        await self.request()
        await trials.reserve("bot:unit", 123)
        await trials.finish(1, phase="paused", since=int(time.time()) - 60)
        with patch.object(sub, "messages", AsyncMock(return_value="")), patch.object(
            secure, "session", [1]
        ), patch.dict(sub.rules, {"bot:unit": {"auto": True}}):
            for _ in range(2):
                await trials.load()
                await sub.cycle(
                    ["bot:unit"], lambda text: [], lambda label: None, AsyncMock()
                )
            sub.messages.assert_awaited_once()
            self.assertEqual(sub.messages.await_args.args[:2], ("bot:unit", False))
            self.assertEqual(trials.status()["phase"], "paused")
            self.assertFalse(await trials.reserve("bot:other", 222))

    async def test_menu_recovery_limited_to_one_click(self):
        from backend import telegram_source as tg
        from unittest.mock import AsyncMock
        from types import SimpleNamespace as Item

        await self.request()
        await trials.reserve("bot:unit", 123)
        await trials.finish(
            1, phase="paused", operator=True, late_read=True, reason="menu"
        )
        expires = str(int(time.time()) + 300)
        with patch.dict(os.environ, RADAR_PENDING_MENU=expires):
            self.assertTrue(await trials.resume_menu())
        b = Item(
            text="🎁 Получить бесплатный пробный доступ",
            button=Item(type=tg.types.ButtonTypeDefault()),
            click=AsyncMock(),
        )
        msg = Item(out=False, raw_text="VPN", media=None, buttons=[[b]])
        cfg = dict(command="/start", auto=True)
        with patch.dict(tg.rules, {"bot:unit": cfg}), patch.object(
            tg.asyncio, "sleep", AsyncMock()
        ):
            await asyncio.gather(
                *(tg.accept_menu(msg, "bot:unit", cfg, recover=True) for _ in range(10))
            )
            await trials.load()
            self.assertFalse(await tg.accept_menu(msg, "bot:unit", cfg, recover=True))
            b.click.assert_awaited_once()
        await trials.finish(1, phase="paused")
        with patch.dict(os.environ, RADAR_PENDING_MENU=expires):
            self.assertFalse(await trials.resume_menu())

    async def test_operator_ticket_once(self):
        ticket = str(int(time.time()) + 600) + "-" + secrets.token_hex(12)
        with patch.multiple(secure, shared=True, session=[1]):
            self.assertEqual(
                sum(
                    await asyncio.gather(
                        *(trials.operator_request(ticket) for _ in range(10))
                    )
                ),
                1,
            )
            await trials.load()
            self.assertFalse(await trials.operator_request(ticket))
            self.assertTrue(await trials.reserve("bot:unit", 123))
            await trials.load()
            self.assertFalse(await trials.reserve("bot:another", 124))
            await trials.finish(1, phase="paused")
            self.assertFalse(
                await trials.operator_request(ticket[:11] + secrets.token_hex(12))
            )

    async def test_concurrent_and_restart(self):
        result = await asyncio.gather(*(self.request() for _ in range(10)))
        self.assertEqual({r["generation"] for r in result}, {1})
        result = await asyncio.gather(
            *(trials.reserve("bot:" + str(i), i) for i in range(1, 11))
        )
        self.assertEqual(sum(result), 1)
        await trials.load()
        self.assertFalse(await trials.reserve("bot:another", 12))
        await trials.finish(
            1,
            phase="held",
            reports=[{"checked": time.time(), "node": secrets.token_hex()}],
        )
        await trials.load()
        self.assertEqual(len((await self.request())["servers"]), 1)
        self.assertFalse(await trials.reserve("bot:another", 12))
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as result:
            await self.request("renew", 1)
        self.assertEqual(result.exception.status_code, 409)
        await trials.load()
        self.assertEqual(len((await self.request())["servers"]), 1)
        await trials.finish(1, remaining=0)
        await self.request("renew", 1)
        self.assertFalse(await trials.reserve("bot:renamed", 1))
        self.assertTrue(await trials.reserve("bot:another", 12))

    async def held_offer(self):
        await self.request()
        self.assertTrue(await trials.reserve("bot:current", 11))
        await trials.finish(
            1,
            phase="held",
            reports=[dict(checked=time.time(), id="original")],
            nodes=[dict(id="original")],
            remaining=500,
            expires=int(time.time() + 900),
        )
        return dict(action="extra", generation=1, confirmExtra=True, country="DE")

    async def test_extra_ten_taps_restart_and_success(self):
        from fastapi import HTTPException

        body = await self.held_offer()
        results = await asyncio.gather(
            *(trials.device(self.key, body, True) for _ in range(10)),
            return_exceptions=True
        )
        self.assertEqual(sum(isinstance(x, HTTPException) for x in results), 9)
        await trials.load()
        s = await self.request("status")
        self.assertEqual((s["phase"], s["pendingPrevious"]), ("seeking", 1))
        self.assertNotIn("original", str(s))
        self.assertFalse(await trials.reserve("bot:alias", 11))
        self.assertFalse(await trials.reserve("bot:current", 12))
        self.assertTrue(await trials.reserve("bot:second", 12))
        await trials.load()
        self.assertFalse(await trials.reserve("bot:third", 13))
        await trials.finish(
            2, phase="held", reports=[dict(id="replacement", checked=time.time())]
        )
        await trials.load()
        self.assertNotIn("previous", trials.state)
        self.assertEqual((await self.request())["servers"][0]["id"], "replacement")
        with self.assertRaises(HTTPException):
            await trials.device(self.key, body, True)

    async def two_offers(self):
        await trials.device(self.key, await self.held_offer(), True)
        self.assertTrue(await trials.reserve("bot:second", 12))
        await trials.finish(
            2,
            phase="held",
            reports=[dict(id="second", checked=time.time())],
            nodes=[dict(id="second")],
            link="https://example.invalid/private",
        )
        await trials.load()
        data = await self.request("status")
        self.assertEqual(len(data["subscriptions"]), 1)
        self.assertNotIn("private", str(data))
        self.assertNotIn("original", str(data))
        return dict(
            action="switch", code=data["subscriptions"][0]["slot"], generation=2
        )

    async def test_saved_switch_restart_and_race(self):
        body = await self.two_offers()
        outcomes = await asyncio.gather(
            *(trials.device(self.key, body, False) for _ in range(10)),
            return_exceptions=True
        )
        self.assertEqual(sum(isinstance(x, dict) for x in outcomes), 1)
        await trials.load()
        self.assertEqual(trials.state["phase"], "checking")
        self.assertFalse((await self.request("status"))["servers"])
        self.assertFalse(await trials.reserve("bot:unused", 13))
        await trials.finish(
            3, phase="held", reports=[dict(id="retested", checked=time.time())]
        )
        await trials.load()
        data = await self.request("status")
        self.assertEqual(data["servers"][0]["id"], "retested")
        self.assertEqual(len(data["subscriptions"]), 1)
        self.assertNotIn("private", str(data))
        self.assertEqual(trials.state["saved"][0]["source"], "bot:second")
        self.assertNotIn("saved", trials.state["saved"][0])
        self.assertEqual(len(trials.state["used"]), 2)

    async def test_reuse_on_expired_no_telegram(self):
        from backend import subscription as sub
        from unittest.mock import AsyncMock

        await self.two_offers()
        await trials.finish(2, remaining=0)
        response = await self.request("connect", 2)
        self.assertEqual(response["phase"], "checking")
        self.assertEqual(response["source"], "bot:current")
        self.assertFalse(response["servers"])
        with patch.object(sub, "messages", AsyncMock()) as send, patch.dict(
            sub.rules, {"bot:current": {"auto": True}}
        ), patch.object(sub, "identity", lambda n: n["id"]), patch.object(
            sub, "trace", AsyncMock(return_value=("baseline", "DE"))
        ), patch.object(
            sub,
            "probe",
            AsyncMock(return_value=dict(checked=time.time(), country="DE")),
        ) as check:
            await sub.cycle(
                ["bot:current"], lambda doc: [], lambda msg: None, AsyncMock()
            )
            send.assert_not_awaited()
            check.assert_awaited_once()
        await trials.load()
        self.assertEqual((await self.request("status"))["servers"][0]["id"], "original")
        self.assertEqual(len(trials.state["used"]), 2)
        self.assertFalse(trials.state["saved"])

    async def test_capacity_blocks_before_activation(self):
        from fastapi import HTTPException

        body = await self.held_offer()
        stored = [
            dict(trials.snapshot(trials.state), source="bot:saved" + str(i))
            for i in range(3)
        ]
        await trials.commit(dict(trials.state, saved=stored))
        with self.assertRaises(HTTPException):
            await trials.device(self.key, body, True)
        await trials.load()
        self.assertEqual(trials.state["phase"], "held")
        self.assertEqual(len(trials.state["saved"]), 3)
        self.assertFalse(await trials.reserve("bot:fifth", 15))

    async def test_switch_rollback_and_cleanup(self):
        body = await self.two_offers()
        await trials.device(self.key, body, False)
        await trials.finish(3, phase="paused", reports=[])
        await trials.load()
        self.assertEqual((await self.request("status"))["servers"][0]["id"], "second")
        self.assertEqual(len(trials.state["saved"]), 1)
        await trials.setting("unpair")
        self.assertFalse(trials.state["saved"])

    async def test_saved_expiration_and_owner(self):
        from fastapi import HTTPException

        body = await self.two_offers()
        with self.assertRaises(HTTPException):
            await trials.device(secrets.token_hex(36), body, True)
        with patch.object(time, "time", return_value=time.time() + 1000):
            self.assertFalse((await self.request("status"))["subscriptions"])
            with self.assertRaises(HTTPException):
                await trials.device(self.key, body, False)

    async def test_extra_rollback_preserves_history(self):
        body = await self.held_offer()
        await trials.device(self.key, body, True)
        self.assertTrue(await trials.reserve("bot:second", 12))
        await trials.load()
        await trials.finish(2, phase="paused", reason="captcha")
        await trials.finish(2, phase="expired", reports=[])
        await trials.load()
        s = await self.request()
        self.assertTrue(s["restored"])
        self.assertEqual(s["servers"][0]["id"], "original")
        self.assertEqual(set(trials.state["used"].values()), {11, 12})
        self.assertEqual(trials.state["remaining"], 500)
        self.assertNotIn(b"original", await secure.remote.get(trials.KEY))

    async def test_extra_confirmation_and_permissions(self):
        from fastapi import HTTPException

        body = await self.held_offer()
        for key, params, connected in [
            (self.key, dict(body, confirmExtra=False), True),
            (self.key, dict(body, confirmExtra="true"), True),
            (self.key, dict(body, generation=0), True),
            (self.key, body, False),
            ("f" * 72, body, True),
            (self.key, dict(body, country="??"), True),
        ]:
            with self.assertRaises(HTTPException):
                await trials.device(key, params, connected)
        with patch.object(secure, "cooldown", time.time() + 60), self.assertRaises(
            HTTPException
        ):
            await trials.device(self.key, body, True)
        await trials.setting("enable", False)
        with self.assertRaises(HTTPException):
            await trials.device(self.key, body, True)
        self.assertEqual(trials.state["generation"], 1)

    async def test_extra_no_matching_exit(self):
        from backend import subscription as sub
        from unittest.mock import AsyncMock

        body = await self.held_offer()
        await trials.device(self.key, body, True)
        await trials.reserve("bot:second", 12)
        await trials.finish(2, nodes=[dict(id="candidate")])
        with patch.object(sub, "identity", return_value="candidate"), patch.object(
            sub, "trace", AsyncMock(return_value=("direct", "DE"))
        ), patch.object(
            sub,
            "probe",
            AsyncMock(return_value=dict(checked=time.time(), country="US")),
        ):
            await sub.validate(2)
        self.assertTrue(trials.state["restored"])
        self.assertEqual((await self.request())["servers"][0]["id"], "original")

    async def test_extra_revoke_during_search(self):
        from fastapi import HTTPException

        await trials.device(self.key, await self.held_offer(), True)
        await trials.setting("unpair")
        await trials.load()
        with self.assertRaises(HTTPException):
            await self.request("status")
        self.assertFalse(trials.state.get("owner"))
        self.assertFalse(await trials.reserve("bot:another", 12))

    async def test_extra_expired_previous_never_restored(self):
        body = await self.held_offer()
        await trials.device(self.key, body, True)
        with patch.object(time, "time", return_value=time.time() + 1024):
            await trials.finish(2, phase="paused")
            self.assertFalse((await self.request("status"))["servers"])
            self.assertNotIn("previous", trials.state)

    async def test_stale_worker(self):
        await self.request()
        previous = trials.state
        await trials.reserve("bot:first", 11)
        trials.state = previous
        with self.assertRaises(ValueError):
            await trials.reserve("bot:second", 22)
        self.assertFalse(await trials.reserve("bot:third", 33))
        await trials.load()
        self.assertEqual(trials.status()["source"], "bot:first")

    async def test_expired_and_exhausted(self):
        await self.request()
        await trials.reserve("bot:first", 1)
        for expiry, left in [(int(time.time()) - 1, 10), (0, 0)]:
            await trials.finish(
                1,
                phase="held",
                expires=expiry,
                remaining=left,
                reports=[dict(checked=time.time())],
            )
            data = await self.request()
            self.assertEqual(data["phase"], "expired")
            self.assertFalse(data["servers"])
            self.assertFalse(await trials.reserve("bot:other", 2))

    async def test_private_and_revoked(self):
        import httpx
        from backend import app
        from fastapi import HTTPException

        await self.request()
        marker = secrets.token_hex(24)
        await trials.finish(
            1, phase="held", reports=[dict(checked=time.time(), node=marker)]
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app), base_url="https://localhost"
        ) as client:
            for url in ("/health", "/v1/servers"):
                self.assertNotIn(marker, (await client.get(url)).text)
            resp = await client.post("/v1/trial", json={"action": "status"})
            self.assertEqual(resp.status_code, 401)
            resp = await client.post(
                "/v1/trial",
                json={"action": "status"},
                headers={"Authorization": "Bearer " + self.key},
            )
            self.assertIn(marker, resp.text)
        self.assertNotIn(marker.encode(), await secure.remote.get(trials.KEY))
        await trials.setting("unpair")
        with self.assertRaises(HTTPException):
            await self.request()

    async def test_missing_telegram_and_manual_refresh(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException):
            await trials.device(self.key, dict(action="connect", generation=0), False)
        await self.request()
        await trials.finish(1, phase="paused")
        self.assertEqual((await self.request())["phase"], "paused")
        with self.assertRaises(HTTPException):
            await self.request("renew", 0)
        self.assertEqual((await self.request("renew", 1))["generation"], 2)

    async def test_trial_button_filters(self):
        from types import SimpleNamespace as Item
        from unittest.mock import AsyncMock
        from backend import telegram_source as tg, app

        testbot = AsyncMock()
        testbot.get_entity.return_value = Item(id=4321, bot=True)

        def button(kind, label="Free trial"):
            return Item(text=label, button=Item(type=kind), click=AsyncMock())

        pay = button(tg.types.InlineButtonTypeBuy())
        web = button(tg.types.InlineButtonTypeUrl(url="https://unit.invalid"))
        offer = button(tg.types.ButtonTypeDefault())
        captcha = button(tg.types.ButtonTypeDefault())
        msg = Item(
            out=False,
            raw_text="Welcome",
            file=None,
            media=None,
            buttons=[[pay, web, offer]],
            entities=[],
        )
        blocked = Item(
            out=False,
            raw_text="Payment required",
            file=None,
            media=None,
            buttons=[[captcha]],
            entities=[],
        )
        testbot.get_messages.side_effect = [[], [msg], [], []]
        self.assertFalse(tg.safe_inbox([blocked, msg]))
        with patch.object(tg, "client", return_value=testbot), patch.object(
            secure, "db", app.DB
        ), patch.object(secure, "current", "online"), patch.object(
            secure, "checked", 0
        ), patch.dict(
            tg.rules, {"bot:alpha": dict(auto=True, command="/start")}
        ), patch.object(
            tg.asyncio, "sleep", AsyncMock()
        ):
            await self.request()
            await tg.messages("bot:alpha", True)
            offer.click.assert_awaited_once()
            for other in (pay, web, captcha):
                other.click.assert_not_awaited()

    async def test_prior_chat_and_changed_grant_do_not_stall_discovery(self):
        from unittest.mock import AsyncMock
        from backend import subscription as sub

        names = ["bot:previous", "bot:changed"]
        await self.request()
        with patch.object(secure, "session", [1]), patch.dict(
            sub.rules, {name: dict(auto=True, command="/trial") for name in names}
        ), patch.object(
            sub, "acquire", AsyncMock(side_effect=[{}, ValueError("permission")])
        ) as fetch, patch.object(
            sub.discovery, "search", AsyncMock()
        ) as search:
            await sub.cycle(names, lambda doc: [], lambda label: None, AsyncMock())
            await trials.load()
            self.assertEqual(set(trials.state["skipped"]), set(names))
            self.assertEqual(trials.state["used"], {})
            await sub.cycle(names, lambda doc: [], lambda label: None, AsyncMock())
            self.assertEqual(fetch.await_count, 2)
            search.assert_awaited_once()

    async def test_ambiguous_delivery_does_not_try_second_provider(self):
        from unittest.mock import AsyncMock
        from backend import subscription as sub

        await self.request()
        names = ["bot:first", "bot:second"]

        async def interrupted(src, activate, allowed):
            if activate:
                self.assertTrue(await trials.reserve(src, 111))
            raise TimeoutError()

        with patch.object(secure, "session", [1]), patch.dict(
            sub.rules, {name: dict(auto=True, command="/trial") for name in names}
        ), patch.object(sub, "acquire", AsyncMock(side_effect=interrupted)) as fetch:
            with self.assertRaises(TimeoutError):
                await sub.cycle(names, lambda doc: [], lambda label: None, AsyncMock())
            await trials.load()
            self.assertEqual(trials.state["used"], {names[0]: 111})
            self.assertEqual({x.args[0] for x in fetch.await_args_list}, {names[0]})
            self.assertEqual(sum(x.args[1] is True for x in fetch.await_args_list), 1)

    async def test_bot_simulation(self):
        await self.bot_delivery(False)

    async def test_extra_trial_from_http_to_single_bot_and_back(self):
        await self.bot_delivery(True)

    async def bot_delivery(self, extra):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from backend import telegram_source as tg, subscription as sub, app

        testbot = AsyncMock()
        testbot.get_entity.return_value = SimpleNamespace(id=1234, bot=True)
        body = (
            "trojan://unit-test@edge.invalid:443\ntrojan://unit-test@backup.invalid:443"
        )
        msg = SimpleNamespace(
            out=False, raw_text=body, file=None, entities=[], buttons=[]
        )
        testbot.get_messages.side_effect = [[], [msg], [msg]]
        names = ["bot:alpha", "bot:beta"]
        reports = [
            OSError(),
            dict(checked=int(time.time()), country="DE", node={"proto": "trojan"}),
        ]
        with patch.object(tg, "client", return_value=testbot), patch.object(
            secure, "session", [1]
        ), patch.object(secure, "db", app.DB), patch.object(
            secure, "current", "online"
        ), patch.object(
            secure, "checked", 0
        ), patch.dict(
            tg.rules, {name: dict(auto=True, command="/trial") for name in names}
        ), patch.object(
            sub, "trace", AsyncMock(return_value=("ip", "DE"))
        ), patch.object(
            sub, "probe", AsyncMock(side_effect=reports)
        ), patch.object(
            tg.asyncio, "sleep", AsyncMock()
        ):
            if extra:
                import httpx

                body = await self.held_offer()
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app.app),
                    base_url="https://localhost",
                ) as c:
                    headers = {"Authorization": "Bearer " + self.key}
                    responses = await asyncio.gather(
                        *(
                            c.post("/v1/trial", json=body, headers=headers)
                            for _ in range(10)
                        )
                    )
                    self.assertEqual(sum(r.status_code == 200 for r in responses), 1)
                    self.assertTrue(
                        all(r.status_code in (200, 409, 429) for r in responses)
                    )
                await trials.load()
            else:
                await self.request()
            await sub.cycle(names, lambda doc: [], lambda label: None, AsyncMock())
            await trials.load()
            if extra:
                self.assertEqual(set(trials.state["used"].values()), {11, 1234})
                self.assertNotIn("previous", trials.state)
                self.assertEqual(trials.state["source"], names[0])
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app.app),
                    base_url="https://localhost",
                ) as c:
                    status = await c.post(
                        "/v1/trial", json={"action": "status"}, headers=headers
                    )
                    self.assertEqual(len(status.json()["servers"]), 1)
                    self.assertEqual(status.json()["servers"][0]["country"], "DE")
                    self.assertNotIn(
                        status.json()["servers"][0]["id"],
                        (await c.get("/v1/servers")).text,
                    )
            self.assertEqual((await self.request())["phase"], "held")
            self.assertEqual(trials.status()["total"], 2)
            testbot.send_message.assert_awaited_once()
            self.assertEqual(testbot.send_message.await_args.args[1], "/trial")


class Formats(unittest.TestCase):
    def test_feeds(self):
        from backend.adapters import records

        for text in (
            '{"outbounds":[{"type":"trojan","server":"unit.invalid","server_port":443,"password":"unit"}]}',
            "proxies:\n  - {type: trojan, server: unit.invalid, port: 443, password: unit}",
        ):
            self.assertEqual(len(records(text)), 1)

    def test_quota(self):
        from backend.subscription import quota

        self.assertEqual(
            quota("total=100; upload=30; download=20; expire=123"), (123, 50)
        )


class Attachments(unittest.TestCase):
    def test_qr(self):
        import io, zxingcpp
        from PIL import Image
        from backend.telegram_source import extract

        payload = "https://unit.invalid/list.txt"
        code = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode)
        raw = zxingcpp.write_barcode_to_image(code, scale=4)
        img = Image.frombytes("L", (raw.shape[1], raw.shape[0]), bytes(raw))
        f = io.BytesIO()
        img.save(f, format="PNG")
        self.assertEqual(extract(f.getvalue(), "image/png"), payload)
        self.assertEqual(extract(b"test", "text/plain"), "test")
        self.assertEqual(extract(b"x" * 1048577, "text/plain"), "")


class Distribution(unittest.TestCase):
    def test_private_subscription_link(self):
        from backend import app

        with patch.dict(
            os.environ,
            PRIVATE_FEED_PREFIXES="https://raw.githubusercontent.com/unit/sub/",
        ):
            url = "https://raw.githubusercontent.com/unit/sub/open?token=unit"
            self.assertEqual(app.trial_links(url), [url])
            self.assertFalse(app.subscription_links(url))
            self.assertFalse(app.trial_links(url.replace("open", "../private")))
            self.assertFalse(app.trial_links(url.replace("com/", "com.invalid/")))

    def test_approved_release(self):
        from backend import app

        url = app.release_base + "v7.1.100/RadarVPN.apk"
        release = dict(
            tag_name="v7.1.100",
            assets=[dict(state="uploaded", browser_download_url=url)],
        )
        self.assertEqual(app.newest([release], app.release_url), url)
        self.assertEqual(
            app.newest([dict(release, draft=True)], app.release_url), app.release_url
        )
        release["assets"][0][
            "browser_download_url"
        ] = "https://unit.invalid/RadarVPN.apk"
        self.assertEqual(app.newest([release], app.release_url), app.release_url)
