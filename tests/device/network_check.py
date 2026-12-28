import subprocess, re, time
from xml.etree import ElementTree as ET


def shell(*args):
    return subprocess.check_output(
        ["adb", "shell", *args], text=True, timeout=40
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
    for _ in range(45):
        time.sleep(1)
        s = shell("logcat", "-d", "-s", "RadarProbe:I")
        if "failed_" in s:
            raise RuntimeError(re.findall(r"failed_\w+", s)[-1])
        ok = "baseline_ok" if before else "tun_dns_ip_youtube_ok"
        if ok in s:
            print(
                next(
                    line.split("RadarProbe")[-1]
                    for line in s.splitlines()
                    if ok in line
                ),
                flush=True,
            )
            return
    raise RuntimeError("probe timeout")


def ui():
    shell("uiautomator", "dump", "/sdcard/live.xml")
    return ET.fromstring(shell("cat", "/sdcard/live.xml"))


def click(node):
    x, y, r, b = map(int, re.findall(r"\d+", node.get("bounds")))
    shell("input", "tap", str((x + r) // 2), str((y + b) // 2))
