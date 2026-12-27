#!/bin/bash
set -euo pipefail
test "$(adb shell getprop ro.kernel.qemu | tr -d '\r')" = 1
adb install RadarVPN.apk
adb install RadarCheck.apk
adb shell wm size 2160x3840
adb shell wm density 520
adb shell settings put system accelerometer_rotation 0
adb shell settings put system user_rotation 1
adb shell dumpsys webviewupdate | grep -i 'current webview package' || true
sleep 4
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 4
python - <<'PY'
import subprocess,re,time,xml.etree.ElementTree as ET
def shell(*args):
    return subprocess.check_output(["adb","shell",*args],text=True,timeout=25)
def items():
    shell("uiautomator","dump","/sdcard/c.xml")
    return {n.get("text"):n for n in ET.fromstring(shell("cat","/sdcard/c.xml")).iter("node") if n.get("text")}
def click(n):
    a,b,c,d=map(int,re.findall(r"\d+",n.get("bounds")))
    shell("input","tap",str((a+c)//2),str((b+d)//2))
for attempt in range(3):
    start=items()
    country=next((s for s in start if s.startswith("Страна")),None)
    if not country:break
    click(start[country])
    for _ in range(14):
        time.sleep(2)
        opts=items()
        if any("Страны недоступны" in s for s in opts):break
        available=[s for s in opts if "Мбит/с" in s and "мс" in s]
        if available:
            with open("picker.png","wb") as out:subprocess.run(["adb","exec-out","screencap","-p"],stdout=out,check=True)
            click(opts[available[0]])
            time.sleep(1)
            assert any(s.startswith("Страна") and "Авто" not in s for s in items())
            print("country_selected",len(available))
            raise SystemExit
    shell("input","keyevent","KEYCODE_BACK")
    time.sleep(5)
print("country_selection_unconfirmed")
PY
adb shell pm clear net.radarvpn.tv
adb shell pm grant net.radarvpn.tv android.permission.POST_NOTIFICATIONS
adb logcat -c
python tests/device/run.py
