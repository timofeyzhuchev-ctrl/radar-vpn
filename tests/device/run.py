from network_check import probe, ui, shell, click, time, re

probe(True)
shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
time.sleep(1)
shell("input", "keyevent", "KEYCODE_DPAD_CENTER")
for _ in range(2):
    time.sleep(2)
    button = ui().find(".//*[@resource-id='android:id/button1']")
    if button is not None and button.get("package") in (
        "net.radarvpn.tv",
        "com.android.vpndialogs",
        "android",
    ):
        print("confirm", button.get("package"), flush=True)
        click(button)
for _ in range(60):
    time.sleep(3)
    events = shell("logcat", "-d", "-s", "RadarTest:I")
    if "active" in events:
        print(events, flush=True)
        if "connect_ms" in events:
            print(
                "verified_timing", re.findall(r"connect_ms=\d+", events)[-1], flush=True
            )
        probe(False)
        break
    if "stopped:" in events:
        print(events, flush=True)
        raise RuntimeError("Device rejected candidates")
else:
    print(events, flush=True)
    raise RuntimeError("No active VPN confirmed")

# The player stays visible. A 204 response alone never counts as video playback.
shell("am", "start", "-W", "-n", "net.radarvpn.probe/.Playback")
for _ in range(62):
    time.sleep(2)
    result = shell("logcat", "-d", "-s", "RadarPlayback:I")
    if "result_" in result:
        print(result, flush=True)
        break
else:
    print("video_timeout", flush=True)
shell("am", "force-stop", "net.radarvpn.probe")

# Toggle connectivity only on the disposable GitHub Actions emulator.
if shell("getprop", "ro.kernel.qemu") != "1":
    raise RuntimeError("Network interruption requires emulator")
try:
    shell("svc", "wifi", "disable")
    shell("svc", "data", "disable")
    for _ in range(35):
        time.sleep(2)
        events = shell("logcat", "-d", "-s", "RadarTest:I")
        if "waiting_network" in events:
            print("network_loss_detected", flush=True)
            break
    else:
        raise RuntimeError("Could not confirm network loss")
finally:
    shell("svc", "wifi", "enable")
    shell("svc", "data", "enable")

for _ in range(36):
    time.sleep(3)
    events = shell("logcat", "-d", "-s", "RadarTest:I").split("waiting_network")[-1]
    if "active" in events:
        print("recovery_timings", re.findall(r"connect_ms=\d+", events), flush=True)
        shell("logcat", "-c")
        if "connect_ms" in events:
            print(
                "verified_timing", re.findall(r"connect_ms=\d+", events)[-1], flush=True
            )
        probe(False)
        print("reconnect_verified", flush=True)
        break
    if "stopped:" in events:
        print(events, flush=True)
        raise RuntimeError("Tunnel recovery failed")
else:
    raise RuntimeError("No tunnel after network loss")
