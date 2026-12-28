"""Smoke-test navigation on a fresh install without a real subscription."""
import subprocess
import time
import re
from xml.etree import ElementTree as ET


def shell(*args):
    return subprocess.check_output(["adb", "shell", *args], timeout=22, text=True)


def screen(label, capture=None, tap=False):
    shell("uiautomator", "dump", "/sdcard/radar-ui.xml")
    root = ET.fromstring(shell("cat", "/sdcard/radar-ui.xml"))
    node = next((x for x in root.iter("node") if x.get("text", "").startswith(label)), None)
    assert node is not None, label
    if capture:
        with open("build/radar-" + capture + ".png", "wb") as f:
            subprocess.run(["adb", "exec-out", "screencap", "-p"], stdout=f, check=True)
    if tap:
        l,t,r,b = map(int,re.findall(r"\d+",node.get("bounds")))
        shell("input","tap",str((l+r)//2),str((t+b)//2))
        time.sleep(1)


screen("Найти новые серверы", tap=True)
screen("Поиск бесплатного доступа","find")
assert "Привязать подписку" not in shell("cat","/sdcard/radar-ui.xml")
shell("input","keyevent","KEYCODE_BACK")
time.sleep(1)
screen("Статистика",tap=True)
screen("Последние подключения","stats")
screen("Настройки",tap=True)
screen("Диагностика сети","settings")
assert "Привязать подписку" not in shell("cat","/sdcard/radar-ui.xml")
screen("Тема",tap=True)
screen("Оформление","themes")
shell("input","keyevent","KEYCODE_BACK")
time.sleep(1)
screen("Главная",tap=True)
screen("Страна")
print("navigation_verified")
