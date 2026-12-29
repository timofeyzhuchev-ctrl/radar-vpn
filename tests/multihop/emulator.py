"""Exercise the public catalog in the signed APK, never provision a trial."""
import re
import time
from network_check import shell, ui, click, probe

APP = "net.radarvpn.tv"


def until(label, *, description=False, timeout=10):
    key = "content-desc" if description else "text"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for node in ui().iter("node"):
            if node.get(key, "").strip().casefold().startswith(label.casefold()):
                return node
        time.sleep(.4)
    raise RuntimeError("Control not found: " + label)


def tap(label):
    click(until(label))
    time.sleep(.6)


def run(reverse):
    shell("am", "force-stop", "net.radarvpn.probe")
    shell("am", "force-stop", APP)
    shell("pm", "clear", APP)
    probe(True)
    shell("logcat", "-c")
    shell("am", "start", "-W", "-n", APP + "/.Main")
    time.sleep(2)
    tap("Настройки")
    tap("Multi-Hop")
    tap("Из-за рубежа → Россия" if reverse else "Россия → за рубеж")
    tap("Выбрать")
    until("Авто → RU" if reverse else "RU → Авто")
    until("Найти другой каскад")
    click(until("Найти и подключить", description=True))
    until("Публичный VPN")
    tap("Продолжить")
    time.sleep(2)
    button = ui().find(".//*[@resource-id='android:id/button1']")
    if button is not None and button.get("package") in ("com.android.vpndialogs", "android"):
        click(button)
    name = "to_ru" if reverse else "from_ru"
    deadline = time.monotonic() + 155
    while time.monotonic() < deadline:
        time.sleep(2)
        events = shell("logcat", "-d", "-s", "RadarTest:I")
        if "active connect_ms=" in events:
            texts = [n.get("text", "") for n in ui().iter("node")]
            route = r"[A-Z]{2} → RU" if reverse else r"RU → [A-Z]{2}"
            assert any(re.search(route, s) and "Мбит/с" in s for s in texts), "wrong direction"
            probe(False)
            print("verified_live_pair", name, re.findall(r"connect_ms=\d+", events)[-1])
            return
        if "stopped:" in events:
            assert "active connect_ms=" not in events
            until("Найти и подключить", description=True)
            if "Нет серверов для каскада" in events or "Нет серверов для независимого" in events:
                print("::notice::no_eligible_pair", name, "no single-hop fallback")
                return
            if "Каскад не прошёл проверку" in events:
                print("::warning::pair_tests_rejected", name, "no single-hop fallback")
                return
            raise RuntimeError("Catalog or tunnel failed instead of completing pair selection")
    raise TimeoutError("Unbounded search or UI stall")


if __name__ == "__main__":
    if shell("getprop", "ro.kernel.qemu") != "1":
        raise RuntimeError("Disposable emulator required")
    for reverse in (False, True):
        try:
            run(reverse)
        finally:
            shell("am", "force-stop", APP)
