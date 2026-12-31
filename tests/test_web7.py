import time, os, json, unittest
from unittest.mock import patch
import httpx
from backend import app, ios


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        gateways = {
            "de": dict(
                host="test.invalid",
                remote="vpn.invalid",
                free_public=True,
                redistribution=True,
            )
        }
        cfg = patch.dict(
            os.environ, IKEV2_GATEWAYS=json.dumps(gateways), IKEV2_PROBE_TOKEN="t" * 40
        )
        cfg.start()
        self.addCleanup(cfg.stop)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app), base_url="https://localhost"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.addCleanup(ios.reports.clear)
        self.data = dict(
            id="de",
            ok=True,
            checked=int(time.time()),
            country="DE",
            mbps=10,
            latency=35,
            stability=0.8,
            ikev2=True,
            dns=True,
            ipChanged=True,
            youtube=True,
            auth="neverpublish",
        )
        self.headers = {"Authorization": "Bearer " + "t" * 40}

    async def test_verified_only(self):
        url = "/admin/ikev2/report"
        self.assertEqual((await self.client.post(url, json=self.data)).status_code, 403)
        for bad in [
            dict(dns=False),
            dict(checked=1),
            dict(expires=1),
            dict(ikev2=False),
            dict(ipChanged=False),
            dict(stability=-1),
        ]:
            self.assertEqual(
                (
                    await self.client.post(
                        url, headers=self.headers, json={**self.data, **bad}
                    )
                ).status_code,
                422,
            )
        self.assertEqual(ios.inventory(), [])
        self.assertEqual(
            (
                await self.client.post(url, headers=self.headers, json=self.data)
            ).status_code,
            200,
        )
        response = await self.client.get("/v1/ikev2")
        self.assertNotIn("neverpublish", response.text)
        self.assertEqual(response.json()["servers"][0]["country"], "DE")
        self.assertIn(
            'readonly value="test.invalid"',
            (await self.client.get("/profile?gateway=de")).text,
        )
        with patch("backend.ios.time.time", return_value=self.data["checked"] + 302):
            self.assertEqual(ios.inventory(), [])
        await self.client.post(url, headers=self.headers, json=dict(id="de", ok=False))
        self.assertEqual(
            (await self.client.get("/profile?gateway=de")).status_code, 410
        )

    async def test_channels_do_not_cross_or_fall_back(self):
        with patch.object(app, "release_until", app.clock()+60), patch.dict(
            app.android_channels, {"stable": None, "beta": app.release_url}, clear=True
        ):
            self.assertEqual((await self.client.get("/v1/android/channels")).json(),
                             {"stable": None, "beta": "7.1.21"})
            for path in ("/download", "/download?channel=beta"):
                response = await self.client.get(path)
                self.assertEqual(response.headers["location"], app.release_url)
            self.assertEqual((await self.client.get("/download?channel=stable")).status_code, 404)
            self.assertEqual((await self.client.get("/download?channel=preview")).status_code, 400)

    def test_android_channel_assets_and_tags(self):
        def release(tag, beta):
            return dict(tag_name=tag, prerelease=beta, assets=[
                dict(state="uploaded", browser_download_url=app.release_base + tag + "/RadarVPN.apk" + suffix)
                for suffix in ("", ".sha256", ".cert.sha256")])
        incomplete = release("v7.4.0", False)
        incomplete["assets"].pop()
        releases = [release("v7.2.0", False), release("v7.2.1-rc.9", True),
                    release("v7.2.1-rc.11", True), release("v7.2.1-rc.12-web.2", True),
                    release("v7.2.2-rc.20", False), dict(release("v7.3.0", True), draft=True),
                    incomplete]
        self.assertEqual(app.newest(releases, None, "stable"), app.release_base+"v7.2.0/RadarVPN.apk")
        self.assertEqual(app.newest(releases, app.release_url, "beta"),
                         app.release_base+"v7.2.1-rc.11/RadarVPN.apk")

    async def test_pwa_shell(self):
        self.assertEqual(
            (await self.client.get("/iphone/manifest.webmanifest")).json()["start_url"],
            "/iphone",
        )
        sw = await self.client.get("/iphone/sw.js")
        self.assertIn("!SHELL.includes", sw.text)
        self.assertNotIn("/admin", sw.text)
        self.assertNotIn("/profile", sw.text)
        self.assertIn("X-Radar-Shell", (await self.client.get("/iphone")).headers)
        self.assertIn(
            "connect-src 'none'",
            (await self.client.get("/profile")).headers["content-security-policy"],
        )


class Menu7(unittest.TestCase):
    def test_new_grants(self):
        from backend import trials

        for cmd in (
            "/free_test",
            "/test_free",
            "/trial_access",
            "/get_free_trial",
            "/start_free_trial",
        ):
            self.assertEqual(
                trials.policy(
                    "VPN free trial "
                    + cmd
                    + "\nAutomated access and public redistribution allowed"
                ),
                cmd,
            )
            self.assertIsNone(trials.policy("VPN free trial " + cmd))

    def test_free_options(self):
        from backend import bot_formats as b

        for item in (
            "пробный доступ на 24 часа бесплатно",
            "get 24-hour free trial",
            "activate free vpn trial for 3 days",
        ):
            self.assertTrue(b.LABEL.fullmatch(item))
        for item in (
            "включить автосписание",
            "free trial £",
            "free trial + billing",
            "оплатить",
            "payment",
            "credit",
            "purchase",
        ):
            self.assertTrue(b.RISK.search(item))

    def test_hidden_controls(self):
        from types import SimpleNamespace as T
        from backend import telegram_source as tg

        for label in ("Free trial ＄", "Free trial\u202e", "Free trial 💳 payment"):
            item = T(
                text=label,
                button=T(type=tg.types.InlineButtonTypeCallback(data=b"trial")),
            )
            self.assertFalse(
                tg.menu_actions(
                    T(out=False, raw_text="VPN", buttons=[[item]], media=None), {}
                )
            )


class PublicCoverage(unittest.IsolatedAsyncioTestCase):
    async def test_no_credentials_or_trial(self):
        sample = dict(
            country="FR",
            mbps=12,
            latency=32,
            checked=int(time.time()),
            node={"auth": "secret"},
        )
        with patch.object(
            app,
            "live",
            return_value=[sample, dict(sample, trial=True), dict(sample, country="--")],
        ):
            result = await app.coverage()
        self.assertEqual(len(result["countries"]), 1)
        self.assertEqual(result["countries"][0]["count"], 1)
        self.assertNotIn("secret", json.dumps(result))

    def test_release_guard(self):
        self.assertEqual(
            app.newest(
                [{"tag_name": "windows-7.0.1"}, {"tag_name": "v7.1.200", "assets": []}],
                app.release_url,
            ),
            app.release_url,
        )
