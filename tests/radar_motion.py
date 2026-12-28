"""Compare two real TV captures. This verifies motion, not presentation cadence."""
from PIL import Image, ImageChops
import sys

def differences(first, second):
    if first.size != second.size:
        raise ValueError("Resolution changed during animation")
    w, h = first.size
    diff = ImageChops.difference(first.convert("RGB"), second.convert("RGB")).convert("L")

    def count(left, top, right, bottom):
        area = diff.crop((int(w * left), int(h * top), int(w * right), int(h * bottom)))
        return sum(area.histogram()[8:])

    # In the TV layout the radar is in the left panel and controls are on the right.
    moving = count(0.02, 0.14, 0.49, 0.81)
    fixed = count(0.51, 0.28, 0.94, 0.74)
    bar = count(0.03, 0.91, 0.97, 0.98)
    print("changed pixels in radar region", moving, "controls", fixed, "tabs", bar)
    if moving < w // 8:
        raise RuntimeError("No visible radar movement")
    if fixed > w // 5 or bar > w // 5:
        raise RuntimeError("Unexpected changes outside radar")


if __name__ == "__main__":
    with Image.open(sys.argv[1]) as first, Image.open(sys.argv[2]) as second:
        differences(first, second)
