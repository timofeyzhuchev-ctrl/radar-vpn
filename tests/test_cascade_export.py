"""Generated test credentials and simulated network measurements only."""

import asyncio
import copy
from contextlib import asynccontextmanager
import io
from ipaddress import ip_address
import json
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit
import uuid

import httpx
from PIL import Image
import zxingcpp

from backend import app, cascade, probe
from backend.protocols import identity


def sample(country, address, now, speed=35):
    node = dict(
        proto="vless",
        host=address,
        port=443,
        auth=str(uuid.uuid4()),
        security="tls",
        network="tcp",
        sni="test.invalid",
    )
    return dict(
        node=node,
        id=identity(node),
        checked=now,
        expires=0,
        mbps=speed,
        latency=90,
        stability=0.89,
        dnsLoss=0,
        youtube=True,
        country=country,
    )


class ExportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1890000000
        self.ru = sample("RU", "8.8.8.8", self.now)
        self.fi = sample("FI", "1.1.1.1", self.now)
        self.de = sample("DE", "9.9.9.9", self.now, 22)
        self.feed = [self.de, self.ru, self.fi]
        self.origin = "https://radar-vpn-hub.onrender.com"
        self.service = cascade.Exporter(
            lambda: self.feed, lambda: self.now, lambda: 360, self.origin
        )
        self.auto = cascade.selection({})
        self.measured = {"mbps": 12.4, "latency": 101}
        self.verify = self.enterContext(
            patch.object(cascade, "verify", new=AsyncMock(return_value=self.measured))
        )

    async def issue(self):
        code, doc = await self.service.issue(self.auto)
        self.assertEqual(code, 200)
        slug = doc["url"].split("/")[-1].split(".")[0]
        return slug, doc

    async def test_filter_and_direction(self):
        _, ready = await self.issue()
        self.assertEqual((ready["entry"], ready["exit"]), ("RU", "FI"))
        self.now += 6
        code, back = await self.service.issue(
            cascade.selection({"direction": "to_ru", "entry": "DE"})
        )
        self.assertEqual((code, back["entry"], back["exit"]), (200, "DE", "RU"))
        self.now += 6
        code, manual = await self.service.issue(
            cascade.selection({"direction": "manual", "entry": "FI", "exit": "DE"})
        )
        self.assertEqual((code, manual["entry"], manual["exit"]), (200, "FI", "DE"))
        for bad in (
            {"entry": "FI"},
            {"direction": "to_ru", "entry": "RU"},
            {"exit": "RU"},
            {"direction": "manual"},
            {"url": "https://test.invalid"},
            {"direction": []},
            {"exit": None},
        ):
            with self.assertRaises(ValueError):
                cascade.selection(bad)

    async def test_profile_and_proof_cache(self):
        self.fi["node"].update(
            security="reality", pbk="x" * 43, sid="ab", flow="xtls-rprx-vision"
        )
        slug, ready = await self.issue()
        first, last = self.service.resolve(slug)
        cfg = cascade.profile(first, last)
        exit_node, entry = cfg["outbounds"]
        self.assertEqual(cfg["route"]["final"], "exit")
        self.assertEqual((exit_node["detour"], entry["tag"]), ("entry", "entry"))
        self.assertEqual(exit_node["tls"]["reality"]["short_id"], "ab")
        self.assertEqual(cfg["dns"]["servers"][0]["detour"], "exit")
        self.assertNotIn('"direct"', json.dumps(cfg))
        self.assertNotIn("insecure", json.dumps(cfg))
        self.assertEqual(len(cfg["inbounds"][0]["address"]), 2)
        self.assertEqual(ready["mbps"], self.measured["mbps"])
        for r in self.feed:
            self.assertNotIn(r["node"]["auth"], json.dumps(ready))
        self.now += 15
        s, cached = await self.issue()
        self.assertEqual((s, cached["ttl"]), (slug, 165))
        self.verify.assert_awaited_once()

    async def test_disallow_private_bad_stale_or_identical(self):
        for override in (
            {"checked": self.now - 181},
            {"expires": self.now + 24},
            {"remaining": 0},
            {"trial": False},
            {"lease": "hidden"},
            {"private": True},
            {"individual": True},
            {"youtube": False},
            {"dnsLoss": 1},
            {"latency": -1},
            {"mbps": 0},
            {"id": self.ru["id"]},
            {"node": self.ru["node"]},
            {"node": dict(self.fi["node"], host="127.0.0.1")},
            {"node": dict(self.fi["node"], network="grpc")},
            {"node": dict(self.fi["node"], insecure=True)},
        ):
            self.feed = [self.ru, dict(self.fi, **override)]
            self.assertEqual(
                await self.service.issue(self.auto), (503, {"status": "no_pair"})
            )
        self.verify.assert_not_awaited()

    async def test_failed_pair_stays_out_and_no_direct_fallback(self):
        self.verify.side_effect = [TimeoutError(), self.measured]
        _, ready = await self.issue()
        self.assertEqual(ready["exit"], "DE")
        self.assertEqual(self.verify.await_count, 2)
        self.feed.remove(self.de)
        self.now += 10
        self.assertEqual(
            await self.service.issue(self.auto),
            (503, {"status": "verification_failed"}),
        )
        self.assertEqual(self.verify.await_count, 2)

    async def test_both_legs_bound_and_shorter_expiry_wins(self):
        self.ru["expires"] = self.now + 40
        self.fi["expires"] = self.now + 55
        slug, r = await self.issue()
        self.assertEqual(r["ttl"], 40)
        self.now += 40
        self.assertIsNone(self.service.resolve(slug))
        self.ru["expires"] = self.fi["expires"] = 0
        for row in (self.ru, self.fi):
            slug, _ = await self.issue()
            row["node"]["auth"] = str(uuid.uuid4())
            self.assertIsNone(self.service.resolve(slug))
            self.now += 6
        slug, _ = await self.issue()
        self.fi["checked"] += 1
        self.assertIsNone(self.service.resolve(slug))

    async def test_canceled_request_frees_slot(self):
        event = asyncio.Event()

        async def pending(*args):
            await event.wait()

        self.verify.side_effect = pending
        task = asyncio.create_task(self.service.issue(self.auto))
        await asyncio.sleep(0)
        self.assertEqual((await self.service.issue(self.auto))[0], 429)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.service.busy)
        self.assertFalse(self.service.cache)

    async def test_disappearance_during_measurement(self):
        def change(first, last):
            self.feed.remove(first)
            return self.measured

        self.verify.side_effect = change
        self.assertEqual(
            await self.service.issue(self.auto), (409, {"status": "changed"})
        )
        self.assertFalse(self.service.cache)

    async def test_api_origin_qr_and_gone(self):
        source = "https://test.invalid/feed"
        pool = {r["id"]: (copy.deepcopy(r["node"]), 0) for r in self.feed}
        owners = {k: source for k in pool}
        owners[self.de["id"]] = "bot:test"
        self.service.inventory = app.cascade_inventory
        self.enterContext(
            patch.multiple(
                app,
                clock=lambda: self.now,
                live=lambda: self.feed,
                pool=pool,
                owners=owners,
                sources=[source, "bot:test"],
                retry_after={},
                exporter=self.service,
                limits={},
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app),
            base_url="https://untrusted.invalid",
        ) as c:
            path = "/v1/cascade"
            self.assertEqual(
                (await c.get(path)).json()["countries"], {"RU": 1, "FI": 1}
            )
            self.assertEqual(
                (await c.post(path, json={"host": "bad"})).status_code, 422
            )
            ready = (await c.post(path, json={})).json()
            self.assertEqual("https://" + urlsplit(ready["url"]).netloc, self.origin)
            qr = await c.get(ready["qr"])
            self.assertEqual(
                zxingcpp.read_barcode(Image.open(io.BytesIO(qr.content))).text,
                ready["importUrl"],
            )
            self.assertNotIn("untrusted", ready["importUrl"])
            r = await c.get(ready["url"])
            self.assertEqual(r.json(), cascade.profile(self.ru, self.fi))
            for res in (r, qr):
                self.assertEqual(res.headers["cache-control"], "no-store")
                self.assertEqual(res.headers["referrer-policy"], "no-referrer")
            app.retry_after[self.fi["id"]] = self.now + 600
            for link in (ready["url"], ready["qr"]):
                self.assertEqual((await c.get(link)).status_code, 410)
            self.assertEqual(
                (await c.post(path, json={})).json(), {"status": "no_pair"}
            )
            app.retry_after.clear()
            pool[self.ru["id"]][0]["auth"] = str(uuid.uuid4())
            self.assertEqual((await c.post(path, json={})).status_code, 503)
            for _ in range(3):
                reply = await c.post(path, json={})
            self.assertEqual(reply.status_code, 429)


class VerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_require_real_ip_and_country_changes(self):
        a, b = sample("RU", "8.8.8.8", 90), sample("DE", "1.1.1.1", 90)
        direct, via, last = map(ip_address, ("9.9.9.9", "8.8.4.4", "1.0.0.1"))

        @asynccontextmanager
        async def fake(route):
            if len(route) == 2:
                self.assertEqual(
                    route[0]["streamSettings"]["sockopt"]["dialerProxy"], "entry"
                )
            yield object(), 1

        self.enterContext(patch.object(probe, "via", fake))
        transfer = self.enterContext(
            patch.object(
                probe, "verified_transfer", new=AsyncMock(return_value={"mbps": 4})
            )
        )
        for mid, end in (
            ((via, "RU"), (via, "DE")),
            ((via, "RU"), (direct, "DE")),
            ((direct, "RU"), (last, "DE")),
            ((via, "DE"), (last, "DE")),
            ((via, "RU"), (last, "NL")),
        ):
            with patch.object(probe, "trace", side_effect=[(direct, "US"), mid, end]):
                with self.assertRaises(ValueError):
                    await cascade.verify(a, b)
        transfer.assert_not_awaited()
        with patch.object(
            probe, "trace", side_effect=[(direct, "US"), (via, "RU"), (last, "DE")]
        ):
            await cascade.verify(a, b)
        transfer.assert_awaited_once()
