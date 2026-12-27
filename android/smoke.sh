#!/usr/bin/env bash
set -euo pipefail
old=build/previous.apk
curl --retry 3 -fsSL https://github.com/timofeyzhuchev-ctrl/radar-vpn/releases/download/v6.0.8/RadarVPN.apk -o "$old"
echo "32a1166041e066083eeeb9bc80e907a43261cacc0492fefb46e6214ee5eee55d  $old" | sha256sum -c -
adb install "$old"
if adb install -r build/RadarVPN.apk >build/upgrade.log 2>&1 && grep -q Success build/upgrade.log; then
  echo "upgrade_success"
else
  cat build/upgrade.log
  grep -Eq "UPDATE_INCOMPATIBLE|signatures do not match" build/upgrade.log
  echo "::warning::Previous preview certificate differs. Testing clean emulator install."
  test "$(adb shell getprop ro.kernel.qemu | tr -d '\r')" = 1
  adb uninstall net.radarvpn.tv
  adb install build/RadarVPN.apk
fi
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 3
adb shell pidof net.radarvpn.tv
adb exec-out screencap -p >build/radar-portrait.png
adb shell dumpsys meminfo net.radarvpn.tv | grep -E 'TOTAL PSS|TOTAL RSS|TOTAL ' || true
adb shell dumpsys cpuinfo | grep net.radarvpn.tv || true
adb shell am force-stop net.radarvpn.tv
adb shell settings put system accelerometer_rotation 0
adb shell settings put system user_rotation 1
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 3
adb shell pidof net.radarvpn.tv
adb exec-out screencap -p > build/radar-landscape.png
adb shell input keyevent KEYCODE_DPAD_RIGHT
adb shell input keyevent KEYCODE_DPAD_LEFT
adb shell input keyevent KEYCODE_DPAD_CENTER
sleep 2
adb shell uiautomator dump /sdcard/radar.xml
adb shell cat /sdcard/radar.xml | grep -F 'Публичный VPN'
adb shell input keyevent KEYCODE_BACK
adb shell pidof net.radarvpn.tv
