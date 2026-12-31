"""A real ephemeral Redis and ASGI, no network or provider trial is consumed."""

import asyncio
import json
import os
import secrets
import shutil
import socket
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace as Item
from telethon import functions
from backend import bot_partner, trials
import httpx
import redis.asyncio as redis
from backend import app, individual as personal, secure


def partner(name="alpha"):
    return dict(
        name=name,
        kind="device",
        claim="https://test.invalid/claim",
        status="https://test.invalid/status",
        token="unused-testing-only",
        free_only=True,
        automation_allowed=True,
        individual_delivery=True,
        enforces_limits=True,
        per_installation=True,
    )


def receipt(body, cred):
    return dict(
        subject=body["subject"],
        operation=body["operation"],
        status="active",
        free_trial=True,
        charged_minor=0,
        auto_renew=False,
        expires=personal.now() + 600,
        remaining=9216,
        subscription="\n".join(
            "trojan://" + cred + "@" + h + ".invalid:443"
            for h in ("edge", "backup", "edge", "broken")
        ),
    )


async def check(node, ip):
    if node["host"].startswith("broken"):
        raise OSError()
    return dict(
        checked=personal.now(),
        country="DE",
        latency=100,
        mbps=33,
        youtube=True,
        dnsLoss=0,
        stability=0.75,
        node=node,
    )


