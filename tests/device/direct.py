"""Run separately on a wiped emulator, without a paired account or a RADAR catalog request."""

import time, re
from xml.etree import ElementTree as ET


from network_check import probe, ui, shell, click


def tap(name):
    for _ in range(4):
        time.sleep(1)
        shell("uiautomator", "dump", "/sdcard/direct.xml")
        nodes = ET.fromstring(shell("cat", "/sdcard/direct.xml"))
        item = next(
            (x for x in nodes.iter("node") if x.get("text", "").strip() == name), None
        )
        if item is not None:
            a, b, c, d = map(int, re.findall(r"\d+", item.get("bounds")))
            shell("input", "tap", str((a + c) // 2), str((b + d) // 2))
            return
    raise RuntimeError("Missing " + name)


assert shell("getprop", "ro.kernel.qemu").strip() == "1"
shell("am", "force-stop", "net.radarvpn.probe")
shell("pm", "clear", "net.radarvpn.tv")
shell("settings", "put", "system", "user_rotation", "0")
shell("logcat", "-c")
time.sleep(3)
probe(True)
shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
time.sleep(3)
tap("Настройки")
tap("Бесплатная подписка напрямую")
time.sleep(1)
switch = next(
    n
    for n in ui().iter("node")
    if n.get("text", "").strip() == "Бесплатная подписка напрямую"
)
assert switch.get("checked") == "true", "Direct subscription toggle was not selected"
tap("Главная")
time.sleep(1)
home = ui()
assert any("FreeProxyList" in n.get("text", "") for n in home.iter("node"))
pid = shell("pidof", "net.radarvpn.tv")
assert pid.isdecimal()
shell("logcat", "-c")
click(home.find(".//*[@content-desc='Найти и подключить']"))
time.sleep(1)
assert ui().find(".//*[@text='Публичный VPN']") is not None
tap(
    "ПРОДОЛЖИТЬ"
    if any(n.get("text") == "ПРОДОЛЖИТЬ" for n in ui().iter("node"))
    else "Продолжить"
)
time.sleep(2)
button = ui().find(".//*[@resource-id='android:id/button1']")
if button is not None and button.get("package") in (
    "com.android.vpndialogs",
    "android",
):
    click(button)
for _ in range(55):
    time.sleep(2)
    log = shell("logcat", "-d", "--pid=" + pid, "-s", "RadarTest:I")
    if "active connect_ms=" in log:
        assert "direct_verified=" in log
        print(
            "direct_feed_connected",
            re.findall(r"direct_verified=\d+|connect_ms=\d+", log),
            flush=True,
        )
        probe(False)
        print("direct_tunnel_verified")
        break
    if "stopped:" in log:
        raise RuntimeError("Direct subscription was not usable")
else:
    raise RuntimeError("direct timeout")
