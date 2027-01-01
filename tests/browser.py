import plistlib, os, subprocess, tempfile, time, secrets, sys, httpx, uuid
from playwright.sync_api import sync_playwright

token = secrets.token_hex(24)
env = dict(
    {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "PYTHONPATH", "HOME", "LANG")
    },
    DB_PATH=":memory:",
    DATA_SECRET=secrets.token_hex(24),
    ADMIN_TOKEN=token,
    XRAY=os.environ.get("XRAY", "./xray"),
    RADAR_REDIS="redis://127.0.0.1:19146",
    RADAR_EDGE="0",
    GEMINI_API_KEY="test-only",
)
with tempfile.TemporaryDirectory() as folder:
    r = subprocess.Popen(
        [
            "redis-server",
            "--port",
            "19146",
            "--bind",
            "127.0.0.1",
            "--save",
            "",
            "--dir",
            folder,
        ],
        stdout=subprocess.DEVNULL,
    )
    try:
        pr = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.app:app",
                "--port",
                "18672",
                "--no-access-log",
            ],
            env=env,
        )
        try:
            with sync_playwright() as p:
                b = p.chromium.launch(
                    executable_path=os.environ.get("CHROMIUM"),
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
                )
                page = b.new_page(
                    locale="ru-RU", viewport={"width": 390, "height": 844}
                )
                page.set_default_timeout(6000)
                page.on("pageerror", lambda e: print("browser error", e.name))
                time.sleep(3)
                page.route("**/v1/android/channels", lambda route: route.fulfill(
                    json={"stable": None, "beta": "7.1.21"}))
                page.goto("http://127.0.0.1:18672/")
                page.locator("#api").filter(has_text="Доступен").wait_for()
                page.locator("#offers").filter(has_text="нет партнёров").wait_for()
                assert page.evaluate("document.documentElement.scrollWidth<=390")
                page.locator("#motion").click()
                if os.environ.get("SITE_SCREEN"):
                    page.set_viewport_size({"width": 1440, "height": 910})
                    page.screenshot(path=os.environ["SITE_SCREEN"])
                    page.set_viewport_size({"width": 390, "height": 844})
                assert page.locator("#views button").count() == 10
                for button in page.locator("#views button").all():
                    button.click()
                    page.evaluate("document.querySelector('#shot').decode()")
                page.locator("#views button").filter(has_text="Поиск на ТВ").click()
                assert "подписка напрямую" in page.locator("#shotGuide").text_content()
                assert page.evaluate("document.documentElement.scrollWidth<=390")
                page.locator("#stable").click()
                assert not page.locator(".apkLink").first.is_visible()
                assert page.locator("#primary").get_attribute("href") == "#apps"
                page.locator("#beta").click()
                assert page.locator(".apkLink").first.is_visible()
                assert page.locator(".apkLink").first.get_attribute("href") == "/download?channel=beta"
                page.locator("#lang").click()
                page.locator("html[lang=en]").wait_for()
                assert page.locator("#title").text_content() == "Find.Verify.Connect."
                page.locator("#lang").click()
                page.locator("html[lang=ru]").wait_for()
                print("RU/EN, globe toggle, screenshot views and small-screen width OK")
                page.goto("http://127.0.0.1:18672/admin/telegram")
                page.locator("#token").fill(token)
                page.locator("#login button").click()
                page.wait_for_selector("#pair")
                page.get_by_role("button", name="Настройки", exact=True).click()
                page.get_by_text("Поиск ботов · последние 24 часа", exact=True).click()
                page.locator("#tgSummary").filter(has_text="Запросов").wait_for()
                assert "Тайм-аут" in page.locator("#tgReasons").inner_text()
                assert page.locator("#tgFunnel section").count() == 4
                assert "Уникальных ботов" in page.locator("#tgFunnel").inner_text()
                assert "Сохранено с рабочими узлами" in page.locator("#tgFunnel").inner_text()
                assert "встроенные" in page.locator("#tgPhrases").inner_text()
                assert page.evaluate("document.documentElement.scrollWidth<=390")
                generated = []

                def mock_preview(route):
                    generated.append(route.request.post_data_json)
                    route.fulfill(
                        json={
                            "terms": ["free vpn servers"],
                            "insights": [
                                {
                                    "name": "public/catalog",
                                    "reads": 1,
                                    "signals": ["free", "trial", "api"],
                                    "kind": "trial-api",
                                }
                            ],
                        }
                    )

                page.route("**/admin/gemini", mock_preview)
                page.once("dialog", lambda dialog: dialog.dismiss())
                page.locator("#aiSuggest").click()
                assert not generated
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#aiSuggest").click()
                page.locator("#aiResult").filter(
                    has_text="Проверь новые строки"
                ).wait_for()
                assert page.locator("#customTerms").input_value() == "free vpn servers"
                assert "API пробного периода" in page.locator("#aiPreview").inner_text()
                assert "не настроены" in page.locator("#providerCount").inner_text()
                assert generated == [{"adultFreeProject": True}]
                print(
                    "Gemini: cancellation, preview only and no credentials in request OK"
                )
                page.locator("#menu button").filter(has_text="Telegram").click()
                page.locator("#pair").click()
                page.locator("#pin").filter(has_text="Код на").wait_for()
                pin = page.locator("#pin").text_content().split()[-1]
                key = str(uuid.uuid4()) + str(uuid.uuid4())
                for expected in [200, 401]:
                    response = httpx.post(
                        "http://127.0.0.1:18672/v1/trial",
                        json=dict(action="pair", code=pin),
                        headers={"Authorization": "Bearer " + key},
                    )
                    assert response.status_code == expected, response.status_code
                page.reload()
                page.wait_for_selector("#unpair")
                page.get_by_role("button", name="Источники", exact=True).click()
                page.locator("#formatFile").set_input_files({
                    "name":"check.json", "mimeType":"application/json",
                    "buffer": b'["trojan://fixture-pass@unit.invalid:443?security=tls","tuic://unsupported"]',
                })
                page.locator("#formatForm button").click()
                page.locator("#formatResult").filter(has_text="Частичный разбор").wait_for()
                assert "fixture-pass" not in page.locator("#formatResult").inner_text()
                page.locator("#menu").get_by_text("История",exact=True).click()
                page.locator("#dailyReports").filter(has_text="Сегодня").wait_for()
                with page.expect_download() as dl:
                    page.locator("#dailyReports button").first.click()
                import json
                summary=json.loads(dl.value.path().read_text())
                assert summary["closed"] is False and summary["timezone"]=="UTC+03:00"
                assert "fixture-pass" not in str(summary)
                print("Mixed formats and calendar report download passed")
                page.locator("#menu").get_by_text("Источники",exact=True).click()
                page.locator("#ownProfile").wait_for()
                page.locator("#source").fill("bot:unitbot")
                page.locator("#feedPrefix").wait_for()
                assert page.locator("#command option").count() == 16
                page.locator("#ownFile").set_input_files(
                    {
                        "name": "invalid.txt",
                        "mimeType": "text/plain",
                        "buffer": b"no config",
                    }
                )
                page.locator("#ownProfile button").click()
                page.locator("#ownMessage").filter(has_text="Проверь формат").wait_for()
                page.get_by_role("button", name="Telegram", exact=True).click()
                page.on("dialog", lambda d: d.accept())
                page.locator("#unpair").click()
                page.wait_for_selector("#unpair", state="hidden")
                response = httpx.post(
                    "http://127.0.0.1:18672/v1/trial",
                    json=dict(action="status"),
                    headers={"Authorization": "Bearer " + key},
                )
                assert response.status_code == 401
                print(
                    "admin UI (offline Telegram, invalid import, provider menu) / pairing / reject PIN replay / revoke: passed"
                )
                page.goto("http://127.0.0.1:18672/iphone")
                page.locator("#state").filter(has_text="сейчас нет").wait_for()
                page.locator("#lookup").click()
                page.locator("#state").filter(has_text="сейчас нет").wait_for()
                page.evaluate("navigator.serviceWorker.ready.then(x=>x.scope)")
                assert page.evaluate("document.documentElement.scrollWidth<=390")
                if os.environ.get("WEB_SCREEN"):
                    page.screenshot(path=os.environ["WEB_SCREEN"], full_page=True)
                page.locator("#issue").click()
                page.locator("#chainState").filter(has_text="Нет подходящей пары").wait_for()
                assert not page.locator("#chainResult").is_visible()

                # No public traffic, provider sessions, real credentials or VPN claims.
                from urllib.parse import quote
                path = "/v1/cascade/" + "a"*32
                link = "https://radar-vpn-hub.onrender.com" + path + ".json"
                deep = "sing-box://import-remote-profile?url=" + quote(link, safe="") + "#RADAR"
                selections = []
                failures = [{"stage":"baseline"}, {"stage":"udp_dns","timeout":True},
                            {"stage":"exit_ip","reason":"same_as_entry"},
                            {"stage":"youtube","timeout":True,"reason":"pair_deadline"},
                            {"stage":"private-marker","reason":"private-marker"}]
                def chain_reply(route):
                    if route.request.method == "GET":
                        route.fulfill(json={"countries":{"FR":2,"FI":1}})
                        return
                    request = route.request.post_data_json
                    selections.append(request)
                    if request["direction"]=="from_ru":
                        if failures:
                            route.fulfill(status=503,json={"status":"verification_failed","checks":[failures.pop(0)]})
                            return
                        route.fulfill(status=503,json={"status":"no_pair"})
                        return
                    assert request in ({"direction":"auto"},dict(direction="manual",entry="FR",exit="FI"))
                    route.fulfill(json=dict(status="ready",format="sing-box",entry="FR",exit="FI",
                        mbps=21,latency=144,ttl=12,url=link,importUrl=deep,qr=path+".png"))
                page.route("**/v1/cascade", chain_reply)
                png = page.request.get("http://127.0.0.1:18672/radar.png").body()
                page.route("**"+path+".png", lambda route: route.fulfill(content_type="image/png", body=png))
                page.context.grant_permissions(["clipboard-read", "clipboard-write"])
                page.reload()
                for phrase, offer_auto in [("собственный IP", False), ("DNS по UDP", True),
                                           ("одинаковый IP", True), ("всей пары", True),
                                           ("Пара не прошла", True)]:
                    page.locator("#issue").click()
                    page.locator("#chainState").filter(has_text=phrase).wait_for()
                    assert page.locator("#tryAuto").is_visible() == offer_auto
                    assert not page.locator("#chainResult").is_visible()
                    assert "private-marker" not in page.locator("#chainState").inner_text()
                assert len(selections)==5 and not failures
                selections.clear()
                page.locator("#issue").click()
                page.locator("#chainState").filter(has_text="Нет подходящей пары").wait_for()
                page.locator("#tryAuto").wait_for()
                assert [item["direction"] for item in selections]==["from_ru"]
                page.locator("#tryAuto").click()
                page.locator("#chainResult").wait_for()
                assert selections[-1]=={"direction":"auto"}
                assert not page.locator("#hopFields").is_visible()
                def revoked(route):
                    assert route.request.method == "HEAD"
                    route.fulfill(status=410, body="")
                page.route("**"+path+".json",revoked)
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                page.locator("#chainState").filter(has_text="устарел").wait_for()
                assert not page.locator("#profileUrl").input_value()
                assert not page.locator("#chainResult").is_visible()
                print("Explicit auto fallback and stale profile removal passed")
                page.locator("#direction").select_option("manual")
                page.locator("#entry").select_option("FR")
                page.locator("#exit").select_option("FI")
                page.locator("#issue").click()
                page.locator("#chainResult").wait_for()
                assert page.locator("#openSfi").get_attribute("href") == deep
                page.locator("#copyUrl").click()
                page.locator("#copyUrl").filter(has_text="скопирована").wait_for()
                assert page.evaluate("navigator.clipboard.readText()") == link
                assert page.evaluate("document.documentElement.scrollWidth<=390")
                page.evaluate("() => {const t = Date.now(); Date.now=()=>t+13000; document.dispatchEvent(new Event('visibilitychange'))}")
                page.locator("#chainState").filter(has_text="истёк").wait_for()
                assert not page.locator("#profileUrl").input_value()
                assert not page.locator("#chainQr").get_attribute("src")
                assert not page.locator("#openSfi").get_attribute("href")
                print("Safari page in Chromium: empty catalog, mocked manual import, copy and expiry passed")
                page.goto("http://127.0.0.1:18672/profile")
                page.wait_for_load_state("networkidle")
                calls = []
                page.on("request", lambda req: calls.append(req.url.partition(":")[0]))
                for key, val in dict(
                    user="unit<&>",
                    host="http://vpn.invalid",
                    remote="vpn.invalid",
                    local="client.invalid",
                ).items():
                    page.locator("#" + key).fill(val)
                page.locator("button").click()
                assert "Проверь" in page.locator("#status").inner_text()
                page.locator("#host").fill("vpn.invalid")
                page.locator("#onDemand").check()
                with page.expect_download(timeout=5000) as event:
                    page.locator("button").click()
                with open(event.value.path(), "rb") as f:
                    doc = plistlib.load(f)
                vpn = doc["PayloadContent"][0]
                assert (
                    vpn["VPNType"] == "IKEv2"
                    and vpn["IKEv2"]["AuthName"] == "unit<&>"
                    and vpn["IKEv2"]["OnDemandRules"][0]["InterfaceTypeMatch"] == "WiFi"
                    and "AuthPassword" not in vpn["IKEv2"]
                )
                assert not set(calls).difference({"blob", "data"}), calls
                assert page.evaluate("document.documentElement.scrollWidth<=390")
                print("profile download, no password, no requests, small screen OK")
                b.close()
        finally:
            pr.terminate()
            pr.wait(timeout=15)
    finally:
        r.terminate()
        r.wait(timeout=10)
