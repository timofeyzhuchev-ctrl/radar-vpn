"""Local subscriptions and mock providers only."""
import asyncio
import base64
import json
import os
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import httpx

from backend import adapters, app, daily, secure, subscription, tg_metrics

URI = "trojan://fixture-secret@host.invalid:443?security=tls"
ENTRY = dict(type="trojan", server="host.invalid", server_port=443, password="fixture-secret")


class Compatibility(unittest.IsolatedAsyncioTestCase):
    def test_structured_and_base64_parsed_by_same_importer(self):
        for doc, fmt in (
            (json.dumps({"outbounds": [ENTRY]}), "outbounds"),
            (json.dumps({"proxies": [ENTRY]}), "clash"),
            ("proxies:\n - {type: trojan, server: host.invalid, port: 443, password: fixture-secret}", "clash"),
            (json.dumps([URI]), "uri-array"),
            (URI, "uri"),
        ):
            encoded = base64.urlsafe_b64encode(doc.encode()).decode().rstrip("=")
            for body in (doc, encoded):
                with self.subTest(fmt=fmt, encoded=body == encoded):
                    nodes, summary = adapters.inspect_feed(body)
                    self.assertEqual(summary["status"], "parsed")
                    self.assertEqual(summary["protocols"], {"trojan": 1})
                    self.assertEqual(summary["encoded"], body == encoded)
                    self.assertEqual(summary["format"], fmt)
                    self.assertEqual(nodes, subscription.private_records(body))
                    self.assertNotIn("fixture-secret", str(summary))
                    self.assertNotIn("host.invalid", str(summary))

    def test_mixed_invalid_duplicates_limit(self):
        nodes, r = adapters.inspect_feed("\n".join([URI, URI, "tuic://unknown", "vless://bad"]))
        self.assertEqual((len(nodes), r["duplicates"], r["unsupported"], r["rejected"]), (1,1,1,1))
        self.assertEqual(r["status"], "partial")
        _, r = adapters.inspect_feed(json.dumps([URI, URI+"#again"]), 1)
        self.assertTrue(r["truncated"])
        self.assertEqual(r["status"], "partial")

    def test_no_leaking_custom_scheme_or_transport_in_diagnostics(self):
        _, report = adapters.inspect_feed(
            "[DE] "+URI+"\nmy-secret://hidden\ntuic://fixture\n"+URI+"&type=xhttp"
        )
        self.assertEqual(report["accepted"],1)
        self.assertEqual(report["unsupportedKinds"],["other","transport","tuic"])
        self.assertNotIn("my-secret", str(report))
        self.assertNotIn("hidden", str(report))

    def test_base64_openvpn_stays_private(self):
        text = "client\ndev tun\nremote unit.invalid 1194\nproto udp\nremote-cert-tls server\n"
        for tag in ("ca","cert","key","tls-crypt"):
            text += f"<{tag}>\nTEST\n</{tag}>\n"
        encoded = base64.b64encode(text.encode()).decode()
        self.assertFalse(adapters.records(encoded))
        self.assertEqual(subscription.private_records(encoded), subscription.private_records(text))
        self.assertEqual(adapters.inspect_feed(encoded,personal=True)[1]["protocols"],{"openvpn":1})

    def test_restricted_or_malformed_documents_never_fall_back_to_uri(self):
        for body in (
            json.dumps({"servers": [], "note": URI}),
            json.dumps(dict(free_public=True, redistribution=True,
                            servers=[dict(ENTRY, free=True, private=True)])),
            '{"servers": ["'+URI,
            json.dumps({"proxies":[dict(ENTRY, **{"skip-cert-verify":True})]}),
            "<html>"+URI+"</html>",
            json.dumps({"outbounds":[dict(ENTRY, tls=dict(insecure=True))]}),
            json.dumps({"outbounds":[dict(type="tuic", server="host.invalid")]}),
            json.dumps({"outbounds":[dict(ENTRY, paid=True)]}),
            "[Interface]\nPrivateKey=fixture-secret",
        ):
            for text in (body, base64.b64encode(body.encode()).decode()):
                nodes, diag = adapters.inspect_feed(text)
                self.assertFalse(nodes)
                self.assertEqual(diag["accepted"], 0)
                self.assertNotIn("fixture-secret", str(diag))

    async def test_source_summary_uses_content(self):
        src = "https://example.invalid/public"
        with patch.object(app,"fetch",AsyncMock(return_value=(json.dumps([URI, "tuic://unknown"]),0))), \
             patch.object(app,"info",{}):
            items = await app.source(src)
            self.assertEqual(len(items), 1)
            self.assertEqual(app.source_summary(src, [])["compatibility"]["status"], "partial")

    async def test_check_requires_admin_and_never_imports(self):
        path = "/admin/compatibility"
        token = "t"*32
        with patch.dict(os.environ, ADMIN_TOKEN=token), patch.object(app,"edge",False), \
             patch.object(app,"fetch",AsyncMock()) as fetch, patch.object(app,"persist",AsyncMock()) as save, \
             patch.object(app,"messages",AsyncMock()) as telegram, patch.object(app,"probe",AsyncMock()) as probe:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                         base_url="https://localhost") as c:
                self.assertEqual((await c.post(path,json={"text":URI})).status_code,401)
                c.headers["Authorization"]="Bearer "+token
                response=await c.post(path,json={"text":URI})
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()["accepted"],1)
                self.assertEqual(response.headers["cache-control"],"no-store")
                self.assertNotIn("fixture-secret",response.text)
                self.assertNotIn("host.invalid",response.text)
                self.assertEqual((await c.post(path,json={"text":"a"*98305})).status_code,400)
            for operation in [fetch,save,telegram,probe]:
                operation.assert_not_awaited()


