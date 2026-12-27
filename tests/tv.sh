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
