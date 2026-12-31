"""Offline iOS browser fixtures. All requests intercepted, no provider access."""
import json
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

backend = Path(__file__).resolve().parents[2] / "backend"
shell = (backend / "mobile.html").read_text()
csp = (backend / "app.py").read_text().split('async def mobile():', 1)[1].split(
    '"Content-Security-Policy": "', 1
)[1].split('"', 1)[0]
url = "https://radar.test/iphone"
node = dict(proto="vless", network="tcp", security="tls", host="192.0.2.1",
            port=443, auth="c437b620-1ea5-4b07-b9b5-d492fe22a01a", sni="example.org")


def exercise(browser, device):
    context = browser.new_context(**dict(device, device_scale_factor=1), service_workers="block", reduced_motion="reduce")
    page = context.new_page()
    page.set_default_timeout(15000)
    errors, calls, tokens = [], [], set()
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    reply = {"phase": "none"}

    def respond(route):
        req = route.request
        path = urlsplit(req.url).path
        if path == "/iphone":
            return route.fulfill(content_type="text/html; charset=utf-8", body=shell,
                                 headers={"Content-Security-Policy": csp})
        if path == "/v2/access":
            assert req.url == "https://radar.test/v2/access"
            token = req.headers["authorization"]
            assert token.startswith("Bearer ") and len(token) == 79
            tokens.add(token)
            calls.append(req.post_data_json)
            if reply == "offline":
                return route.abort()
            return route.fulfill(json=reply)
        return route.fulfill(json={"servers": [], "countries": {}})

    context.route("**/*", respond)
    page.goto(url + "#bots=FirstBot,SecondBot,FirstBot")
    assert not page.locator("#myBots,#manualBots,#telegramSearch,a[href*='t.me/']").count()
    reply = {"phase": "telegram_found", "listedBot": "PrivateBot"}
    assert "FirstBot" not in page.url
    assert not calls
    click = page.locator
    start, status = click("#newTrial"), click("#trialStatus")
    expect(start).to_have_text("Новый пробник")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    start.click()
    click("#cancelTrial").click()
    assert calls == [{"action": "telegram_search"}]
    assert "PrivateBot" not in page.content()
    start.click()
    claim = click("#claimTrial")
    claim.wait_for()
    reply = {"phase": "checking"}
    claim.evaluate("b=>{b.click();b.click()}")
    expect(click("#trialState")).to_contain_text("продолжается")
    assert calls[-1] == {"action": "telegram_claim", "confirm": True}
    reply = {"phase": "telegram_found", "replace": True}
    start.click()
    expect(click("#replaceWarning")).to_be_visible()
    reply = {"phase": "unavailable", "reason": "menu"}
    claim.click()
    expect(click("#trialState")).to_contain_text("меню")
    assert calls[-1] == {"action": "telegram_replace", "confirm": True}
    for phase, text in (("none", "нет"), ("unavailable", "нет проверенного"),
                        ("expired", "закончился"), ("offline", "получить ответ")):
        reply = "offline" if phase == "offline" else dict(phase=phase)
        status.click()
        expect(click("#trialState")).to_contain_text(text)
        expect(click("#trialFile")).to_be_hidden()
    page.reload()
    for variant in ({}, dict(proto="trojan", network="ws", wsHost="example.org", path="/"),
                    dict(proto="vmess", network="grpc", service="example"),
                    dict(proto="hysteria2", network="hysteria"),
                    dict(proto="shadowsocks", method="aes-128-gcm"),
                    dict(security="reality", pbk="B" * 42 + "A", sid="00", flow="xtls-rprx-vision")):
        reply = dict(phase="active", expires=int(time.time()) + 600,
                     servers=[dict(individual=True, node={**node, **variant})])
        start.click()
        with page.expect_download() as download:
            click("#trialFile").click()
        path = download.value.path()
        config = json.loads(path.read_text())
        assert len(config["outbounds"]) == 1
        assert config["outbounds"][0]["type"] == variant.get("proto", "vless")
        assert config["route"]["final"] == "trial"
        if shutil.which("sing-box"):
            subprocess.run(["sing-box", "check", "-c", str(path)], check=True)
        assert node["auth"] not in page.content()
        assert node["auth"] not in page.evaluate("JSON.stringify(localStorage)")
    assert len(tokens) == 1 and sum(c["action"] == "telegram_claim" for c in calls) == 1
    page.goto(url.replace("radar.test", "radar-vpn-reserve.onrender.com"))
    expect(start).to_be_hidden()
    expect(click("#trialMain")).to_be_visible()
    assert not errors, errors
    context.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        for name in ("iPhone SE", "iPhone 13", "iPad Pro 11"):
            exercise(browser, pw.devices[name])
            print(name, "passed")
        browser.close()
