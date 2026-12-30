"""A disposable unpaired installation, simulated bot, real FastAPI and VPN probes."""

import asyncio
import os
import secrets
import subprocess
import tempfile
import time
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
from fastapi import HTTPException
import httpx
import uvicorn
from telethon import functions, types
from network_check import probe, ui, shell, click

assert shell("getprop", "ro.kernel.qemu") == "1"
for key in list(os.environ):
    if key.startswith(("RADAR_", "TG_", "GEMINI_")):
        os.environ.pop(key)
os.environ.update(
    DATA_SECRET=secrets.token_hex(32),
    DB_PATH=":memory:",
    RADAR_REDIS="redis://127.0.0.1:19435",
    RADAR_PRIVATE_OFFERS="1",
)
from backend import app, secure, subscription, trials


async def public_nodes():
    # Only the existing public catalogue, never a real claim or Telegram session.
    async def candidates(host):
        try:
            async with httpx.AsyncClient(timeout=18, trust_env=False) as client:
                res = await client.get(
                    f"https://radar-vpn-{host}.onrender.com/v1/servers"
                )
                res.raise_for_status()
                return res.json()["servers"]
        except Exception:
            return []

    for attempt in range(4):
        rows = await asyncio.gather(candidates("hub"), candidates("reserve"))
        out = {}
        for row in sorted(rows[0] + rows[1], key=lambda x: -x.get("mbps", 0)):
            if (
                row["node"]["proto"] not in ("vless", "trojan", "ss", "vmess")
                or any(k in row for k in ("private", "trial", "individual"))
                or row.get("expires")
                and row["expires"] < time.time() + 600
                or time.time() - row["checked"] >= 360
            ):
                continue
            out[row["id"]] = row["node"]
            if len(out) >= 12:
                break
        if out and (len(out) >= 3 or attempt == 3):
            print("public_inputs", len(out))
            return out
        await asyncio.sleep(5)
    raise RuntimeError("No current public inputs for relay verification")


def provider(nodes):
    peer = Obj(username="FixtureVpnBot", id=1001, bot=True)
    profile = Obj(about="VPN", bot_info=Obj(commands=[], description=""))
    tg = AsyncMock()
    tg.is_user_authorized.return_value = True
    tg.get_entity.return_value = peer
    tg.send_message.return_value = Obj(id=101)
    tg.side_effect = lambda req: (
        Obj(chats=[], users=[peer])
        if isinstance(req, functions.contacts.SearchRequest)
        else Obj(full_user=profile)
    )
    label = "Попробовать бесплатно"
    button = Obj(
        text=label,
        click=AsyncMock(),
        button=types.KeyboardInlineButton(
            text=label, type=types.InlineButtonTypeCallback(data=b"trial")
        ),
    )
    common = dict(
        sender_id=peer.id,
        reply_to_msg_id=None,
        out=False,
        edit_date=None,
        fwd_from=None,
        via_bot_id=None,
        media=None,
    )
    menu = Obj(**common, id=102, raw_text="VPN", buttons=[[button]])
    receipt = Obj(
        **common,
        id=103,
        raw_text="Free trial\nhttps://fixture.invalid/sub/anonymousFixtureOnly",
        buttons=None,
    )
    def messages(target, **kw):
        if kw.get("ids") == [receipt.id]:
            return [receipt]
        return {101: [menu], 102: [receipt]}.get(kw.get("min_id"), [])

    tg.get_messages.side_effect = messages
    secure.current = "online"
    secure.session = True
    secure.client = lambda: tg
    trials.state.update(phase="idle", enabled=True)
    # This is the only mocked feed. The Xray, IP, DNS and speed checks remain real.
    subscription.download = AsyncMock(return_value=(nodes, int(time.time()) + 480, -1))
    return tg, button


