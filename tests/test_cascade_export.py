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

    async def test_public_country_exact_or_no_profile(self):
        with patch.object(app, "exporter", self.service):
            response = await app.public_iphone("RU")
            self.assertEqual(response.headers["X-Radar-Country"], "RU")
            self.assertEqual(json.loads(response.body)["outbounds"], [cascade.leg(self.ru, "exit")])
            self.ru["country"] = "NL"
            with self.assertRaises(app.HTTPException) as error:
                await app.public_iphone("RU")
            self.assertEqual(error.exception.status_code, 503)

    async def test_single_public_profile_excludes_private_and_old_nodes(self):
        with patch.object(app, "exporter", self.service):
            self.ru["individual"] = True
            self.fi["checked"] -= 360
            response = await app.public_iphone()
            config = json.loads(response.body)
            self.assertEqual(config["outbounds"], [cascade.leg(self.de, "exit")])
            self.assertEqual(response.headers["X-Radar-Country"], "DE")
            self.de["private"] = True
            with self.assertRaises(app.HTTPException) as error:
                await app.public_iphone()
            self.assertEqual(error.exception.status_code, 503)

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

    async def test_auto_available_without_ru_never_overrides_explicit_ru(self):
        self.feed.remove(self.ru)
        self.assertEqual((await self.service.issue(self.auto))[0], 503)
        filters = cascade.selection({"direction": "auto"})
        status, ready = await self.service.issue(filters)
        self.assertEqual(status, 200)
        self.assertEqual({ready["entry"], ready["exit"]}, {"DE", "FI"})
        self.assertEqual((await self.service.issue(self.auto))[0], 503)
        with self.assertRaises(ValueError):
            cascade.selection({"direction": "auto", "entry": "DE"})
        self.fi["country"] = "DE"
        self.assertEqual((await self.service.issue(filters))[0], 503)

    async def test_auto_keeps_rare_country_even_with_48_faster_nodes(self):
        self.feed = [sample("DE", f"8.8.4.{k}", self.now, 60) for k in range(1, 51)] + [
            self.fi
        ]
        status, ready = await self.service.issue(
            cascade.selection({"direction": "auto"})
        )
        self.assertEqual(status, 200)
        self.assertEqual({ready["entry"], ready["exit"]}, {"DE", "FI"})

    async def test_spare_arriving_during_probe_keeps_selected_direction(self):
        self.feed = [self.fi, self.ru]
        spare = sample("RU", "4.2.2.2", self.now, 12)

        def rotate(first, last):
            if last is self.ru:
                self.feed.extend([spare, sample("DE", "9.9.9.9", self.now, 50)])
                raise cascade.CheckFailure("exit_route")
            return self.measured

        self.verify.side_effect = rotate
        code, doc = await self.service.issue(
            cascade.selection({"direction": "to_ru", "entry": "FI"})
        )
        self.assertEqual((code, doc["entry"], doc["exit"]), (200, "FI", "RU"))
        self.assertEqual(self.verify.await_count, 2)
        self.verify.assert_awaited_with(self.fi, spare)

    async def test_standby_does_not_retry_same_route_after_timestamp_change(self):
        self.feed = [self.ru, self.fi]

        def renewed(*args):
            self.now += 1
            self.feed = [dict(row, checked=self.now) for row in self.feed]
            raise cascade.CheckFailure("dns")

        self.verify.side_effect = renewed
        code, doc = await self.service.issue(self.auto)
        self.assertEqual((code, doc["status"]), (503, "verification_failed"))
        self.verify.assert_awaited_once()
        self.assertFalse(self.service.cache)

    async def test_aliases_cannot_exclude_independent_standby(self):
        self.feed = [
            sample(country, address, self.now, 50)
            for country, address in [("RU", "8.8.8.8"), ("FI", "1.1.1.1")]
            for _ in range(50)
        ]
        spare = sample("RU", "8.8.4.4", self.now, 9)
        self.feed.extend([spare, self.de])
        self.verify.side_effect = [cascade.CheckFailure("dns"), self.measured]
        code, _ = await self.service.issue(self.auto)
        self.assertEqual(code, 200)
        self.verify.assert_awaited_with(spare, self.de)

    async def test_renewed_broken_entry_does_not_gain_a_second_attempt(self):
        def failed(*args):
            self.now += 1
            self.feed = [dict(row, checked=self.now) for row in self.feed]
            raise cascade.EntryFailure()

        self.verify.side_effect = failed
        self.assertEqual((await self.service.issue(self.auto))[0], 503)
        self.verify.assert_awaited_once()

    async def test_standby_skips_previously_rejected_pair(self):
        self.service.reject(tuple(map(cascade.stamp, (self.ru, self.de))), False)
        self.verify.side_effect = cascade.CheckFailure("download")
        self.assertEqual((await self.service.issue(self.auto))[0], 503)
        self.verify.assert_awaited_once_with(self.ru, self.fi)

    async def test_failed_recheck_revokes_old_link_before_ttl(self):
        slug, ready = await self.issue()
        self.now += ready["ttl"] - 12
        self.verify.side_effect = TimeoutError()
        result = await self.service.issue(cascade.selection({"exit": "FI"}))
        self.assertEqual(result[0], 503)
        self.assertIsNone(self.service.resolve(slug))

    async def test_entry_failure_blocks_reuse_across_routes(self):
        slug, _ = await self.issue()
        other = sample("RU", "1.0.0.1", self.now, 15)
        self.feed.append(other)
        self.now += 6
        self.verify.side_effect = [cascade.EntryFailure(), self.measured]
        status, _ = await self.service.issue(cascade.selection({"exit": "DE"}))
        self.assertEqual(status, 200)
        self.assertIs(self.verify.await_args.args[0], other)
        self.assertIsNone(self.service.resolve(slug))
        self.assertEqual(self.service.countries()["RU"], 1)
        self.now += 46
        self.assertEqual(self.service.countries()["RU"], 2)

    async def test_skip_withdrawn_candidate_before_retry(self):
        def withdrawn(*_):
            self.feed.remove(self.de)
            raise TimeoutError()

        self.verify.side_effect = withdrawn
        status, _ = await self.service.issue(self.auto)
        self.assertEqual(status, 409)
        self.verify.assert_awaited_once()

    async def test_reissue_after_revocation_does_not_restore_old_link(self):
        slug, _ = await self.issue()
        self.feed.remove(self.ru)
        self.assertIsNone(self.service.resolve(slug))
        self.feed.append(self.ru)
        self.service.next_probe = 0
        fresh, _ = await self.issue()
        self.assertNotEqual(fresh, slug)
        self.assertIsNone(self.service.resolve(slug))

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
            head = await c.head(ready["url"])
            self.assertEqual(head.status_code, 200)
            self.assertFalse(head.content)
            self.assertEqual(int(head.headers["x-radar-ttl"]), ready["ttl"])
            self.assertEqual(head.headers["cache-control"], "no-store")
            r = await c.get(ready["url"])
            self.assertEqual(r.json(), cascade.profile(self.ru, self.fi))
            for res in (r, qr):
                self.assertEqual(res.headers["cache-control"], "no-store")
                self.assertEqual(res.headers["referrer-policy"], "no-referrer")
            app.retry_after[self.fi["id"]] = self.now + 600
            self.assertEqual((await c.head(ready["url"])).status_code, 410)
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


