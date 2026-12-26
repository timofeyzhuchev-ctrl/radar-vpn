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
for _ in range(24):
    time.sleep(3)
    if "172.28.8.2" in shell("dumpsys", "connectivity"):
        time.sleep(6)
        if "172.28.8.2" in shell("dumpsys", "connectivity"):
            probe(False)
            break
    try:
        doc = ui()
    except (subprocess.SubprocessError, ET.ParseError):
        continue
    statuses = [
        n.get("text", "")
        for n in doc.iter()
        if n.get("package") == "net.radarvpn.tv"
        and n.get("class") == "android.widget.TextView"
    ]
    if len(statuses) > 1:
        print(
            (
                statuses[1][:66]
                if not re.search(r"IP |[0-9]+\.[0-9]+\.", statuses[1])
                else "measuring"
            ),
            flush=True,
        )
    if "VPN активен" in statuses:
        probe(False)
        break
else:
    raise RuntimeError("No active VPN confirmed")
