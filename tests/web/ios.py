"""Public page smoke test using Linux WebKit. Not an iOS VPN installation."""

import plistlib
import time
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright

origin = "https://radar-vpn-hub.onrender.com"

with sync_playwright() as p:
    browser = p.webkit.launch()
    for device in ("iPhone 13", "iPad Pro 11"):
        context = browser.new_context(**p.devices[device], locale="ru-RU")
        page = context.new_page()
        page.set_default_timeout(25000)
        for attempt in range(4):
            response = page.goto(origin + "/iphone", timeout=70000)
            if response.ok and response.headers.get("x-radar-shell") == "1":
                break
            print("Waiting for RADAR service", response.status, flush=True)
            time.sleep(6)
        else:
            raise AssertionError("Deployed shell unavailable")
        page.locator("#lookup:enabled").wait_for()
        assert "недоступен" not in page.locator("#state").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.locator('a[href="#cascade"]').click()
        page.wait_for_function("location.hash === '#cascade'")
        page.wait_for_function(
            "!document.querySelector('#candidateNote').textContent.includes('Обновляем')"
        )
        assert (
            page.locator("#entry").is_disabled()
            and page.locator("#entry").input_value() == "RU"
        )
        page.locator("#direction").select_option("to_ru")
        assert (
            page.locator("#exit").is_disabled()
            and page.locator("#exit").input_value() == "RU"
        )
        page.locator("#direction").select_option("auto")
        assert not page.locator("#hopFields").is_visible()
        assert not page.locator("#chainResult").is_visible()
        page.locator("#direction").select_option("manual")
        assert page.locator("#hopFields").is_visible()
        assert (
            page.locator("#entry").is_enabled() and page.locator("#exit").is_enabled()
        )
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not page.locator("#chainResult").is_visible()
        assert not page.locator("#profileUrl").input_value()
        unknown = context.request.get(origin + "/v1/cascade/" + "0" * 32 + ".json")
        head = context.request.head(origin + "/v1/cascade/" + "0" * 32 + ".json")
        assert head.status == 410 and head.headers["cache-control"] == "no-store"
        assert unknown.status == 410 and unknown.headers["cache-control"] == "no-store"
        assert (
            context.request.get(origin + "/v1/cascade").json()["format"] == "sing-box"
        )
        print(
            device,
            "WebKit: auto + both directions, manual controls, GET/HEAD expiry passed",
        )
        for _ in range(80):
            if page.evaluate("!!navigator.serviceWorker.controller"):
                break
            time.sleep(0.25)
        else:
            raise AssertionError("No controlling service worker")
        cached = page.evaluate("""async () => {
            const names = await caches.keys();
            const cachesByName = await Promise.all(names.map(n => caches.open(n)));
            const requests = await Promise.all(cachesByName.map(c => c.keys()));
            return requests.flat().map(r => new URL(r.url).pathname).sort();
        }""")
        assert cached == sorted(
            ["/iphone", "/iphone/manifest.webmanifest", "/radar.png", "/favicon.png"]
        )
        print(
            device,
            "WebKit: live catalog, responsive page, static offline cache verified",
        )
        context.set_offline(True)
        try:
            page.locator("#direction").select_option("from_ru")
            page.locator("#issue").click()
            page.locator("#chainState").filter(has_text="недоступен").wait_for()
            assert not page.locator("#chainResult").is_visible()
            page.locator("#lookup").click()
            page.locator("#state").filter(has_text="Каталог недоступен").wait_for()
            assert not page.locator("#found a").count()
        finally:
            context.set_offline(False)
        page.goto(origin + "/profile")
        page.wait_for_load_state("networkidle")
        outgoing = []
        page.on("request", lambda req: outgoing.append(urlsplit(req.url).scheme))
        for key, value in dict(
            host="vpn.invalid",
            user="qa<&>",
            local="user.invalid",
            remote="server.invalid",
        ).items():
            page.locator("#" + key).fill(value)
        want_demand = device.startswith("iPhone")
        if want_demand:
            page.locator("#onDemand").check()
        with page.expect_download() as download:
            page.locator("#setup button").click()
        with open(download.value.path(), "rb") as stream:
            profile = plistlib.load(stream)
        assert len(profile["PayloadContent"]) == 1
        vpn = profile["PayloadContent"][0]
        assert (
            vpn["PayloadType"] == "com.apple.vpn.managed" and vpn["VPNType"] == "IKEv2"
        )
        ike = vpn["IKEv2"]
        assert ike["AuthName"] == "qa<&>" and "AuthPassword" not in ike
        assert bool(ike.get("OnDemandEnabled")) == want_demand
        assert not set(outgoing).intersection({"https", "http"})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        print(
            device,
            "WebKit: simulated offline failure, downloaded and parsed local IKEv2 profile, no HTTP while generating",
        )
        context.close()
    browser.close()
