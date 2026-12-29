"""A fresh unpaired APK with both catalog domains offline in this emulator only."""

import subprocess
from network_check import probe, ui, shell, click, time, re

assert shell("getprop", "ro.kernel.qemu") == "1"
# The test resolver must actually be selected. No traffic is forwarded to a mock VPN.
for service in ("hub", "reserve"):
    name = f"radar-vpn-{service}.onrender.com"
    result = subprocess.run(
        ["adb", "shell", "ping", "-c", "1", "-W", "1", name],
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert "(127.0.0.1)" in result.stdout, "Resolver not active"
    print("isolated", name, flush=True)

probe(True)
shell("logcat", "-c")
shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
time.sleep(3)
radar = ui().find(".//*[@content-desc='Найти и подключить']")
if radar is None:
    raise RuntimeError("Main action unavailable")
click(radar)
time.sleep(2)
for expected in ("net.radarvpn.tv", "com.android.vpndialogs"):
    button = ui().find(".//*[@resource-id='android:id/button1']")
    if button is not None and button.get("package") == expected:
        click(button)
    time.sleep(2)

for _ in range(60):
    time.sleep(2)
    log = shell("logcat", "-d", "-s", "RadarTest:I")
    if "active connect_ms=" in log:
        if "direct_verified=" not in log:
            raise RuntimeError("Direct failover was not observed")
        probe(False)
        print(
            "outage_verified",
            re.findall(r"direct_verified=\d+|connect_ms=\d+", log),
            flush=True,
        )
        break
    if "stopped:" in log:
        raise RuntimeError("Network did not recover with both APIs offline")
else:
    raise RuntimeError("No tunnel under API outage")


# Exercise the actual signed APK through the final consent button. Only run
# after the DNS isolation checks above, never on a live provider account.
def tap_label(text):
    for _ in range(3):
        node = next(
            (
                x
                for x in ui().iter("node")
                if x.get("text", "").strip().casefold() == text.casefold()
            ),
            None,
        )
        if node is not None:
            click(node)
            time.sleep(1)
            return
        time.sleep(1)
    raise AssertionError(text)


shell("am", "force-stop", "net.radarvpn.probe")
shell("pm", "clear", "net.radarvpn.tv")
time.sleep(3)
probe(True)
shell("logcat", "-c")
shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
time.sleep(3)
tap_label("Найти новые серверы")
tap_label("Запросить один пробник")
tap_label("Продолжить")
positive = ui().find(".//*[@resource-id='android:id/button1']")
if positive is not None and positive.get("package") == "com.android.vpndialogs":
    click(positive)
for _ in range(12):
    time.sleep(1)
    labels = [n.get("text", "") for n in ui().iter("node")]
    if any("Нет ответа от провайдера" in s for s in labels):
        print("signed_apk_claim_network_failure_visible", flush=True)
        break
else:
    raise AssertionError("Did not observe the installation claim's offline state")
for _ in range(40):
    events = shell("logcat", "-d", "-s", "RadarTest:I")
    if "active connect_ms=" in events and "direct_verified=" in events:
        probe(False)
        print("trial_button_fallback_tunnel_verified", flush=True)
        break
    time.sleep(2)
else:
    raise AssertionError("No fallback after trial request while both APIs offline")
