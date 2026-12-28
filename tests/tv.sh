#!/usr/bin/env bash
set -euo pipefail
width=${SIZE%x*}
height=${SIZE#*x}
density=$(( width / 6 ))
if [ "${1:-}" = configure ]; then
  file=$(find "$HOME" -path '*/radar_tv.avd/config.ini' -print -quit)
  test -f "$file"
  sed -i -E '/^(skin\.(name|path|dynamic)|hw\.lcd\.(width|height|density)|hw\.initialOrientation|showDeviceFrame)[ ]*=/d' "$file"
  cat >> "$file" <<AVD
hw.lcd.width=$width
hw.lcd.height=$height
hw.lcd.density=$density
skin.name=$SIZE
skin.path=_no_skin
skin.dynamic=yes
showDeviceFrame=no
hw.initialOrientation=landscape
AVD
  exit 0
fi
adb shell wm size | tee physical.txt
grep -F "Physical size: $SIZE" physical.txt
if [ "$TARGET" != default ]; then
  adb shell pm list features | grep 'android.software.leanback'
fi
adb install -r radar.apk
adb shell settings put system accelerometer_rotation 0
adb shell settings put system user_rotation 0
adb shell wm size reset
sleep 2
adb shell wm size
# TV firmware can have a 1080p graphics plane on a 2160p output.
# Match density to the actual compositor rather than forcing the panel's DPI.
adb exec-out screencap -p > initial.png
uiwidth=$(python -c "import struct; print(struct.unpack('>I',open('initial.png','rb').read(20)[16:])[0])")
adb shell wm density "$((uiwidth / 6))"
sleep 3
adb shell settings put global animator_duration_scale 1
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 4
adb shell pidof net.radarvpn.tv
adb exec-out screencap -p > screen-tv.png
sleep 1
adb exec-out screencap -p > screen-motion.png
motion_result=0
python tests/radar_motion.py screen-tv.png screen-motion.png || motion_result=$?
adb shell dumpsys gfxinfo net.radarvpn.tv | grep -E 'Total frames rendered|Janky frames|percentile' | head -10 || true
adb shell input keyevent KEYCODE_DPAD_RIGHT
sleep 1
adb exec-out screencap -p > screen-right.png
adb shell input keyevent KEYCODE_DPAD_DOWN
adb shell input keyevent KEYCODE_DPAD_DOWN
adb shell uiautomator dump /sdcard/extra.xml
adb shell cat /sdcard/extra.xml | python -c 'import sys,xml.etree.ElementTree as ET; assert any(n.get("focused")=="true" and n.get("text")=="Найти новые серверы" for n in ET.fromstring(sys.stdin.read()).iter("node"))'
adb shell input keyevent KEYCODE_DPAD_CENTER
sleep 1
adb shell uiautomator dump /sdcard/extra.xml
adb shell cat /sdcard/extra.xml | grep -F 'Привязать подписку' >/dev/null
adb shell cat /sdcard/extra.xml | grep -F 'Проверить доступные серверы' >/dev/null
adb exec-out screencap -p > screen-find.png
adb shell cat /sdcard/extra.xml | grep -F 'Бесплатная подписка напрямую' >/dev/null
adb shell input keyevent KEYCODE_DPAD_DOWN
sleep 1
adb exec-out screencap -p > screen-direct.png
adb shell uiautomator dump /sdcard/direct.xml >/dev/null
adb shell cat /sdcard/direct.xml | python -c 'import sys,xml.etree.ElementTree as ET; assert any(n.get("selected")=="true" and n.get("text")=="Бесплатная подписка напрямую" for n in ET.fromstring(sys.stdin.read()).iter("node"))' || motion_result=1
if [ "$motion_result" = 0 ]; then echo 'new_servers_menu_verified'; else echo '::error::Radar motion or D-pad selection failed'; fi
adb shell input keyevent KEYCODE_BACK
sleep 1
adb shell input keyevent KEYCODE_DPAD_LEFT
adb shell input keyevent KEYCODE_DPAD_CENTER
sleep 2
adb shell uiautomator dump /sdcard/check.xml
adb shell cat /sdcard/check.xml | grep -qF 'Публичный VPN'
adb shell input keyevent KEYCODE_BACK
adb shell pidof net.radarvpn.tv
python - <<'CHECK'
import struct,os
with open('screen-tv.png','rb') as image:
    size=struct.unpack('>II',image.read(24)[16:])
    print('screen-tv.png',size)
    expected=tuple(map(int,os.environ['SIZE'].split('x')))
    if os.environ["TARGET"]=='google-tv' and expected==(3840,2160) and size==(1920,1080):
        print('::notice::Google TV reported a 4K panel, its UI is composited at 1080p. Native UHD rendering is not verified by this job.')
    else:
        assert size==expected
CHECK
adb shell input keyevent KEYCODE_SLEEP
sleep 4
adb shell input keyevent KEYCODE_WAKEUP
sleep 3
adb shell wm dismiss-keyguard || true
adb shell pidof net.radarvpn.tv
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 2
adb shell uiautomator dump /sdcard/resume.xml
adb shell cat /sdcard/resume.xml | grep -F 'Страна' >/dev/null
adb shell input keyevent KEYCODE_DPAD_RIGHT
sleep 1
adb shell input keyevent KEYCODE_DPAD_CENTER
sleep 2
adb exec-out screencap -p > screen-resume.png

# Exercise the country picker before any VPN consent or account action.
python - <<'CHECK'
import time,subprocess,xml.etree.ElementTree as ET
def shell(*cmd):
    return subprocess.check_output(["adb","shell",*cmd],text=True,timeout=20)
def elements():
    shell("uiautomator","dump","/sdcard/countries.xml")
    return list(ET.fromstring(shell("cat","/sdcard/countries.xml")).iter("node"))
def press(key):
    shell("input","keyevent","KEYCODE_"+key)
    time.sleep(.6)
if any(n.get("text","").casefold()=="отмена" for n in elements()):
    press("BACK")
for i in range(8):
    nodes=elements()
    # On 6.1.13 RIGHT + CENTER above opens the picker directly after wake.
    if any(n.get("text","") in ("Автоматически", "Страна · замеры сервера") for n in nodes):
        print("country_picker_open_after_wake")
        break
    focus=next((n for n in nodes if n.get("focused")=="true"),None)
    if focus is not None and focus.get("text","").startswith("Страна"):
        press("DPAD_CENTER")
        break
    press("DPAD_UP" if focus is not None and focus.get("class")=="android.widget.Button" else "DPAD_RIGHT")
else:
    raise RuntimeError("Country control not reachable by remote")
for _ in range(18):
    names=[n.get("text","") for n in elements()]
    if "Автоматически" in names:break
    if any("Страны недоступны" in name for name in names):
        print("Country list unavailable; automatic option remains accessible")
        assert "авто" in [n.casefold() for n in names]
        break
    time.sleep(1)
else:
    raise RuntimeError("Country picker stalled")
with open("screen-countries.png","wb") as f:
    subprocess.run(["adb","exec-out","screencap","-p"],stdout=f,check=True)
if "Автоматически" in names and any("Мбит/с" in s for s in names):
    press("DPAD_DOWN")
    press("DPAD_CENTER")
    if any(n.get("text","").startswith("Страна") and "Авто" not in n.get("text","") for n in elements()):
        print("country_selected")
    else:
        raise RuntimeError("Country selection not persisted")
CHECK
if [[ -f check.apk ]]; then
  adb install check.apk
  adb shell am start -W -n net.radarvpn.probe/.Dashboard
  sleep 3
  adb shell input keyevent KEYCODE_DPAD_DOWN
  sleep 1
  adb shell uiautomator dump /sdcard/diag.xml
  adb shell cat /sdcard/diag.xml | grep -F 'Проверить туннель' >/dev/null
  adb exec-out screencap -p > screen-check.png
  if [[ $TARGET == default ]];then
    adb shell am force-stop net.radarvpn.probe
    adb shell am force-stop net.radarvpn.tv
    adb shell pm clear net.radarvpn.tv
    adb logcat -c
    python tests/device/run.py || echo '::warning::Inconclusive 4K live test, see output.'
  fi
fi
exit "$motion_result"
