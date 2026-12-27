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
adb shell wm size
adb shell pm list features | grep 'android.software.leanback'
adb install -r radar.apk
adb shell settings put system accelerometer_rotation 0
adb shell settings put system user_rotation 0
adb shell wm size "$SIZE"
adb shell wm density "$density"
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
adb shell pidof net.radarvpn.tv
python - <<'CHECK'
import struct,os
with open('screen-tv.png','rb') as image:
    size=struct.unpack('>II',image.read(24)[16:])
    print('screen-tv.png',size)
    assert size==tuple(map(int,os.environ['SIZE'].split('x')))
CHECK
