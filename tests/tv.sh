#!/usr/bin/env bash
set -euo pipefail
adb shell pm list features | grep 'android.software.leanback'
adb install -r radar.apk
adb shell settings put system accelerometer_rotation 0
adb shell settings put system user_rotation 0
adb shell wm size 1920x1080
adb shell wm density 320
sleep 3
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 4
adb shell pidof net.radarvpn.tv
adb exec-out screencap -p > screen-tv.png
adb shell input keyevent KEYCODE_DPAD_RIGHT
sleep 1
adb exec-out screencap -p > screen-right.png
adb shell input keyevent KEYCODE_DPAD_LEFT
adb shell input keyevent KEYCODE_DPAD_CENTER
sleep 2
adb shell uiautomator dump /sdcard/check.xml
adb shell cat /sdcard/check.xml | grep -qF 'Публичный VPN'
adb shell input keyevent KEYCODE_BACK
adb shell wm size 3840x2160
adb shell wm density 640
sleep 4
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 2
adb shell pidof net.radarvpn.tv
adb exec-out screencap -p > screen-uhd.png
python - <<'PY'
import struct
for path,expected in (('screen-tv.png',(1920,1080)), ('screen-uhd.png',(3840,2160))):
    with open(path,'rb') as image:
        size=struct.unpack('>II',image.read(24)[16:])
        print(path,size)
        assert size==expected
PY
