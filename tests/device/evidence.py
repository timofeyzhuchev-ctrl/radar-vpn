"""Small, offline-testable checks for measurements on the disposable Android emulator."""
import re
import time


def video_summary(events):
    # A player clock advancing or a YouTube HTTP 204 is not a decoded frame.
    match = re.search(
        r"result_done_(\d+)x(\d+)_continuous4k_(\d+)_stalls_(\d+)_drops_(\d+)_frames_(\d+)\b",
        events,
    )
    if not match:
        return "video_unconfirmed reason=no_completed_sample"
    width, height, continuous, stalls, dropped, frames = map(int, match.groups())
    if not width or not height or not frames or dropped >= frames:
        return "video_unconfirmed reason=no_decoded_frames"
    if width >= 3840 and height >= 2160 and continuous >= 30:
        kind = "uhd_interval_observed"
    else:
        kind = "uhd_unconfirmed"
    return (f"{kind} peak={width}x{height} continuous_4k_s={continuous} "
            f"stalls={stalls} dropped={dropped} frames={frames}")


def confirm_recovery(started, events, probe, clock=time.monotonic):
    # The timer includes ADB, poll delays and all independent checks. This is
    # an upper bound, separate from the service's own connection duration.
    if "waiting_network" not in events:
        return None
    fresh = events.rsplit("waiting_network", 1)[1]
    if "stopped:" in fresh:
        raise RuntimeError("Tunnel stopped after network loss")
    active = re.findall(r"\bactive connect_ms=(\d+)\b", fresh)
    if not active:
        return None
    probe(False)
    return (f"reconnect_verified service_ms={active[-1]} "
            f"external_check_upper_ms={int(1000 * (clock() - started))}")
