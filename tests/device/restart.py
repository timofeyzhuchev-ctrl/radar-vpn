"""After direct.py, force a fresh process without clearing the installation."""
from network_check import probe, ui, shell, click, time, re

assert shell("getprop", "ro.kernel.qemu") == "1"
shell("am", "force-stop", "net.radarvpn.tv")
time.sleep(4)
probe(True)
shell("logcat", "-c")
shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
time.sleep(3)
radar = ui().find(".//*[@content-desc='Найти и подключить']")
if radar is None:
    raise RuntimeError("Radar missing after restart")
click(radar)
for _ in range(45):
    time.sleep(2)
    events = shell("logcat", "-d", "-s", "RadarTest:I")
    if "active connect_ms=" in events:
        assert "direct_verified=" in events
        probe(False)
        print("restart_direct_verified", re.findall(r"connect_ms=\d+", events)[-1])
        break
    if "stopped:" in events:
        raise RuntimeError("Post-restart direct candidates rejected")
else:
    raise RuntimeError("Timeout after restart")
