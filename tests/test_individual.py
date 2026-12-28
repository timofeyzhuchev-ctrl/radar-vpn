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
