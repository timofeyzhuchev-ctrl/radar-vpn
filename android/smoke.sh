#!/usr/bin/env bash
set -euo pipefail
javac -d /tmp/score android/Ranking.java tests/RankingTest.java
java -cp /tmp/score net.radarvpn.tv.RankingTest
old=build/previous.apk
curl --retry 3 -fsSL https://github.com/timofeyzhuchev-ctrl/radar-vpn/releases/download/v7.1.17/RadarVPN.apk?download=1 -o "$old"
echo "ef24a69aa61950f1ebbbb02c56b8fa07943435f5f1cefdfd089ee713e7014a09  $old" | sha256sum -c -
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
adb shell dumpsys gfxinfo net.radarvpn.tv reset >/dev/null
sleep 5
adb shell dumpsys gfxinfo net.radarvpn.tv | grep -E 'Total frames rendered|Janky frames|percentile' | head -10 || true
adb shell dumpsys gfxinfo net.radarvpn.tv framestats | python -c '
import sys,statistics
values=[]
for line in sys.stdin:
    row=line.strip().split(",")
    if row[0]=="Flags": headers=row
    elif row[0]=="0" and "headers" in globals():
        fields=dict(zip(headers,row))
        if fields.get("IntendedVsync","").isdigit():
            values.append(int(fields["IntendedVsync"]))
delta=[(b-a)/1e6 for a,b in zip(values,values[1:]) if b>a]
if len(delta)>10:
    print("vsync intervals",len(delta),"median_ms",round(statistics.median(delta),2),"p95_ms",round(sorted(delta)[int(len(delta)*0.95)],2),"over_25ms",sum(d>25 for d in delta))
else: print("insufficient vsync samples")'
adb exec-out screencap -p >build/radar-portrait.png
python tests/device/screens.py
adb shell dumpsys meminfo net.radarvpn.tv | grep -E 'TOTAL PSS|TOTAL RSS|TOTAL ' || true
adb shell dumpsys cpuinfo | grep net.radarvpn.tv || true
adb shell am force-stop net.radarvpn.tv
adb shell settings put system accelerometer_rotation 0
adb shell settings put system user_rotation 1
adb shell am start -W -n net.radarvpn.tv/.Main
sleep 3
adb shell pidof net.radarvpn.tv
adb exec-out screencap -p > build/radar-landscape.png
focus(){
  adb shell uiautomator dump /sdcard/focus.xml >/dev/null
  adb shell cat /sdcard/focus.xml | python -c 'import xml.etree.ElementTree as ET,sys; print("focus",[(x.get("text"),x.get("content-desc"),x.get("bounds")) for x in ET.fromstring(sys.stdin.read()).iter("node") if x.get("focused")=="true"])'
}
focus
# When the emulator starts in touch mode Android consumes a directional key for focus.
adb shell input keyevent KEYCODE_DPAD_RIGHT
focus
adb shell input keyevent KEYCODE_DPAD_LEFT
focus
adb shell cat /sdcard/focus.xml | python -c 'import xml.etree.ElementTree as ET,sys; assert any(x.get("content-desc")=="Найти и подключить" and x.get("focused")=="true" for x in ET.fromstring(sys.stdin.read()).iter("node"))'
adb shell input keyevent KEYCODE_DPAD_CENTER
sleep 2
adb shell uiautomator dump /sdcard/radar.xml
adb shell cat /sdcard/radar.xml | python -c 'import xml.etree.ElementTree as ET,sys; labels=[x.get("text") for x in ET.fromstring(sys.stdin.read()).iter("node")]; print(labels);assert "Публичный VPN" in labels' 
adb shell input keyevent KEYCODE_BACK
adb shell pidof net.radarvpn.tv
