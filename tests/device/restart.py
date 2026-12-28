"""After direct.py, force a fresh process without clearing the installation."""

from network_check import probe, ui, shell, click, time, re

assert shell("getprop", "ro.kernel.qemu") == "1"
shell("am", "force-stop", "net.radarvpn.tv")
time.sleep(4)
probe(True)
shell("logcat", "-c")
shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
time.sleep(3)
settings = ui().find(".//*[@text='Настройки']")
if settings is None:
    raise RuntimeError("Missing settings")
click(settings)
time.sleep(1)
screen = ui()
direct = next(
    n
    for n in screen.iter("node")
    if n.get("text", "").strip() == "Бесплатная подписка напрямую"
)
assert direct.get("checked") == "true"
click(screen.find(".//*[@text='Главная']"))
time.sleep(1)
radar = ui().find(".//*[@content-desc='Найти и подключить']")
if radar is None:
    raise RuntimeError("Radar missing after restart")
click(radar)
for _ in range(45):
    time.sleep(2)
    events = shell("logcat", "-d", "-s", "RadarTest:I")
    if "active connect_ms=" in events:
        assert "direct_verified=" in events or "direct_cache_candidates=" in events
        print("restart_path", re.findall(r"direct_\w+(?:=\d+)?", events))
        probe(False)
        print("restart_direct_verified", re.findall(r"connect_ms=\d+", events)[-1])
        break
    if "stopped:" in events:
        print(events)
        raise RuntimeError("Post-restart direct candidates rejected")
else:
    raise RuntimeError("Timeout after restart")
