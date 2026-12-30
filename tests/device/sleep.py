"""Android TV emulator only. No trial commands or exported device state."""
import re
import time
from network_check import probe, ui, shell, click


def memory():
    output = shell("dumpsys", "meminfo", "net.radarvpn.tv")
    match = re.search(r"TOTAL(?: PSS:)?\s+(\d+)", output)
    if match:
        print("pss_kib", int(match[1]), flush=True)


def wait_power(expected):
    for _ in range(18):
        state = re.search(r"mWakefulness=(\w+)", shell("dumpsys", "power"))
        if state and state[1] == expected:
            print("power", expected, flush=True)
            return
        time.sleep(1)
    raise RuntimeError("Power transition unconfirmed")


def run():
    assert shell("getprop", "ro.kernel.qemu") == "1"
    assert "android.software.leanback" in shell("pm", "list", "features")
    probe(True)
    shell("logcat", "-c")
    shell("am", "start", "-W", "-n", "net.radarvpn.tv/.Main")
    time.sleep(4)
    button = ui().find(".//*[@content-desc='Найти и подключить']")
    assert button is not None
    click(button)
    time.sleep(2)
    for _ in range(4):
        ok = ui().find(".//*[@resource-id='android:id/button1']")
        if ok is not None and ok.get("package") in (
            "net.radarvpn.tv", "com.android.vpndialogs", "android"
        ):
            click(ok)
        time.sleep(1)
    for _ in range(50):
        events = shell("logcat", "-d", "-s", "RadarTest:I")
        if "active connect_ms=" in events:
            break
        if "stopped:" in events:
            raise RuntimeError("Public candidates unavailable")
        time.sleep(2)
    else:
        raise RuntimeError("Connection not established in time")
    probe(False)
    memory()
    shell("input", "keyevent", "KEYCODE_HOME")
    time.sleep(3)
    pid = shell("pidof", "net.radarvpn.tv")
    try:
        shell("input", "keyevent", "KEYCODE_SLEEP")
        wait_power("Asleep")
        time.sleep(30)
    finally:
        shell("input", "keyevent", "KEYCODE_WAKEUP")
    wait_power("Awake")
    shell("wm", "dismiss-keyguard")
    # No relaunch or user action on the VPN itself after wake.
    start = time.monotonic()
    for attempt in range(3):
        try:
            probe(False)
            break
        except RuntimeError:
            if attempt == 2:
                raise
            time.sleep(5)
    print("wake_probe_ms", round((time.monotonic()-start)*1000),
          "same_process", pid == shell("pidof", "net.radarvpn.tv"))
    memory()
    print("tv_background_tunnel_verified_after_sleep")


if __name__ == "__main__":
    run()
