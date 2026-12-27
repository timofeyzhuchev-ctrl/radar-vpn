#!/usr/bin/env bash
set -euo pipefail
adb install -r build/RadarVPN.apk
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
