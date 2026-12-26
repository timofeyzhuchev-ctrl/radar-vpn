import subprocess, re, time
from xml.etree import ElementTree as ET


def shell(*args):
    return subprocess.check_output(
        ["adb", "shell", *args], text=True, timeout=18
    ).strip()


def probe(before):
    shell(
        "am",
        "start",
        "-W",
        "-n",
        "net.radarvpn.probe/.Probe",
        "--ez",
        "before",
        str(before).lower(),
    )
    for _ in range(30):
        time.sleep(1)
        s = shell("logcat", "-d", "-s", "RadarProbe:I")
        if "failed_" in s:
            raise RuntimeError(re.findall(r"failed_\w+", s)[-1])
        ok = "baseline_ok" if before else "tun_dns_ip_youtube_ok"
        if ok in s:
            print(ok, flush=True)
            return
    raise RuntimeError("probe timeout")


def ui():
    shell("uiautomator", "dump", "/sdcard/live.xml")
    return ET.fromstring(shell("cat", "/sdcard/live.xml"))


def click(node):
    x, y, r, b = map(int, re.findall(r"\d+", node.get("bounds")))
    shell("input", "tap", str((x + r) // 2), str((y + b) // 2))


probe(True)
shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
time.sleep(1)
shell("input", "keyevent", "KEYCODE_DPAD_CENTER")
for _ in range(2):
    time.sleep(2)
    button = ui().find(".//*[@resource-id='android:id/button1']")
    if button is not None and button.get("package") in (
        "net.radarvpn.tv",
        "com.android.vpndialogs",
        "android",
    ):
        print("confirm", button.get("package"), flush=True)
        click(button)
for _ in range(60):
    time.sleep(3)
    events = shell("logcat", "-d", "-s", "RadarTest:I")
    if "active" in events:
        print(events, flush=True)
        probe(False)
        break
    if "stopped:" in events:
        print(events, flush=True)
        raise RuntimeError("Device rejected candidates")
else:
    print(events, flush=True)
    raise RuntimeError("No active VPN confirmed")