class Daily(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calendar=daily.Calendar()
        self.now=datetime(2026,12,30,20,59,59,tzinfo=timezone.utc).timestamp()
        self.enterContext(patch.object(daily.time,"time",side_effect=lambda:self.now))

    def test_midnight_and_missing_days(self):
        c=self.calendar
        c.probe("dns")
        c.probe(None)
        c.add("source_partial")
        self.now+=1
        c.probe("ReadTimeout")
        rows=c.reports()["rows"]
        self.assertEqual([r["day"] for r in rows],["2026-12-31","2026-12-30"])
        self.assertTrue(rows[1]["closed"])
        self.assertFalse(rows[0]["closed"])
        self.assertEqual(rows[0]["issues"],["probe_timeout"])
        self.assertEqual(rows[1]["issues"],["probe_dns","source_partial"])
        self.now+=6*86400
        self.assertEqual(len(c.reports()["rows"]),3)
        self.now+=86400
        self.assertNotIn("2026-12-30",c.snapshot())

    def test_only_whitelisted_events(self):
        c=self.calendar
        with patch.object(daily,"calendar",c), patch.dict(tg_metrics.hours,clear=True):
            tg_metrics.count("no_response")
            tg_metrics.count("timeout")
        c.add(URI)
        c.probe(URI)
        c.restore({"2026-12-30": {"probe_dns": URI, URI: 2, "probe_ip": -4}})
        self.assertEqual(c.snapshot()["2026-12-30"],dict(tg_no_response=1,tg_timeout=1,probe_other=1))
        self.assertNotIn(URI,str(c.reports()))

    async def test_encrypted_restart_and_idempotent_snapshot(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("create table prefs(k text primary key,v text)")
        with patch.object(secure,"db",db), patch.object(secure,"remote",None), \
             patch.dict(os.environ,DATA_SECRET="fixture"):
            self.calendar.add("source_error")
            save=AsyncMock(wraps=secure.save)
            await self.calendar.flush(save)
            await self.calendar.flush(save)
            save.assert_awaited_once()
            self.assertNotIn("source_error",str(db.execute("select v from prefs").fetchone()))
            self.now+=1
            restored=daily.Calendar()
            restored.restore(await secure.read(daily.KEY))
            self.assertEqual(restored.reports()["rows"][1]["counts"],{"source_error":1})

    async def test_write_retry_does_not_double_count(self):
        self.calendar.add("gemini_error")
        save=AsyncMock(side_effect=[OSError("fixture-secret"),None])
        with self.assertLogs(level="WARNING") as logs:
            await self.calendar.flush(save)
        self.assertTrue(self.calendar.storage_error)
        self.assertNotIn("fixture-secret",str(logs.output))
        await self.calendar.flush(save)
        self.assertFalse(self.calendar.storage_error)
        self.assertEqual(save.await_args.args[1]["2026-12-30"]["gemini_error"],1)

    async def test_failed_read_never_overwrites_saved_history(self):
        store=AsyncMock()
        store.read.side_effect=OSError()
        with patch.object(asyncio,"sleep",side_effect=asyncio.CancelledError()), \
             self.assertLogs(level="WARNING"), self.assertRaises(asyncio.CancelledError):
            await self.calendar.worker(store)
        store.save.assert_not_awaited()


class VisionTransport(unittest.TestCase):
    def test_real_loopback_vision_udp443_client_flow(self):
        # Feed -> actual Xray JSON -> local REALITY session -> test-only HTTP sink.
        # No public hosts, Telegram account, paid API or generated keys in test output.
        import importlib.util
        import shutil
        from pathlib import Path
        from backend import protocols
        spec = importlib.util.spec_from_file_location(
            "radar_loopback", Path(__file__).parent / "multihop" / "loopback.py"
        )
        lab = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lab)
        if not shutil.which(lab.XR):
            self.skipTest("Install the pinned core with backend/install.py")

        def exercise(http, resolver, cover):
            meta, server = lab.server(cover, False, True)
            target = server["outbounds"][0]
            target["sendThrough"] = "127.0.0.3"
            target["settings"] = dict(firewall=[
                dict(action="allow", network="tcp", ip=["127.0.0.1/32"], port=str(http.server_port)),
                dict(action="block", network="tcp,udp"),
            ])
            flow = "xtls-rprx-vision-udp443"
            uri = (f"vless://{meta['auth']}@unit.invalid:{meta['port']}?type=tcp"
                   f"&security=reality&sni=radar.test&pbk={meta['pbk']}&sid=aba1&flow={flow}")
            nodes, report = adapters.inspect_feed(uri)
            self.assertEqual(report["accepted"], 1)
            node = next(iter(nodes.values()))
            with patch.object(protocols, "goodip", return_value=lab.LO):
                outbound = protocols.outbound(node, lab.LO)
            self.assertEqual(outbound["settings"]["flow"], flow)
            with lab.core(server, meta["port"]):
                port = lab.port()
                config = dict(
                    log=dict(loglevel="none"),
                    inbounds=[dict(protocol="socks", listen=lab.LO, port=port,
                                   settings=dict(auth="password",
                                                 accounts=[{"user":"radar","pass":lab.AUTH}]))],
                    outbounds=[outbound],
                )
                with lab.core(config, port):
                    lab.probe(http, port, lab.XR)
        lab.main(exercise)