def tap(label):
    for _ in range(4):
        el = next(
            (
                x
                for x in ui().iter("node")
                if x.get("text", "").strip().casefold() == label.casefold()
            ),
            None,
        )
        if el is not None:
            click(el)
            time.sleep(1)
            return
        time.sleep(1)
    raise RuntimeError("Expected button not found: " + label)


def connect():
    probe(True)
    shell("logcat", "-c")
    shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
    time.sleep(3)
    tap("Найти новые серверы")
    tap("Запросить один пробник")
    tap("Продолжить")
    ok = ui().find(".//*[@resource-id='android:id/button1']")
    if ok is not None and ok.get("package") == "com.android.vpndialogs":
        click(ok)
    verify_route()


def verify_route():
    for _ in range(50):
        time.sleep(2)
        events = shell("logcat", "-d", "-s", "RadarTest:I")
        if "active connect_ms=" in events:
            assert (
                "fixture_individual=true" in events
                and "fixture_individual=false" not in events
            ), "public fallback cannot pass"
            assert any(
                "Пробный доступ ·" in x.get("text", "") for x in ui().iter("node")
            ), "missing active lease"
            print("button_subscription_visible")
            probe(False)
            return
        if "stopped:" in events:
            break
    raise RuntimeError("No verified individual route")


def restart(*args):
    shell("am", "force-stop", "net.radarvpn.tv")
    time.sleep(3)
    probe(True)
    shell("logcat", "-c")
    shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main", *args)


def refuse():
    restart("--ez", "checkRefusal", "true")
    for _ in range(20):
        time.sleep(1)
        if "refused_routes_evicted" in shell("logcat", "-d", "-s", "RadarTest:I"):
            print("refused_routes_evicted_offline")
            return
    raise RuntimeError("Cache refusal test failed")


def reopen():
    restart()
    time.sleep(3)
    tap("Найти новые серверы")
    labels = [x.get("text", "").strip().casefold() for x in ui().iter("node")]
    assert "использовать подписку" in labels and "запросить один пробник" not in labels
    tap("Использовать подписку")
    verify_route()
    print("restart_saved_offer_no_second_claim")


async def main():
    nodes = await public_nodes()
    await secure.init(app.DB)
    assert secure.shared
    tg, button = provider(nodes)
    requests = []
    real_access = app.individual.access

    faults = []

    async def counted(auth, body):
        requests.append(body.get("action"))
        if faults:
            # No additional issuance is ever allowed in the recovery flow.
            assert body.get("action") == "status"
            phase = faults.pop(0)
            print("injected_status", phase)
            if phase == "outage":
                raise HTTPException(503)
            return {"phase": phase, "servers": []}
        result = await real_access(auth, body)
        print(
            "api",
            body.get("action"),
            result["phase"],
            "verified",
            len(result["servers"]),
        )
        return result

    app.individual.access = counted
    server = uvicorn.Server(
        uvicorn.Config(
            app.app,
            host="127.0.0.1",
            port=18443,
            access_log=False,
            lifespan="off",
            ssl_certfile="build/localhost.pem",
            ssl_keyfile="build/localhost.key",
            log_level="error",
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started
        await asyncio.to_thread(connect)
        faults.extend(["unavailable", "outage"])
        await asyncio.to_thread(refuse)
        assert not faults
        faults.append("checking")
        count = len(requests)
        await asyncio.to_thread(reopen)
        assert not faults and len(requests) >= count + 2
        assert requests.count("claim") == 1
        tg.send_message.assert_awaited_once()
        button.click.assert_awaited_once()
        assert not app.live()
        print("one_simulated_bot_activation_real_tunnel_no_public_export")
    finally:
        server.should_exit = True
        await task
        await secure.remote.aclose()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as d:
        proc = subprocess.Popen(
            [
                "redis-server",
                "--bind",
                "127.0.0.1",
                "--port",
                "19435",
                "--dir",
                d,
                "--save",
                "",
            ],
            stdout=subprocess.DEVNULL,
        )
        try:
            asyncio.run(main())
        finally:
            proc.terminate()
            proc.wait()