@unittest.skipUnless(shutil.which("redis-server"), "requires Redis")
class Individual(unittest.IsolatedAsyncioTestCase):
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
        self.db = redis.Redis(host="127.0.0.1", port=port)
        self.addAsyncCleanup(self.db.aclose)
        for _ in range(100):
            try:
                if await self.db.ping():
                    break
            except Exception:
                await asyncio.sleep(0.015)
        self.enterContext(
            patch.dict(
                os.environ,
                DATA_SECRET=secrets.token_hex(32),
                RADAR_FREE_PARTNERS=json.dumps([partner(), partner("beta")]),
            )
        )
        self.enterContext(patch.multiple(secure, remote=self.db, shared=True))
        self.enterContext(
            patch.object(personal, "trace", AsyncMock(return_value=("before", "US")))
        )
        self.enterContext(patch.object(personal, "probe", side_effect=check))
        self.enterContext(patch.object(personal, "gate", asyncio.Semaphore(2)))
        self.enterContext(patch.object(app, "edge", False))
        self.enterContext(patch.object(app, "limits", {}))
        self.a = secrets.token_hex(36)
        self.b = secrets.token_hex(36)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app), base_url="https://localhost"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.sent = []

        async def send(url, token, body):
            self.sent.append((url, body))
            await asyncio.sleep(0.02)
            return receipt(body, body["subject"][:20])

        self.send = self.enterContext(
            patch.object(personal, "request", side_effect=send)
        )

    async def call(self, key, action="claim", confirm=True, country=""):
        return await self.client.post(
            "/v2/access",
            headers={"Authorization": "Bearer " + key},
            json=dict(action=action, confirm=confirm, country=country),
        )

    async def test_two_devices_ten_taps_cached_restart_and_public_isolation(self):
        results = await asyncio.gather(
            *[self.call(self.a) for _ in range(10)], self.call(self.b)
        )
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(all(r.status_code == 200 for r in results))
        first = (await self.call(self.a, "status")).json()
        second = (await self.call(self.b, "status")).json()
        self.assertEqual(len(first["servers"]), 2)
        self.assertEqual(len(second["servers"]), 2)
        self.assertEqual(first["remaining"], 9216)
        secret = first["servers"][0]["node"]["auth"]
        self.assertNotIn(secret, json.dumps(second))
        self.assertNotIn(secret, (await self.client.get("/v1/servers")).text)
        self.assertNotIn(self.a, json.dumps(self.sent))
        for k in await self.db.keys(personal.PREFIX + "*"):
            value = await self.db.get(k)
            self.assertNotIn(secret.encode(), value)
            self.assertNotIn(self.a.encode(), value)
        # A fresh connection with no process-local subscription state.
        new = redis.Redis(
            **{
                k: v
                for k, v in self.db.connection_pool.connection_kwargs.items()
                if k in ("host", "port")
            }
        )
        self.addAsyncCleanup(new.aclose)
        with patch.object(secure, "remote", new):
            self.assertEqual((await self.call(self.a)).json(), first)
        self.assertEqual(len(self.sent), 2)

    async def test_no_provider_no_reservation_no_paid(self):
        for item in [
            [],
            [partner() | {"free_only": False}],
            [partner() | {"automation_allowed": False}],
            [partner() | {"per_installation": False}],
            [partner() | {"claim": "http://example.invalid"}],
        ]:
            with patch.dict(os.environ, RADAR_FREE_PARTNERS=json.dumps(item)):
                self.assertEqual((await self.call(self.a)).json()["phase"], "none")
        self.assertEqual(await self.db.dbsize(), 0)
        self.send.assert_not_awaited()

    async def test_device_cannot_choose_url_or_forge_action(self):
        self.assertEqual((await self.call(self.a, "renew")).status_code, 400)
        self.assertEqual((await self.call(self.a, confirm=False)).status_code, 400)
        self.assertEqual(
            (await self.call(self.a, country="https://example.org")).status_code, 400
        )
        self.assertEqual((await self.call("bad")).status_code, 401)
        self.assertEqual((await self.call(self.a, "status")).json()["phase"], "none")
        with patch.object(app, "edge", True):
            self.assertEqual((await self.call(self.a)).status_code, 404)
        with patch.object(secure, "shared", False):
            self.assertEqual((await self.call(self.a)).status_code, 503)
        self.send.assert_not_awaited()

    async def test_do_not_share_repeated_credentials(self):
        self.send.side_effect = lambda u, t, b: receipt(b, "same-credential")
        self.assertEqual((await self.call(self.a)).json()["phase"], "active")
        self.assertEqual((await self.call(self.b)).json()["servers"], [])

    async def test_ambiguous_delivery_no_second_issue(self):
        self.send.side_effect = TimeoutError()
        for _ in range(10):
            self.assertFalse((await self.call(self.a)).json()["servers"])
        self.send.assert_awaited_once()
        with patch.object(personal, "now", return_value=personal.now() + 75):
            await self.call(self.a)
            self.assertTrue(self.send.await_args.args[0].endswith("/status"))
        self.assertEqual(self.send.await_count, 2)

    async def test_interrupted_recheck_cannot_republish_old_credentials(self):
        self.assertEqual((await self.call(self.a)).json()["phase"], "active")
        key = personal.PREFIX + personal.digest(self.a)
        original = self.send.side_effect

        during = []

        async def interrupted(url, token, body):
            # Check what a new process would read before a response arrives.
            snapshot = json.loads(secure.box().decrypt(await self.db.get(key)))
            during.append(personal.view(snapshot)["phase"])
            raise asyncio.CancelledError()

        self.send.side_effect = interrupted
        owner = personal.digest(self.a)
        with patch.object(personal, "now", return_value=personal.now() + 90):
            with self.assertRaises(asyncio.CancelledError):
                await personal.locked(
                    self.db, key, owner, personal.providers(), "status", ""
                )
            self.assertEqual(during, ["unavailable"])
            self.assertEqual(
                (await self.call(self.a)).json(), {"phase": "unavailable", "servers": []}
            )
        self.send.side_effect = original
        with patch.object(personal, "now", return_value=personal.now() + 180):
            self.assertEqual((await self.call(self.a, "status")).json()["phase"], "active")
        self.assertEqual(
            [c.args[0].split("/")[-1] for c in self.send.await_args_list],
            ["claim", "status", "status"],
        )

    async def test_quota_and_ttl(self):
        self.send.side_effect = lambda u, t, b: receipt(b, "expired") | {"remaining": 0}
        self.assertEqual((await self.call(self.a)).json()["phase"], "expired")
        self.send.side_effect = lambda u, t, b: receipt(b, "stale") | {
            "expires": personal.now() - 1
        }
        self.assertEqual((await self.call(self.b)).json()["phase"], "expired")
        await self.call(self.b, "status")
        self.assertEqual(self.send.await_count, 2)

    async def test_server_does_not_forward_secrets_or_unknown_status(self):
        for extra in [
            {"auto_renew": True},
            {"charged_minor": 1},
            {"charged_minor": False},
            {"subject": "different"},
            {"operation": "wrong"},
            {"free_trial": False},
        ]:
            self.send.side_effect = lambda u, t, b: receipt(b, "wrong") | extra
            result = (await self.call(secrets.token_hex(36))).json()
            self.assertEqual(result, dict(servers=[], phase="unavailable"))

    async def test_hex_requires_eligibility_even_on_reinstall(self):
        p = partner() | dict(
            kind="hex",
            eligibility="https://issuer.invalid/subject",
            eligibility_token="unused-identity-token",
        )

        async def send(url, token=None, body=None, feed=False):
            if url.endswith("subject"):
                return {
                    "eligible": True,
                    "verified_person": True,
                    "external_user_id": "stable-user",
                }
            if feed:
                return ("trojan://test@edge.invalid:443", (personal.now() + 600, 100))
            self.assertEqual(url, personal.HEX + "/api/v1/vpn/subscriptions/trial")
            return dict(
                success=True,
                custom_id=body["custom_id"],
                charged_minor=0,
                subscription=dict(
                    external_user_id="stable-user",
                    is_trial=True,
                    status="active",
                    auto_renew=False,
                    price_minor=0,
                    access_ready=True,
                    end_date=personal.datetime.fromtimestamp(
                        personal.now() + 1800, __import__("datetime").timezone.utc
                    ).isoformat(),
                    subscription_url=personal.HEX + "/sub/onlytest",
                ),
            )

        with patch.dict(os.environ, RADAR_FREE_PARTNERS=json.dumps([p])):
            self.send.side_effect = lambda *args: dict(eligible=False)
            self.assertEqual((await self.call(self.a)).json()["phase"], "none")
            self.send.side_effect = send
            self.assertEqual((await self.call(self.a)).json()["phase"], "active")
            self.assertEqual((await self.call(self.b)).json()["phase"], "none")
            self.assertEqual(
                sum(c.args[0].endswith("/trial") for c in self.send.await_args_list), 1
            )

    async def test_poll_after_short_http_deadline(self):
        with patch.dict(personal.WAIT, claim=0):
            self.assertEqual((await self.call(self.a)).json()["phase"], "checking")
        await asyncio.gather(*personal.pending)
        self.assertEqual((await self.call(self.a, "status")).json()["phase"], "active")
        self.send.assert_awaited_once()

    async def test_public_cache_always_excludes_personal_rows(self):
        # Even an accidental write to the wrong table must not expose keys.
        from unittest.mock import Mock

        store = Mock()
        store.execute.return_value = [
            (
                flag,
                personal.now(),
                secure.box().encrypt(
                    json.dumps(
                        {
                            flag: True,
                            "node": {"auth": "private-sentinel"},
                            "expires": 0,
                            "dnsLoss": 0,
                        }
                    ).encode()
                ),
            )
            for flag in ("individual", "trial", "private")
        ]
        with patch.object(app, "DB", store):
            self.assertEqual(
                (await self.client.get("/v1/servers")).json()["servers"], []
            )

    async def test_country_filter_and_no_automatic_replacement(self):
        providers = [
            partner() | {"countries": ["US"]},
            partner("beta") | {"countries": ["DE"]},
        ]
        with patch.dict(os.environ, RADAR_FREE_PARTNERS=json.dumps(providers)):
            self.assertEqual(
                (await self.call(self.a, country="JP")).json()["phase"], "none"
            )
            self.send.assert_not_awaited()
            self.assertEqual(
                (await self.call(self.a, country="DE")).json()["phase"], "active"
            )
            self.assertEqual(
                self.sent[0][1]["subject"],
                personal.digest("beta:" + personal.digest(self.a)),
            )
            await self.call(self.a, country="US")
            self.send.assert_awaited_once()
            with patch.object(personal, "now", return_value=personal.now() + 700):
                self.assertEqual(
                    (await self.call(self.a, "status")).json()["phase"], "expired"
                )
                self.send.assert_awaited_once()
                # Advancing Python time alone does not advance the Redis clock.
                self.assertEqual(
                    (await self.call(self.a, country="US")).json()["phase"], "checking"
                )
                self.send.assert_awaited_once()
                cooldown = personal.PREFIX + personal.digest(self.a) + ":cooldown"
                self.assertTrue(await self.db.expire(cooldown, 0))
                self.assertEqual(
                    (await self.call(self.a, country="US")).json()["phase"], "active"
                )
                self.assertEqual(len(self.sent), 2)

    async def test_long_feed_rotates_instead_of_retrying_the_same_first_pair(self):
        seen = []

        async def record(nodes):
            seen.append([node["host"] for node in nodes])
            return []

        with patch.object(personal, "verify", side_effect=record):
            await self.call(self.a)
            with patch.object(personal, "now", return_value=personal.now() + 90):
                await self.call(self.a, "status")
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(seen[0][0], seen[1][0])
        self.assertEqual(set(seen[0]), set(seen[1]))
        self.assertEqual(sum(url.endswith("/claim") for url, _ in self.sent), 1)

    async def test_forty_independent_clients_across_batches(self):
        devices = [secrets.token_hex(36) for _ in range(40)]

        async def batch(action):
            responses = []
            for i in range(0, len(devices), 10):
                responses.extend(
                    await asyncio.gather(
                        *(self.call(d, action) for d in devices[i : i + 10])
                    )
                )
            self.assertTrue(all(r.status_code == 200 for r in responses))
            self.assertTrue(all(r.json()["phase"] == "active" for r in responses))
            return [{s["node"]["auth"] for s in r.json()["servers"]} for r in responses]

        issued = await batch("claim")
        restored = await batch("status")
        self.assertEqual(len(self.sent), len(devices))
        self.assertEqual(issued, restored)
        self.assertTrue(all(len(group) == 1 for group in issued))
        self.assertEqual(len(set().union(*issued)), len(devices))

    def telegram(self):
        self.enterContext(
            patch.dict(
                os.environ,
                RADAR_PRIVATE_OFFERS="1",
                RADAR_EDGE="0",
                RADAR_FREE_PARTNERS="[]",
            )
        )
        tg = AsyncMock()
        self.enterContext(
            patch.multiple(
                secure,
                client=lambda: tg,
                lock=asyncio.Lock(),
                session=True,
                cooldown=0,
                current="online",
                checked=0,
            )
        )
        self.enterContext(
            patch.object(trials, "state", {"phase": "idle", "enabled": True})
        )
        self.enterContext(patch.multiple(bot_partner, directory={}, POLL_DELAYS=(0,)))
        target = Item(username="ExampleVpnBot", id=7521, bot=True)
        self.target = target
        self.profile = Item(
            about=bot_partner.GRANT,
            bot_info=Item(
                description="",
                commands=[
                    Item(command=c, description="Free trial")
                    for c in bot_partner.COMMANDS
                ],
            ),
        )
        tg.side_effect = lambda req: (
            Item(chats=[], users=[target])
            if isinstance(req, functions.contacts.SearchRequest)
            else Item(full_user=self.profile)
        )
        tg.is_user_authorized.return_value = True
        tg.get_entity.return_value = target
        tg.send_message.return_value = Item(id=41)
        self.overrides = {}

        def reply(*args, **kwargs):
            body = json.loads(tg.send_message.await_args.args[1].split(" ", 1)[1])
            data = receipt(body, body["subject"][:20])
            data.update(self.overrides)
            return [
                Item(
                    raw_text=json.dumps(data),
                    id=42,
                    sender_id=7521,
                    reply_to_msg_id=41,
                    out=False,
                    buttons=None,
                    media=None,
                    fwd_from=None,
                    via_bot_id=None,
                    edit_date=None,
                )
            ]

        tg.get_messages.side_effect = reply
        return tg

    async def test_telegram_redis_ten_taps_two_devices_and_restart(self):
        tg = self.telegram()
        await self.call(self.a, "status")
        await self.call(self.a, confirm=False)
        tg.connect.assert_not_awaited()
        await asyncio.gather(*(self.call(self.a) for _ in range(10)))
        first = (await self.call(self.a, "status")).json()
        self.assertEqual(first["phase"], "active")
        health = await self.client.get("/health")
        self.assertIs(health.json()["offersListed"], True)
        self.assertNotIn("examplevpnbot", health.text.lower())
        self.assertNotIn("tg_7521", health.text)
        self.assertEqual(len(first["servers"]), 2)
        self.assertEqual(first["remaining"], 9216)
        tg.send_message.assert_awaited_once()
        sent = tg.send_message.await_args.args[1]
        self.assertTrue(sent.startswith("/radar_trial "))
        self.assertNotIn(self.a, sent)
        self.assertEqual(
            set(json.loads(sent.split(" ", 1)[1])),
            {"subject", "operation", "free_only", "auto_renew"},
        )
        await self.call(self.b)
        tg.send_message.assert_awaited_once()
        await self.db.delete(personal.PREFIX + "tg-send")
        second = (await self.call(self.b)).json()
        self.assertEqual(second["phase"], "active")
        secret = first["servers"][0]["node"]["auth"]
        self.assertNotIn(secret, json.dumps(second))
        self.assertNotIn(secret, (await self.client.get("/v1/servers")).text)
        bot_partner.directory.clear()
        await self.db.delete(personal.PREFIX + "tg-send")
        with patch.object(personal, "now", return_value=personal.now() + 90):
            restored = (await self.call(self.a)).json()
        self.assertEqual(restored["phase"], "active")
        self.assertEqual(tg.send_message.await_count, 3)
        self.assertEqual(
            tg.send_message.await_args.args[1],
            sent.replace("/radar_trial ", "/radar_status "),
        )
        self.send.assert_not_called()

    async def test_telegram_uncertain_reply_is_never_claimed_again(self):
        tg = self.telegram()
        tg.get_messages.side_effect = None
        tg.get_messages.return_value = []
        self.assertEqual((await self.call(self.a)).json()["servers"], [])
        await self.call(self.a)
        tg.send_message.assert_awaited_once()
        bot_partner.directory.clear()
        await self.db.delete(personal.PREFIX + "tg-send")
        with patch.object(personal, "now", return_value=personal.now() + 90):
            await self.call(self.a)
        self.assertEqual(tg.send_message.await_count, 2)
        self.assertTrue(tg.send_message.await_args.args[1].startswith("/radar_status "))

    async def test_telegram_no_ungranted_delivery_or_changed_bot(self):
        tg = self.telegram()
        self.profile.about = "Free VPN trial"
        await self.call(self.a)
        tg.send_message.assert_not_awaited()
        for grant in [
            bot_partner.GRANT + "\npaid",
            bot_partner.GRANT + "\nзапрещено",
            bot_partner.GRANT_RU + "\nОплата",
        ]:
            self.profile.about = grant
            self.assertFalse(bot_partner.register(self.target, self.profile))
        self.profile.about = bot_partner.GRANT_RU
        self.assertTrue(bot_partner.register(self.target, self.profile))
        tg.get_entity.return_value = Item(
            id=9999, username=self.target.username, bot=True
        )
        await self.call(self.a)
        tg.send_message.assert_not_awaited()
        tg.get_entity.return_value = self.target
        self.assertTrue(bot_partner.register(self.target, self.profile))
        self.profile.about = "Free VPN trial"
        await self.db.delete(personal.PREFIX + "tg-send")
        await self.call(self.b)
        tg.send_message.assert_not_awaited()
        self.assertFalse(bot_partner.providers())

    async def test_telegram_rejects_wrong_subject_prices_and_renewals(self):
        tg = self.telegram()
        for overrides in (
            dict(subject="other"),
            dict(operation="other"),
            dict(charged_minor=1),
            dict(auto_renew=True),
            dict(redirect="https://example.invalid"),
            dict(free_trial=False),
        ):
            await self.db.delete(personal.PREFIX + "tg-send")
            self.overrides = overrides
            self.assertEqual(
                (await self.call(secrets.token_hex(36))).json()["servers"], []
            )
        self.assertEqual(tg.send_message.await_count, 6)
        personal.probe.assert_not_called()

    async def test_telegram_operator_switch_and_inbox_isolation(self):
        from backend import telegram_source

        tg = self.telegram()
        trials.state["enabled"] = False
        await self.call(self.a)
        tg.connect.assert_not_awaited()
        trials.state["enabled"] = True
        trials.state["used"] = {"bot:old": self.target.id}
        self.assertFalse(bot_partner.register(self.target, self.profile))
        trials.state["used"] = {}
        self.assertEqual((await self.call(self.a)).json()["phase"], "active")
        self.assertTrue(
            await self.db.exists("radar:personal:tg-inbox:" + str(self.target.id))
        )
        src = "bot:" + self.target.username
        with patch.dict(telegram_source.rules, {src: dict(auto=True)}), patch.object(
            telegram_source, "client", return_value=tg
        ):
            self.assertEqual(bot_partner.providers(), [])
            with self.assertRaisesRegex(ValueError, "individual_inbox"):
                await telegram_source.messages(src)
        tg.send_message.assert_awaited_once()

    async def test_telegram_refuse_ambiguous_reply_and_unsafe_receipts(self):
        tg = self.telegram()
        await self.call(self.a)
        reply = tg.get_messages.side_effect()[0]
        for key, value in [
            ("sender_id", 1),
            ("reply_to_msg_id", 2),
            ("edit_date", 1),
            ("buttons", [[1]]),
            ("reply_markup", True),
            ("raw_text", '{"status":"active","status":"expired"}'),
        ]:
            with patch.object(reply, key, value, create=True):
                with self.assertRaises(ValueError):
                    await bot_partner.receipt(reply, 41, 7521)

    def standard_bot(self):
        tg = self.telegram()
        self.profile.about = (
            "VPN free trial\nAutomated access and public redistribution allowed"
        )
        self.profile.bot_info.commands = [
            Item(command="trial", description="Free trial")
        ]
        quota = f"expire={personal.now()+600} total=16000 download=3000 upload=1000"
        self.reply = Item(
            id=42,
            reply_to_msg_id=41,
            sender_id=self.target.id,
            out=False,
            raw_text=quota
            + "\n"
            + receipt(dict(subject="s", operation="p"), "onlyOne")["subscription"],
            buttons=None,
            edit_date=None,
            fwd_from=None,
            via_bot_id=None,
            media=None,
        )
        tg.get_messages.side_effect = lambda *a, **kw: (
            [self.reply] if kw.get("min_id") == 41 else []
        )
        return tg

    async def test_iphone_telegram_search_requires_separate_confirmation(self):
        tg = self.standard_bot()
        found = (await self.call(self.a, "telegram_search", False)).json()
        self.assertEqual(found, {"phase": "telegram_found", "servers": []})
        self.assertEqual((await self.call(self.a, "telegram_claim", False)).status_code, 400)
        self.assertEqual((await self.call(self.b, "telegram_claim")).json()["phase"], "telegram_stale")
        tg.send_message.assert_not_awaited()
        active = (await self.call(self.a, "telegram_claim")).json()
        self.assertEqual(active["phase"], "active")
        self.assertEqual((await self.call(self.a, "telegram_search")).json()["phase"], "active")
        tg.send_message.assert_awaited_once()
        self.send.assert_not_awaited()

    async def test_iphone_listed_only_skips_used_and_starts_one_after_consent(self):
        tg = self.immediate_trial()
        self.enterContext(patch.dict(os.environ, RADAR_TRIAL_CANDIDATES=
            "@FirstBot, firstbot https://invalid.invalid/ SecondBot ThirdBot"))
        self.target.username = "SecondBot"
        used = Item(id=14, username="FirstBot", bot=True)
        await self.db.set("radar:v6:claimed:14", "1")
        resolved = []

        def dispatch(req):
            if isinstance(req, functions.contacts.ResolveUsernameRequest):
                resolved.append(req.username)
                return Item(users=[used if req.username == "firstbot" else self.target])
            self.assertIsInstance(req, functions.users.GetFullUserRequest)
            return Item(full_user=self.profile)

        tg.side_effect = dispatch
        self.assertEqual(await secure.discover("vpn", set()), [])
        for _ in range(2):
            response = (await self.call(self.a, "telegram_search", False)).json()
            self.assertEqual(response, {"phase": "telegram_found", "servers": []})
        self.assertEqual(resolved, ["firstbot", "secondbot"])
        tg.send_message.assert_not_awaited()
        self.assertEqual((await self.call(self.b, "telegram_claim")).json()["phase"], "telegram_stale")
        result = (await self.call(self.a, "telegram_claim")).json()
        self.assertEqual(result["phase"], "active")
        self.assertEqual(tg.send_message.await_args.args, (self.target, "/start"))
        await self.call(self.a, "telegram_claim")
        tg.send_message.assert_awaited_once()
        self.send.assert_not_awaited()

    async def test_iphone_listed_only_rejects_stale_or_unlisted_bots(self):
        tg = self.standard_bot()
        self.assertEqual((await self.call(self.a, "telegram_search")).json()["phase"], "telegram_found")
        tg.reset_mock()
        with patch.dict(os.environ, RADAR_TRIAL_MODE="listed", RADAR_TRIAL_CANDIDATES=""):
            self.assertEqual((await self.call(self.a, "telegram_claim")).json()["phase"], "telegram_stale")
            result = (await self.call(self.b, "telegram_search", False)).json()
            self.assertTrue(result["search"]["empty"])
            self.assertEqual((await self.call(self.b)).json()["servers"], [])
        tg.assert_not_awaited()
        tg.send_message.assert_not_awaited()

    async def test_iphone_failed_menu_can_be_replaced_only_after_new_consent(self):
        tg = self.immediate_trial()
        key = personal.PREFIX + personal.digest(self.a)
        old = dict(kind="telegram", bot=dict(uid=123), operation="previous",
                   at=personal.now()-3600, reports=[], sent_id=55)
        encoded = secure.box().encrypt(json.dumps(old).encode())
        await self.db.set(key, encoded)
        await self.db.set("radar:v6:claimed:123", "1")
        await self.db.set(key + ":cooldown", "1", ex=30)
        delayed = (await self.call(self.a, "telegram_search", False)).json()
        self.assertTrue(delayed["search"]["previous"])
        await self.db.delete(key + ":cooldown")
        for _ in range(2):
            offer = (await self.call(self.a, "telegram_search", False)).json()
            self.assertEqual(offer, dict(phase="telegram_found", replace=True, servers=[]))
        self.assertEqual((await self.call(self.a, "telegram_claim")).json()["phase"], "telegram_stale")
        self.assertEqual((await self.call(self.a, "telegram_replace", False)).status_code, 400)
        self.assertEqual(await self.db.get(key), encoded)
        tg.send_message.assert_not_awaited()
        result = (await self.call(self.a, "telegram_replace")).json()
        self.assertEqual(result["phase"], "active")
        self.assertTrue(await self.db.exists("radar:v6:claimed:123"))
        self.assertEqual((await self.call(self.a, "telegram_replace")).json()["phase"], "active")
        tg.send_message.assert_awaited_once()

    async def test_iphone_priority_queue_then_search_without_exposing_handles(self):
        tg = self.immediate_trial()
        listed = Item(id=51, username="FirstVpnBot", bot=True)
        checks = []
        self.enterContext(patch.dict(os.environ, RADAR_TRIAL_MODE="priority",
                                     RADAR_TRIAL_CANDIDATES=listed.username))

        def dispatch(req):
            if isinstance(req, functions.contacts.ResolveUsernameRequest):
                checks.append(req.username)
                return Item(users=[listed])
            if isinstance(req, functions.contacts.SearchRequest):
                checks.append("search")
                return Item(chats=[], users=[listed, self.target])
            checks.append(req.id.id)
            return Item(full_user=self.profile)

        tg.side_effect = dispatch
        await self.db.set("radar:v6:claimed:51", "1")
        result = (await self.call(self.a, "telegram_search", False)).json()
        self.assertEqual(result, {"phase": "telegram_found", "servers": []})
        self.assertEqual(checks, ["firstvpnbot", 51, "search", self.target.id])
        tg.send_message.assert_not_awaited()
        active = (await self.call(self.a, "telegram_claim")).json()
        self.assertEqual(active["phase"], "active")
        tg.send_message.assert_awaited_once()
        self.assertEqual(tg.send_message.await_args.args, (self.target, "/start"))

    async def test_iphone_priority_skips_global_search_on_match_and_during_pause(self):
        tg = self.immediate_trial()
        self.enterContext(patch.dict(os.environ, RADAR_TRIAL_MODE="priority",
                                     RADAR_TRIAL_CANDIDATES=self.target.username))
        tg.side_effect = lambda req: (Item(users=[self.target])
            if isinstance(req, functions.contacts.ResolveUsernameRequest)
            else Item(full_user=self.profile))
        result = (await self.call(self.a, "telegram_search", False)).json()
        self.assertEqual(result["phase"], "telegram_found")
        other = (await self.call(self.b, "telegram_search", False)).json()
        self.assertTrue(other["search"]["recent"])
        self.assertFalse(any(isinstance(c.args[0], functions.contacts.SearchRequest)
                             for c in tg.await_args_list))
        tg.send_message.assert_not_awaited()

    async def test_iphone_checks_beyond_first_three_profiles(self):
        tg = self.standard_bot()
        bots = [Item(id=i, username=f"Other{i}Bot", bot=True) for i in range(1, 10)]
        def dispatch(req):
            if isinstance(req, functions.contacts.SearchRequest):
                return Item(users=bots+[self.target], chats=[])
            return Item(full_user=self.profile if req.id.id == self.target.id else Item(about="", bot_info=None))
        tg.side_effect = dispatch
        result = (await self.call(self.a, "telegram_search", False)).json()
        self.assertEqual(result["phase"], "telegram_found")
        self.assertEqual(tg.await_count, 11)
        tg.send_message.assert_not_awaited()

    async def test_iphone_partial_matches_are_public_not_automatic(self):
        tg = self.telegram()
        self.target.username = "ExampleWireBot"
        self.profile.about = "WireGuard free trial"
        self.profile.bot_info.commands = []
        initial = (await self.call(self.a, "telegram_search", False)).json()
        self.assertEqual(initial["phase"], "telegram_empty")
        self.assertEqual(initial["search"]["publicBots"], ["ExampleWireBot"])
        self.assertEqual(initial["search"]["reviewed"], 1)
        self.assertLessEqual(initial["retryAfter"], 180)
        count = tg.await_count
        cached = (await self.call(self.b, "telegram_search", False)).json()
        self.assertTrue(cached["search"]["cached"])
        self.assertEqual(tg.await_count, count)
        tg.send_message.assert_not_awaited()

    async def test_iphone_telegram_empty_is_read_only(self):
        tg = self.telegram()
        tg.side_effect = lambda req: Item(users=[], chats=[])
        result = (await self.call(self.a, "telegram_search", False)).json()
        self.assertEqual(result["phase"], "telegram_empty")
        self.assertGreater(result["retryAfter"], 0)
        tg.send_message.assert_not_awaited()

    async def test_standard_one_grant_for_entire_service(self):
        tg = self.standard_bot()
        await asyncio.gather(*(self.call(self.a) for _ in range(10)))
        first = (await self.call(self.a, "status")).json()
        self.assertEqual(first["phase"], "active")
        self.assertEqual(len(first["servers"]), 2)
        self.assertEqual(first["remaining"], 12000)
        self.assertEqual(tg.send_message.await_args.args[1], "/trial")
        self.assertNotIn("onlyOne", (await self.client.get("/v1/servers")).text)
        self.assertTrue(await self.db.exists("radar:v6:claimed:7521"))
        self.assertFalse(bot_partner.providers())
        await self.db.delete(personal.PREFIX + "tg-send", "radar:personal:tg-search")
        self.assertEqual((await self.call(self.b)).json()["servers"], [])
        with patch.object(personal, "now", return_value=personal.now() + 90):
            self.assertEqual((await self.call(self.a)).json()["phase"], "active")
        tg.send_message.assert_awaited_once()

    async def test_standard_single_missing_reply_never_reissues(self):
        tg = self.standard_bot()
        original = tg.get_messages.side_effect
        tg.get_messages.side_effect = lambda *a, **kw: []
        self.assertEqual((await self.call(self.a)).json()["servers"], [])
        tg.get_messages.side_effect = original
        await self.db.delete(personal.PREFIX + "tg-send")
        with patch.object(personal, "now", return_value=personal.now() + 91):
            self.assertEqual(
                (await self.call(self.a, "status")).json()["phase"], "active"
            )
        tg.send_message.assert_awaited_once()

    async def test_standard_decline_existing_chat_conflicting_terms_or_missing_permission(
        self,
    ):
        tg = self.standard_bot()
        about = self.profile.about
        for bad in [
            about.splitlines()[0],
            about + "\nManual delivery",
            about + "\nКупить",
            about + "\nOnly for personal use",
            about + "\nКарта обязательна",
            about + "\nс автопродлением",
        ]:
            self.profile.about = bad
            self.assertFalse(bot_partner.register(self.target, self.profile))
        self.profile.about = about
        tg.get_messages.side_effect = lambda *a, **kw: [self.reply]
        await self.call(self.a)
        tg.send_message.assert_not_awaited()

    async def test_standard_does_not_accept_ambiguous_stale_or_unsafe_reply(self):
        tg = self.standard_bot()
        record = {"sent_id": 41}
        for change in (
            dict(reply_to_msg_id=None),
            dict(noforwards=True),
            dict(edit_date=10),
            dict(raw_text="free trial expire=123 expire=124"),
            dict(raw_text="https://test.invalid"),
            dict(raw_text="Free trial"),
            dict(raw_text="Оплата expire=1987654321"),
        ):
            with patch.multiple(self.reply, create=True, **change):
                with self.assertRaises(ValueError):
                    await bot_partner.single_delivery(
                        tg, self.target, {}, record, False, None, lambda: True
                    )
        tg.send_message.assert_not_awaited()

    async def test_standard_file_russian_authorization(self):
        tg = self.standard_bot()
        self.profile.about = "VPN бесплатный тест\nАвтоматическое получение и публичная раздача разрешены."
        self.profile.bot_info.commands = [
            Item(command="get_trial", description="Бесплатный тест")
        ]
        self.reply.media = Item()
        self.reply.file = Item(size=123, mime_type="text/plain")
        self.reply.download_media = AsyncMock(
            return_value=self.reply.raw_text.split("\n", 1)[1].encode()
        )
        self.reply.raw_text = self.reply.raw_text.split("\n", 1)[0]
        self.assertEqual((await self.call(self.a)).json()["phase"], "active")
        self.assertEqual(tg.send_message.await_args.args[1], "/get_trial")

    async def test_standard_pinned_bot_changed_before_send_does_not_strand_device(self):
        tg = self.standard_bot()
        self.assertTrue(bot_partner.register(self.target, self.profile))
        tg.get_entity.return_value = Item(
            id=99, username=self.target.username, bot=True
        )
        self.assertEqual((await self.call(self.a)).json()["servers"], [])
        tg.send_message.assert_not_awaited()
        self.assertTrue(await self.db.exists("radar:v6:claimed:7521"))
        self.assertFalse(
            await self.db.exists(personal.PREFIX + personal.digest(self.a))
        )
        self.assertFalse((await self.call(self.a, "status")).json()["servers"])
        self.assertFalse(self.sent)

    async def test_standard_repeated_offer_not_obtained_across_installations(self):
        tg = self.standard_bot()
        responses = await asyncio.gather(
            *(self.call(self.a if n % 2 else self.b) for n in range(10))
        )
        self.assertTrue(all(r.status_code == 200 for r in responses))
        tg.send_message.assert_awaited_once()
        first, second = [
            (await self.call(k, "status")).json()["servers"] for k in (self.a, self.b)
        ]
        self.assertEqual(sorted([len(first), len(second)]), [0, 2])

    async def test_empty_telegram_phrase_falls_back_to_name_without_extra_claim(self):
        tg = self.standard_bot()
        requests = []

        def dispatch(req):
            if isinstance(req, functions.contacts.SearchRequest):
                requests.append(req.q)
                return Item(chats=[], users=[self.target] if req.q == "vpn" else [])
            return Item(full_user=self.profile)

        tg.side_effect = dispatch
        result = (await self.call(self.a)).json()
        self.assertEqual(result["phase"], "active")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[-1], "vpn")
        tg.send_message.assert_awaited_once()
        await self.call(self.b)
        self.assertEqual(len(requests), 2)
        tg.send_message.assert_awaited_once()

    async def test_no_bot_results_stop_and_short_query_does_not_repeat(self):
        tg = self.telegram()
        tg.side_effect = lambda req: Item(users=[], chats=[])
        self.assertEqual((await self.call(self.a)).json()["phase"], "none")
        self.assertEqual(tg.await_count, 2)
        self.assertEqual(tg.await_args.args[0].q, "vpn")
        self.assertEqual((await self.call(self.b)).json()["phase"], "none")
        self.assertEqual(tg.await_count, 2)
        await secure.discover("VPN", set(), individual_only=True)
        self.assertEqual(tg.await_count, 3)
        tg.send_message.assert_not_awaited()

    async def test_discovery_floodwait_never_runs_fallback(self):
        tg = self.telegram()
        tg.side_effect = bot_partner.errors.FloodWaitError(request=None, capture=45)
        with patch.object(secure, "backoff", new_callable=AsyncMock) as backoff:
            await self.call(self.a)
            backoff.assert_awaited_once_with(45)
        self.assertEqual(tg.await_count, 1)
        tg.send_message.assert_not_awaited()

    async def test_next_windows_rotate_seven_bots_even_when_reordered(self):
        from backend import tg_metrics
        self.enterContext(patch.dict(tg_metrics.hours, clear=True))
        self.enterContext(patch.dict(tg_metrics.review_hours, clear=True))
        tg = self.telegram()
        bots = [Item(id=i, username=f"Free{i}Bot", bot=True) for i in range(1, 8)]
        seen = []

        def dispatch(req):
            if isinstance(req, functions.contacts.SearchRequest):
                return Item(users=bots + [bots[0]], chats=[])
            seen.append(req.id.id)
            return Item(full_user=Item(about="", bot_info=None))

        tg.side_effect = dispatch
        for window in range(3):
            await secure.discover("vpn", set(), individual_only=True)
            self.assertEqual(len(seen), 3 * (window + 1))
            self.assertEqual(len(set(seen)), min(7, len(seen)))
            bots.reverse()
        self.assertEqual(len(set(seen[:7])), 7)
        report = tg_metrics.report({})
        self.assertEqual(report["uniqueReviews"], 7)
        self.assertEqual(report["counts"]["candidates"], 21)
        self.assertEqual(report["counts"]["reviewed"], 9)
        self.assertEqual(report["counts"]["deferred"], 12)
        self.assertEqual(report["counts"]["unsupported"], 9)
        tg.send_message.assert_not_awaited()

    def immediate_trial(self):
        tg = self.standard_bot()
        self.profile.about = "VPN · https://example.test/support"
        self.profile.bot_info.commands = [
            Item(command="start", description="Бесплатный тест")
        ]
        self.reply.reply_to_msg_id = None
        self.reply.raw_text = "Бесплатная пробная подписка\nhttps://sub.example.test/sub/uniqueSubscription123"
        nodes = {
            "one": {"proto": "trojan", "host": "edge.invalid", "auth": "first-private"}
        }
        self.feed = self.enterContext(
            patch.object(
                personal.subscription,
                "download",
                AsyncMock(return_value=(nodes, personal.now() + 600, 5000)),
            )
        )
        replies = tg.get_messages.side_effect
        tg.get_messages.side_effect = lambda *a, **kw: (
            [self.reply] if kw.get("ids") == [42] else replies(*a, **kw)
        )
        return tg

    async def test_aggregate_start_counts_exclude_status_and_failed_nodes(self):
        from backend import tg_metrics
        self.immediate_trial()
        with patch.dict(tg_metrics.hours, clear=True), patch.object(
            personal, "verify", AsyncMock(return_value=[])
        ):
            await self.call(self.a, "status")
            self.assertEqual(tg_metrics.totals()["start_sent"], 0)
            self.assertEqual((await self.call(self.a)).json()["phase"], "unavailable")
            await self.call(self.a, "status")
            counts = tg_metrics.totals()
            self.assertEqual(counts["start_sent"], 1)
            self.assertEqual(counts["callback_attempt"], 0)
            self.assertEqual(counts["feed_received"], 1)
            self.assertEqual(counts["first_verified"], 0)
            self.assertEqual(counts["no_verified_nodes"], 1)

    async def test_aggregate_start_counts_only_one_save_for_ten_taps(self):
        from backend import tg_metrics
        self.immediate_trial()
        with patch.dict(tg_metrics.hours, clear=True):
            await asyncio.gather(*(self.call(self.a) for _ in range(10)))
            await self.call(self.a, "status")
            counts = tg_metrics.totals()
            self.assertEqual(counts["start_sent"], 1)
            self.assertEqual(counts["feed_received"], 1)
            self.assertEqual(counts["first_verified"], 1)

    async def test_start_reserves_before_send_and_delivers_only_once(self):
        tg = self.immediate_trial()
        key = personal.PREFIX + personal.digest(self.a)

        async def start(target, text, **kw):
            self.assertEqual(text, "/start")
            self.assertTrue(await self.db.exists("radar:v6:claimed:7521"))
            self.assertTrue(await self.db.exists("radar:personal:tg-inbox:7521"))
            self.assertEqual(
                json.loads(secure.box().decrypt(await self.db.get(key)))["provider"],
                "tg_7521",
            )
            return Item(id=41)

        tg.send_message.side_effect = start
        await asyncio.gather(*(self.call(self.a) for _ in range(10)))
        out = (await self.call(self.a, "status")).json()
        self.assertEqual(out["phase"], "active")
        self.assertEqual(out["remaining"], 5000)
        self.assertEqual(out["servers"][0]["node"]["auth"], "first-private")
        self.assertFalse(bot_partner.providers())
        self.assertNotIn("uniqueSubscription123", str(out))
        self.assertNotIn(b"uniqueSubscription123", await self.db.get(key))
        self.assertNotIn("first-private", (await self.client.get("/v1/servers")).text)
        await self.db.delete(personal.PREFIX + "tg-send", "radar:personal:tg-search")
        self.assertEqual((await self.call(self.b)).json()["servers"], [])
        with patch.object(personal, "now", return_value=personal.now() + 90):
            self.assertEqual(
                (await self.call(self.a, "status")).json()["phase"], "active"
            )
        tg.send_message.assert_awaited_once()
        self.assertEqual(self.feed.await_count, 2)

    async def test_read_only_discovery_does_not_open_or_list_a_start_candidate(self):
        tg = self.immediate_trial()
        menus = []
        await secure.discover("VPN", set(), individual_only=True, menus=menus)
        self.assertEqual(len(menus), 1)
        self.assertFalse(bot_partner.providers())
        self.assertFalse(await self.db.exists("radar:v6:claimed:7521"))
        await self.call(self.a, "status")
        await self.call(self.a, confirm=False)
        tg.send_message.assert_not_awaited()

    async def test_unknown_start_outcome_stops_and_recovers_late_receipt(self):
        tg = self.immediate_trial()
        other = Item(id=3333, username="SecondVpnBot", bot=True)
        tg.side_effect = lambda req: (
            Item(chats=[], users=[self.target, other])
            if isinstance(req, functions.contacts.SearchRequest)
            else Item(full_user=self.profile)
        )
        tg.get_entity.side_effect = lambda name: (
            self.target if name.lower() == "@examplevpnbot" else other
        )
        original = tg.get_messages.side_effect
        tg.get_messages.side_effect = lambda *a, **kw: []
        self.assertEqual((await self.call(self.a)).json()["phase"], "unavailable")
        self.assertFalse(await self.db.exists("radar:v6:claimed:3333"))
        tg.get_messages.side_effect = original
        with patch.object(personal, "now", return_value=personal.now() + 90):
            await self.db.delete(personal.PREFIX + "tg-send")
            self.assertEqual(
                (await self.call(self.a, "status")).json()["phase"], "active"
            )
        tg.send_message.assert_awaited_once()

    async def test_later_messages_do_not_substitute_or_hide_the_receipt(self):
        tg = self.immediate_trial()
        self.assertEqual((await self.call(self.a)).json()["phase"], "active")

        def messages(target, **kw):
            return [self.reply] if kw.get("ids") == [42] else [self.reply, Item(id=43)]

        tg.get_messages.side_effect = messages
        await self.db.delete(personal.PREFIX + "tg-send")
        with patch.object(personal, "now", return_value=personal.now() + 90):
            self.assertEqual(
                (await self.call(self.a, "status")).json()["phase"], "active"
            )
        self.reply.raw_text = (
            "Free trial https://sub.example.test/sub/anotherReceipt000"
        )
        await self.db.delete(personal.PREFIX + "tg-send")
        with patch.object(personal, "now", return_value=personal.now() + 180):
            self.assertEqual(
                (await self.call(self.a, "status")).json()["phase"], "unavailable"
            )
            # Another tap during the cooldown must not resurrect the old link.
            for action in ("status", "claim"):
                self.assertEqual(
                    (await self.call(self.a, action)).json(),
                    {"phase": "unavailable", "servers": []},
                )
        tg.send_message.assert_awaited_once()
        self.assertEqual(self.feed.await_count, 2)

    async def test_unsupported_menu_does_not_lock_the_installation(self):
        tg = self.immediate_trial()
        self.reply.raw_text = "VPN"
        btn = Item(
            text="Помощь",
            click=AsyncMock(),
            button=bot_partner.types.KeyboardInlineButton(
                text="Помощь",
                type=bot_partner.types.InlineButtonTypeCallback(data=b"help"),
            ),
        )
        self.reply.buttons = [[btn]]
        self.assertEqual((await self.call(self.a)).json()["phase"], "unavailable")
        self.assertFalse(
            await self.db.exists(personal.PREFIX + personal.digest(self.a))
        )
        self.assertTrue(await self.db.exists("radar:v6:claimed:7521"))
        self.assertEqual((await self.call(self.a, "status")).json()["phase"], "none")
        tg.send_message.assert_awaited_once()
        btn.click.assert_not_awaited()
        self.feed.assert_not_awaited()

    async def test_start_rejects_wrong_peer_and_ambiguous_links(self):
        tg = self.immediate_trial()
        url = self.reply.raw_text
        for changes in [
            dict(sender_id=999),
            dict(fwd_from=True),
            dict(reply_to_msg_id=49),
            dict(raw_text=url + "\n" + url),
            dict(raw_text="Только для личного пользования " + url),
            dict(raw_text=url + "?buy=1"),
            dict(noforwards=True),
            dict(edit_date=123),
        ]:
            with patch.multiple(self.reply, create=True, **changes), self.assertRaises(
                ValueError
            ):
                await bot_partner.single_delivery(
                    tg,
                    self.target,
                    {"single": "start"},
                    {"sent_id": 41},
                    False,
                    AsyncMock(),
                    lambda: True,
                )
        self.feed.assert_not_awaited()

    async def test_mixed_menu_click_not_replayed_after_lost_callback(self):
        tg = self.immediate_trial()

        def button(text, data):
            return Item(
                text=text,
                click=AsyncMock(),
                button=bot_partner.types.KeyboardInlineButton(
                    text=text,
                    type=bot_partner.types.InlineButtonTypeCallback(data=data),
                ),
            )

        free = button("🎁 Получить пробный период на 3 дня бесплатно", b"free_trial")
        paid = button("Купить подписку", b"pay")
        menu = Item(
            id=42,
            sender_id=7521,
            out=False,
            reply_to_msg_id=None,
            edit_date=None,
            fwd_from=None,
            via_bot_id=None,
            media=None,
            raw_text="VPN",
            buttons=[[paid], [free]],
        )
        self.reply.id = 43

        def messages(target, **kw):
            if kw.get("min_id") == 41:
                return [menu]
            return [self.reply] if kw.get("min_id") == 42 else []

        tg.get_messages.side_effect = messages
        free.click.side_effect = TimeoutError()
        self.assertEqual((await self.call(self.a)).json()["phase"], "unavailable")
        await self.db.delete(personal.PREFIX + "tg-send")
        with patch.object(personal, "now", return_value=personal.now() + 90):
            self.assertEqual(
                (await self.call(self.a, "status")).json()["phase"], "active"
            )
        tg.send_message.assert_awaited_once()
        free.click.assert_awaited_once()
        paid.click.assert_not_awaited()

    async def test_paid_menu_then_one_free_callback(self):
        tg = self.standard_bot()
        self.profile.about = "VPN"
        self.profile.bot_info.commands = []
        paid = Item(username="OtherVpnBot", id=1234, bot=True)
        tg.get_entity.side_effect = lambda name: (
            paid if name.lower() == "@othervpnbot" else self.target
        )

        def button():
            return Item(
                text="Попробовать бесплатно",
                click=AsyncMock(),
                button=bot_partner.types.KeyboardInlineButton(
                    text="Попробовать бесплатно",
                    type=bot_partner.types.InlineButtonTypeCallback(data=b"trial"),
                ),
            )

        good, bad = button(), button()

        def message(uid, text, btn):
            return Item(
                id=42,
                sender_id=uid,
                out=False,
                reply_to_msg_id=None,
                edit_date=None,
                fwd_from=None,
                via_bot_id=None,
                media=None,
                raw_text=text,
                buttons=[[btn]],
            )

        offer = message(7521, "VPN", good)
        price = message(1234, "VPN 100 ₽", bad)
        self.reply.id = 43
        self.reply.reply_to_msg_id = 42
        tg.side_effect = lambda req: (
            Item(chats=[], users=[paid, self.target])
            if isinstance(req, functions.contacts.SearchRequest)
            else Item(full_user=self.profile)
        )

        def messages(target, **kw):
            if kw.get("min_id") == 41:
                return [price if target.id == paid.id else offer]
            return [self.reply] if kw.get("min_id") == 42 else []

        tg.get_messages.side_effect = messages
        result = (await self.call(self.a)).json()
        self.assertEqual(result["phase"], "active")
        self.assertEqual(
            [x.args[1] for x in tg.send_message.await_args_list], ["/start", "/start"]
        )
        await self.call(self.a)
        good.click.assert_awaited_once()
        bad.click.assert_not_awaited()
        self.assertIsNone(bot_partner.free_button(price, 1234, 41))
        offer.raw_text = "VPN free trial. Personal use only"
        self.assertIsNone(bot_partner.free_button(offer, 7521, 41))

    async def test_agreement_pinned_to_id_no_magic_phrase(self):
        tg = self.standard_bot()
        self.profile.about = "VPN"
        with patch.dict(os.environ, RADAR_TRIAL_BOT_IDS="*,75210"):
            self.assertIsNone(bot_partner.descriptor(self.target, self.profile))
        with patch.dict(os.environ, RADAR_TRIAL_BOT_IDS="1234, 7521"):
            for text in (
                "Оплата 300 ₽",
                "только для личного пользования",
                "No automation",
            ):
                self.assertFalse(bot_partner.agreed(7521, text))
            self.assertEqual((await self.call(self.a)).json()["phase"], "active")
            tg.send_message.assert_awaited_once()

    async def test_owner_two_explicit_slots_are_private_and_idempotent(self):
        from backend import owner_trial as ot

        tg = self.telegram()
        self.enterContext(
            patch.dict(
                os.environ,
                RADAR_OWNER_WINDOW=personal.digest(self.a)
                + ":"
                + str(personal.now() + 700),
            )
        )
        self.enterContext(patch.object(ot, "DELAYS", (0, 0, 0)))
        self.enterContext(patch.object(personal, "WAIT", {"claim": 4, "status": 4}))
        tg.get_entity.side_effect = lambda name: Item(
            id=12 + ot.BOTS.index(name[1:]), bot=True, username=name[1:]
        )
        btn = Item(
            text="🎁 3 дня бесплатно",
            click=AsyncMock(),
            button=bot_partner.types.KeyboardInlineButton(
                text="🎁 3 дня бесплатно",
                type=bot_partner.types.InlineButtonTypeCallback(data=b"get_trial"),
            ),
        )

        def messages(target, **kw):
            if "min_id" not in kw:
                return []
            menu = target.id == 12 and not btn.click.await_count
            return [
                Item(
                    id=42,
                    sender_id=target.id,
                    out=False,
                    media=None,
                    fwd_from=None,
                    via_bot_id=None,
                    raw_text=(
                        "VPN"
                        if menu
                        else "Подписка https://sub.example.test/sub/TestSubscription"
                        + str(target.id)
                    ),
                    buttons=[[btn]] if menu else [],
                )
            ]

        tg.get_messages.side_effect = messages

        async def download(url, private, **kwargs):
            self.assertTrue(private)
            return (
                {"x": {"proto": "trojan", "host": "edge.invalid", "auth": url[-2:]}},
                personal.now() + 600,
                4100,
            )

        self.enterContext(
            patch.object(ot.subscription, "download", side_effect=download)
        )

        async def second(key):
            return await self.client.post(
                "/v2/access",
                headers={"Authorization": "Bearer " + key},
                json=dict(action="claim", slot=2, confirm=True),
            )

        self.assertEqual((await second(self.b)).status_code, 403)
        self.assertEqual((await self.call(self.a, "status")).json()["phase"], "none")
        tg.send_message.assert_not_awaited()
        await asyncio.gather(*(self.call(self.a) for _ in range(10)))
        first = (await self.call(self.a, "status")).json()
        self.assertEqual(first["phase"], "active")
        tg.send_message.assert_awaited_once()
        btn.click.assert_awaited_once()
        await self.db.delete(personal.PREFIX + "tg-send")
        other = (await second(self.a)).json()
        self.assertEqual(other["phase"], "active")
        self.assertNotEqual(first["servers"], other["servers"])
        self.assertEqual((await self.call(self.a)).json(), first)
        self.assertEqual(tg.send_message.await_count, 2)
        self.assertEqual((await self.call(self.b, "status")).json()["servers"], [])
        self.assertNotIn(
            b"TestSubscription",
            await self.db.get(personal.PREFIX + personal.digest(self.a) + ":owner:1"),
        )
        self.assertNotIn(
            "TestSubscription", (await self.client.get("/v1/servers")).text
        )

    async def test_owner_rejects_payment_web_and_unknown_buttons(self):
        from backend import owner_trial as ot

        for title, kind, body in [
            (
                "Купить",
                bot_partner.types.InlineButtonTypeCallback(data=b"trial"),
                "VPN",
            ),
            (
                "3 дня бесплатно",
                bot_partner.types.InlineButtonTypeCallback(data=b"pay_now"),
                "VPN",
            ),
            (
                "3 дня бесплатно",
                bot_partner.types.InlineButtonTypeUrl(url="https://test.invalid"),
                "VPN",
            ),
            (
                "Пробный период",
                bot_partner.types.InlineButtonTypeCallback(data=b"trial"),
                "Сначала подтвердите",
            ),
        ]:
            msg = Item(
                raw_text=body, buttons=[[Item(text=title, button=Item(type=kind))]]
            )
            self.assertFalse(ot.choices([msg]))
        for link in [
            "http://127.0.0.1/sub/secretkeysecretkey",
            "https://t.me/somepublicchannel",
            "https://pay.example/test/confirmcredential",
        ]:
            self.assertIsNone(ot.feed([Item(raw_text=link, buttons=[])]))

    async def test_owner_status_cannot_click_or_download_on_condition(self):
        from backend import owner_trial as ot

        tg = self.telegram()
        self.enterContext(patch.object(ot, "DELAYS", (0,)))
        self.reply = Item(
            id=42,
            sender_id=self.target.id,
            out=False,
            media=None,
            fwd_from=None,
            via_bot_id=None,
            buttons=[],
        )
        tg.get_messages.side_effect = None
        tg.get_messages.return_value = [self.reply]
        for code, message in (
            ("captcha", "Я не робот"),
            ("terms", "Примите условия"),
            ("channel", "Подпишись"),
            ("confirm", "Подтвердите"),
            ("payment", "Купите"),
        ):
            self.assertEqual(ot.condition(message), code)
            self.reply.raw_text = (
                message + " https://sub.example.test/sub/ThisMustNeverBeDownloaded"
            )
            save = AsyncMock()
            await ot.delivery(tg, self.target, {"sent_id": 41}, save, lambda: False)
            save.assert_not_awaited()
        tg.send_message.assert_not_awaited()

    async def test_owner_requires_explicit_resume_and_linked_broadcast(self):
        from backend import owner_trial as ot

        types = ot.types
        target = Item(username="VPNPR0_bot")
        tg = AsyncMock()
        tg.get_entity.return_value = types.Channel(
            id=42,
            title="VPN PRO",
            date=None,
            photo=types.ChatPhotoEmpty(),
            username="examplechannel",
            left=True,
            broadcast=True,
        )
        tg.return_value = Item(full_chat=Item(about="Unrelated"))
        save = AsyncMock()
        link = Item(
            text="Канал",
            button=Item(
                type=types.InlineButtonTypeUrl(url="https://t.me/examplechannel")
            ),
        )
        check = Item(
            text="Проверить подписку",
            button=Item(type=types.InlineButtonTypeCallback(data=b"check")),
            click=AsyncMock(),
        )
        msgs = [Item(id=55, buttons=[[link], [check]], raw_text="Подпишись на канал")]
        state = {}
        self.assertFalse(
            await ot.membership(tg, target, msgs, state, save, lambda: False)
        )
        tg.get_entity.assert_not_awaited()
        self.assertFalse(
            await ot.membership(tg, target, msgs, state, save, lambda: True)
        )
        check.click.assert_not_awaited()
        tg.return_value.full_chat.about = "https://t.me/VPNPR0_bot"
        self.assertTrue(
            await ot.membership(tg, target, msgs, state, save, lambda: True)
        )
        self.assertFalse(
            await ot.membership(tg, target, msgs, state, save, lambda: True)
        )
        check.click.assert_awaited_once()
        self.assertEqual(state["gate_end"], 55)

    def test_owner_channel_uses_explicit_action_not_sibling_vpn_link(self):
        from backend import owner_trial as ot

        def url(name):
            return Item(
                text="Подписаться на канал",
                button=Item(
                    type=ot.types.InlineButtonTypeUrl(url="https://t.me/" + name)
                ),
            )

        test = Item(
            text="Проверить подписку",
            button=Item(type=ot.types.InlineButtonTypeCallback(data=b"check")),
        )
        buttons = [url("trialnews"), test]
        msg = Item(
            raw_text="Подпишись на канал. VPN https://t.me/sibling", buttons=[buttons]
        )
        self.assertEqual(ot.gate_info([msg]), ("trialnews", test))
        buttons.append(url("another"))
        self.assertIsNone(ot.gate_info([msg]))
        buttons[2] = url("+private")
        self.assertIsNone(ot.gate_info([msg]))

    def test_three_day_menu_explicit_callback_only(self):
        from backend import owner_trial as ot

        btn = Item(
            text="", button=Item(type=ot.types.InlineButtonTypeCallback(data=b"trial"))
        )
        msg = Item(raw_text="Бесплатно", buttons=[[btn]])
        for name in [
            "🎁 Пробная подписка (3 дня)",
            "Пробная подписка — 3 дня",
            "3 дня пробной подписки",
            "Взять пробную подписку на 3 дня",
        ]:
            btn.text = name
            self.assertEqual(ot.choices([msg]), [btn])
        for name in [
            "Пробная подписка — 3 дня за 1 рубль",
            "Продлить подписку",
            "Пробная подписка 3 дня ₽",
            "3 дня",
            "Тариф на 3 дня",
        ]:
            btn.text = name
            self.assertEqual(ot.choices([msg]), [])

    async def test_registered_bot_bound_https_feed(self):
        tg = self.standard_bot()
        url = "https://sub.example.test/sub/secretSubscriptionLink"
        self.reply.raw_text = "Free trial\n" + url
        nodes = {
            "edge": {"proto": "trojan", "host": "edge.invalid", "auth": "private-auth"}
        }
        with patch.object(
            personal.subscription, "download", new_callable=AsyncMock
        ) as get:
            get.return_value = (nodes, personal.now() + 120, 5000)
            data = (await self.call(self.a)).json()
            self.assertEqual(data["phase"], "active")
            self.assertEqual(data["remaining"], 5000)
            self.assertNotIn(url, str(data))
            get.assert_awaited_once_with(url, private=True)
        tg.send_message.assert_awaited_once()
        for unsafe in [
            url + "?pay=1",
            url.replace("/sub/", "/checkout/"),
            url + " " + url,
            "Оплатите " + url,
            url.replace("https://", "http://"),
        ]:
            self.reply.raw_text = unsafe
            self.assertIsNone(
                bot_partner.subscription_link(self.reply, {"single": "/trial"}, {})
            )

    def test_encoded_feed_diagnostic_has_no_credentials(self):
        import base64

        clear = "vless://private-secret@hidden.invalid:443?security=reality&type=xhttp#label"
        encoded = base64.b64encode(clear.encode()).decode()
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(personal.subscription.private_format(encoded), clear)
        self.assertIn("type_xhttp", str(logs.output))
        for private in (encoded, "private-secret", "hidden.invalid", "label"):
            self.assertNotIn(private, str(logs.output))

    async def test_owner_device_only_on_explicit_hwid_challenge_and_never_rotated(self):
        from backend import owner_trial as ot

        self.telegram()
        self.enterContext(
            patch.dict(
                os.environ,
                RENDER_SERVICE_ID="test-deployment",
                RADAR_OWNER_WINDOW=personal.digest(self.a)
                + ":"
                + str(personal.now() + 700),
            )
        )
        saved = AsyncMock()
        owner = personal.digest(self.a)
        row = {"url": "https://sub.example.test/sub/testSubscriptionValue"}
        answer = ({"test": {}}, personal.now() + 60, 100)
        download = AsyncMock(
            side_effect=[ot.subscription.DeviceRequired(), answer, answer]
        )
        with patch.object(ot.subscription, "download", download):
            for _ in range(2):
                await ot.fetch(ot.BOTS[0], owner, row, False, saved)
            with patch.dict(os.environ, RENDER_SERVICE_ID="changed"):
                with self.assertRaises(ValueError):
                    await ot.fetch(ot.BOTS[0], owner, row, False, saved)
        calls = [c.kwargs["owner_device"] for c in download.await_args_list]
        self.assertEqual(calls, [None, row["server_device"], row["server_device"]])
        self.assertNotEqual(row["server_device"], ot.server_device(ot.BOTS[1]))
        with self.assertRaises(ot.subscription.DeviceRequired):
            ot.subscription.device_check({"x-hwid-not-supported": "true"}, False)
        for code in ("x-hwid-limit", "x-hwid-max-devices-reached"):
            with self.assertRaisesRegex(ValueError, "device_limit"):
                ot.subscription.device_check(
                    {code: "true", "x-hwid-not-supported": "true"}, False
                )

    def test_remnawave_legacy_flag_with_explicit_missing_id(self):
        check = personal.subscription.device_check
        headers = {
            "x-hwid-active": "true",
            "x-hwid-limit": "true",
            "x-hwid-not-supported": "true",
        }
        with self.assertRaises(personal.subscription.DeviceRequired):
            check(headers, False)
        with self.assertRaisesRegex(ValueError, "device_not_accepted"):
            check(headers, True)
        headers["x-hwid-max-devices-reached"] = "true"
        for sent in (False, True):
            with self.assertRaisesRegex(ValueError, "device_limit"):
                check(headers, sent)
