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
# The first key event on a touch AVD may enter focus mode without clicking.
python - <<'PYTEST'
import os, subprocess, time, re
from xml.etree import ElementTree as ET
def shell(*args):
    return subprocess.check_output(["adb","shell",*args],text=True,timeout=30)
def ui():
    shell("uiautomator","dump","/sdcard/view.xml")
    return ET.fromstring(shell("cat","/sdcard/view.xml"))
def click(n):
    a,b,c,d=map(int,re.findall(r"\d+",n.get("bounds")))
    shell("input","tap",str((a+c)//2),str((b+d)//2))
def probe(before):
    shell("am","start","-W","-n","net.radarvpn.probe/.Probe","--ez","before",str(before).lower())
    for _ in range(45):
        time.sleep(1)
        result=shell("logcat","-d","-s","RadarProbe:I")
        if "failed_" in result:raise RuntimeError("network probe failed")
        if ("baseline_ok" if before else "tun_dns_ip_youtube_ok") in result:
            print("network_probe_ok",before,flush=True)
            return
    raise RuntimeError("No network result")
probe(True)
shell("am","start","-W","-n","net.radarvpn.tv/.Main")
time.sleep(4)
screen=ui()
if os.environ.get("VIDEO_MODE", "true").lower() == "true":
    def find(root, condition):
        return next((n for n in root.iter("node") if condition(n.get("text",""))), None)
    settings=find(screen,lambda t:t=="Настройки")
    if settings is not None:
        click(settings)
        time.sleep(1)
        screen=ui()
    control=find(screen,lambda t:t.startswith("Режим"))
    for _ in range(4):
        if control is not None: break
        if any(n.get("package")=="net.radarvpn.tv" for n in screen.iter("node")):
            shell("input","keyevent","KEYCODE_DPAD_RIGHT")
            shell("input","keyevent","KEYCODE_DPAD_DOWN")
        else:
            shell("am","start","-W","-n","net.radarvpn.tv/.Main")
        time.sleep(2)
        screen=ui()
        control=find(screen,lambda t:t.startswith("Режим"))
    if control is None:raise RuntimeError("No mode selector")
    click(control)
    time.sleep(1)
    video=find(ui(),lambda t:t=="Видео 4K")
    if video is None:raise RuntimeError("Missing video mode")
    click(video)
    time.sleep(1)
    screen=ui()
    if find(screen,lambda t:t.startswith("Режим") and "Видео 4K" in t) is None:
        raise RuntimeError("Video mode was not selected")
    print("strict_video_mode_selected",flush=True)
radar=screen.find(".//*[@content-desc='Найти и подключить']")
if radar is None: raise RuntimeError("Missing radar control")
click(radar)
for expected in ("net.radarvpn.tv","com.android.vpndialogs"):
    for _ in range(5):
        time.sleep(2)
        screen=ui()
        button=next((el for el in screen.iter("node") if el.get("package")==expected and el.get("resource-id")=="android:id/button1" and el.get("enabled")=="true"),None)
        if button is not None:
            print("confirm",expected,flush=True)
            click(button)
            break
    else:
        print("dialog not found",expected,sorted({el.get("package","") for el in screen.iter("node")}),flush=True)
        if expected=="net.radarvpn.tv":raise RuntimeError("Missing public VPN disclosure")
for _ in range(48):
    time.sleep(3)
    events=shell("logcat","-d","-s","RadarTest:I")
    if "active connect_ms=" in events:
        print("connected_ms",re.findall(r"active connect_ms=(\d+)",events)[-1],flush=True)
        break
    if "stopped:" in events:
        if "4K" in events.split("stopped:")[-1]:
            raise RuntimeError("Video mode rejected throughput or speed variation")
        raise RuntimeError("VPN stopped before playback")
else:raise RuntimeError("VPN timeout")
probe(False)
shell("am","start","-W","-n","net.radarvpn.probe/.Playback")
for _ in range(64):
    time.sleep(2)
    result=shell("logcat","-d","-s","RadarPlayback:I")
    if "result_" in result:
        print(result,flush=True)
        if "result_done_" not in result:raise RuntimeError("No sustained video")
        match=re.search(r"result_done_(\d+)x(\d+)_continuous4k_(\d+).*_frames_(\d+)",result)
        if not match or int(match[1])<3840 or int(match[2])<2160 or int(match[3])<30 or int(match[4])<1:raise RuntimeError("No confirmed 4K playback")
        break
else:raise RuntimeError("Video timeout")
PYTEST