class StageTests(unittest.IsolatedAsyncioTestCase):
    """Fixed-stage failures with no public traffic, endpoints or real credentials."""

    def setUp(self):
        self.now = 1890000000
        self.feed = [sample("RU", "8.8.8.8", self.now), sample("FI", "1.1.1.1", self.now)]
        self.service = cascade.Exporter(
            lambda: self.feed, lambda: self.now, lambda: 360, "https://example.invalid"
        )
        self.filters = cascade.selection({})
        self.direct = ip_address("9.9.9.9"), "US"
        self.entry = ip_address("8.8.4.4"), "RU"
        self.exit = ip_address("1.0.0.1"), "FI"
        self.trace = self.enterContext(patch.object(probe, "trace", new_callable=AsyncMock))
        self.client = AsyncMock()
        self.closed = []

        @asynccontextmanager
        async def via(route):
            try:
                yield self.client, 0
            finally:
                self.closed.append(len(route))

        self.enterContext(patch.object(probe, "via", via))
        self.loss = self.enterContext(patch.object(probe, "dns_loss", return_value=0))
        self.enterContext(patch.object(probe.asyncio, "sleep", new_callable=AsyncMock))
        self.trace.side_effect = [self.direct, self.entry, self.exit]

    async def test_baseline_error_does_not_reject_either_pair(self):
        self.feed.append(sample("DE", "4.2.2.2", self.now, 20))
        self.trace.side_effect = httpx.ReadTimeout("private-marker")
        with patch.object(app, "exporter", self.service):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                         base_url="https://example.invalid") as c:
                reply = await c.post("/v1/cascade", json={"direction": "from_ru"})
        self.assertEqual(reply.status_code, 503)
        self.assertEqual(reply.json(), {
            "status": "verification_failed", "checks": [{"stage": "baseline", "timeout": True, "reason": "operation_timeout"}]
        })
        self.assertFalse(self.service.rejected)
        self.assertFalse(self.service.cache)
        self.assertEqual(self.trace.await_count, 1)
        self.assertFalse(self.closed)
        self.assertFalse(self.service.busy)

    async def test_entry_failure_keeps_other_entry_eligible(self):
        self.feed.append(sample("RU", "4.2.2.2", self.now, 20))
        self.trace.side_effect = [self.direct, (self.entry[0], "DE"), self.direct,
                                  self.entry, (self.exit[0], "US")]
        code, reply = await self.service.issue(self.filters)
        self.assertEqual(code, 503)
        self.assertEqual(reply["checks"], [
            {"stage": "entry_country", "timeout": False},
            {"stage": "exit_country", "timeout": False}
        ])
        self.assertEqual(self.service.countries(), {"RU": 1, "FI": 1})
        self.assertNotIn("url", reply)
        self.assertEqual(self.closed, [1, 1, 2])

    async def test_distinguish_same_address_from_exit_timeout(self):
        self.feed.append(sample("DE", "4.2.2.2", self.now, 20))
        self.trace.side_effect = [self.direct, self.entry, (self.entry[0], "FI"),
                                  self.direct, self.entry, httpx.ConnectTimeout("private-marker")]
        code, reply = await self.service.issue(self.filters)
        self.assertEqual(code, 503)
        self.assertEqual(reply["checks"], [
            {"stage": "exit_ip", "timeout": False, "reason": "same_as_entry"},
            {"stage": "exit_route", "timeout": True, "reason": "operation_timeout"},
        ])
        self.assertEqual(len(self.service.fresh()), 3)
        self.assertFalse(self.service.cache)

    async def test_transfer_stages_and_deadline_cleanup(self):
        dns = httpx.Response(200, json={"Status": 0, "Answer": [{"type": 1}]})
        yt = httpx.Response(204)
        speed = httpx.Response(200, content=b"a" * 524288, request=httpx.Request("GET", probe.SPEED))
        for stage, replies in [
            ("dns", [httpx.ReadError("private-marker")]),
            ("youtube", [dns, httpx.Response(403)]),
            ("download", [dns, yt, yt, yt, httpx.ReadTimeout("private-marker")]),
            ("udp_dns", [dns, yt, yt, yt, speed]),
        ]:
            with self.subTest(stage=stage):
                self.now += 50
                self.trace.side_effect = [self.direct, self.entry, self.exit]
                self.client.get.side_effect = replies
                self.loss.return_value = 1
                code, reply = await self.service.issue(self.filters)
                self.assertEqual(code, 503)
                expected = {"stage": stage, "timeout": stage == "download"}
                if stage == "download":
                    expected["reason"] = "operation_timeout"
                self.assertEqual(reply["checks"], [expected])
                self.assertNotIn("private-marker", json.dumps(reply))
                self.assertFalse(self.service.busy)
        self.assertEqual(self.closed, [1, 2] * 4)
        self.now += 50
        self.trace.side_effect = [self.direct, self.entry, self.exit]
        self.client.get.side_effect = [dns, yt, yt, yt, speed]
        self.loss.side_effect = TimeoutError("private-marker")
        code, reply = await self.service.issue(self.filters)
        self.assertEqual(code, 503)
        self.assertEqual(reply["checks"], [{"stage": "udp_dns", "timeout": True, "reason": "operation_timeout"}])

    async def test_deadline_retains_stage_and_releases_proxy(self):
        async def hold(_):
            await asyncio.Event().wait()
        self.client.get.side_effect = hold
        with patch.object(cascade, "PAIR_TIMEOUT", 0.5):
            code, reply = await asyncio.wait_for(self.service.issue(self.filters), 2)
        self.assertEqual(code, 503)
        self.assertEqual(reply["checks"], [{"stage": "dns", "timeout": True, "reason": "pair_deadline"}])
        self.assertFalse(self.service.busy)
        self.assertEqual(self.closed, [1, 2])

    async def test_address_reasons_disclose_no_addresses(self):
        for addr, reason in [
            (self.direct[0], "same_as_direct"),
            (self.entry[0], "same_as_entry"),
            (ip_address("2001:4860:4860::8888"), "address_family"),
            (ip_address("192.168.1.2"), "not_public"),
            (ip_address("224.0.0.1"), "not_public"),
        ]:
            self.trace.side_effect = [self.direct, self.entry, (addr, "FI")]
            with self.assertRaises(cascade.CheckFailure) as error:
                await cascade.verify(*self.feed)
            self.assertEqual(error.exception.summary(),
                             dict(stage="exit_ip", reason=reason, timeout=False))
            self.assertTrue(all(isinstance(ms, int) and ms >= 0
                                for ms in error.exception.timings.values()))
        self.assertEqual(cascade.CheckFailure("private", reason="secret").summary(),
                         dict(stage="unknown", timeout=False))
        self.loss.assert_not_awaited()

    async def test_entry_timeout_not_confused_with_pair_deadline(self):
        async def trace(client):
            if client is self.client:
                await asyncio.Event().wait()
            return self.direct

        self.trace.side_effect = trace
        with patch.object(cascade, "ENTRY_TIMEOUT", .03):
            code, result = await asyncio.wait_for(self.service.issue(self.filters), 2)
        self.assertEqual(code, 503)
        self.assertEqual(result["checks"], [
            dict(stage="entry_route", reason="entry_deadline", timeout=True)])
        self.assertEqual(self.closed, [1])

    async def test_udp_in_parallel_but_required_before_success(self):
        udp_started, allow_udp = asyncio.Event(), asyncio.Event()

        async def udp(port):
            udp_started.set()
            await allow_udp.wait()
            return .25

        async def measure(client, direct, observed, **kwargs):
            await udp_started.wait()
            allow_udp.set()
            return {"mbps": 4}

        self.loss.side_effect = udp
        with patch.object(probe, "measure", side_effect=measure):
            result = await asyncio.wait_for(cascade.verify(*self.feed), 2)
        self.assertEqual(result["dnsLoss"], .25)
        self.assertIn("udp_dns", result["timings"])
        self.assertEqual(self.closed, [1, 2])

    async def test_cancel_stops_udp_before_xray_cleanup(self):
        started, joined = asyncio.Event(), asyncio.Event()

        async def udp(port):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.assertEqual(self.closed, [1])
                joined.set()

        async def hold(_):
            await asyncio.Event().wait()

        self.client.get.side_effect = hold
        self.loss.side_effect = udp
        task = asyncio.create_task(self.service.issue(self.filters))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(joined.is_set())
        self.assertFalse(self.service.busy)
        self.assertFalse(self.service.rejected)
        self.assertEqual(self.closed, [1, 2])

    async def test_single_hop_no_udp_before_validated_transfer(self):
        with patch.object(probe, "measure", side_effect=ValueError("ip")):
            with self.assertRaises(ValueError):
                await probe.verified_transfer(self.client, 0, self.direct[0])
        self.loss.assert_not_awaited()

    async def test_total_deadline_does_not_quarantine_entry(self):
        async def trace(client):
            if client is self.client:
                await asyncio.Event().wait()
            return self.direct

        self.trace.side_effect = trace
        with patch.object(cascade, "PAIR_TIMEOUT", 0.5):
            code, result = await asyncio.wait_for(self.service.issue(self.filters), 2)
        self.assertEqual(code, 503)
        self.assertEqual(result["checks"], [
            dict(stage="entry_route", reason="pair_deadline", timeout=True)])
        self.assertEqual(self.service.countries(), {"RU": 1, "FI": 1})
        self.assertEqual(self.closed, [1])
