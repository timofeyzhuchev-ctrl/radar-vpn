"""After recovery, change default transport on the disposable phone emulator."""
import time
from evidence import measure_switch, verified_transport
from network_check import probe, shell


def read():
    return shell("logcat", "-d", "-s", "RadarTest:I")


def change(action):
    # Remove the previous confirmation before triggering the next transition.
    shell("logcat", "-c")
    shell("svc", "wifi", action)


if __name__ == "__main__":
    if shell("getprop", "ro.kernel.qemu") != "1":
        raise RuntimeError("Disposable emulator required")
    try:
        # Mobile data may return first after the preceding total blackout.
        for _ in range(30):
            if verified_transport(read()) == "wifi":
                break
            time.sleep(.5)
        print(measure_switch("wifi", "cellular", lambda: change("disable"), read, probe), flush=True)
        print(measure_switch("cellular", "wifi", lambda: change("enable"), read, probe), flush=True)
    finally:
        shell("svc", "wifi", "enable")
