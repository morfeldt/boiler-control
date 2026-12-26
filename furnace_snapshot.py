#!/usr/bin/env python3
"""
furnace_snapshot.py — Debug helper for furnace_monitor.py LED reading.

Grabs one frame exactly as furnace_monitor does (go2rtc + 90° rotation), draws
the sampled LED regions on it, and prints the average RGB of each region.

  green box = read as ON (R > ON_THRESHOLD), red box = read as OFF

Boxes are drawn where the monitor currently samples: LEDS + the led_offset
stored in the furnace state file. It also runs the auto-alignment search on
this frame and prints what it would do (it does not change the stored offset).

Outputs (default dir: /tmp):
  furnace_snapshot_full.jpg  — whole rotated frame with annotations
  furnace_snapshot_zoom.jpg  — 8x zoom around the LED cluster

Usage:  python3 furnace_snapshot.py [output_dir]
"""

import sys
from pathlib import Path

from PIL import Image, ImageDraw

from furnace_monitor import (LEDS, LED_RADIUS, ON_THRESHOLD, ALIGN_MIN_SCORE,
                             LIGHT_ON_MIN_LUMA, align, grab_frame, load_state,
                             scene_luma)

ZOOM     = 8
ZOOM_PAD = 60  # pixels of context around the LED cluster (pre-zoom)


def region_rgb(img: Image.Image, cx: int, cy: int) -> tuple[float, float, float]:
    region = img.crop((cx - LED_RADIUS, cy - LED_RADIUS, cx + LED_RADIUS, cy + LED_RADIUS))
    px = list(region.convert("RGB").getdata())
    n = len(px)
    return tuple(sum(p[i] for p in px) / n for i in range(3))


def main() -> None:
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp")
    out_dir.mkdir(parents=True, exist_ok=True)

    img = grab_frame().convert("RGB")
    print(f"Frame size (rotated): {img.size}")

    luma = scene_luma(img)
    print(f"Scene brightness {luma:.0f} -> light {'ON' if luma > LIGHT_ON_MIN_LUMA else 'off'}"
          f" (threshold {LIGHT_ON_MIN_LUMA})")
    state  = load_state()
    offset = tuple(state.get("led_offset", (0, 0)))
    print(f"Stored LED offset: {offset}")
    if state.get("led_alert"):
        print(f"Active LED alert: {state['led_alert']}")
    new_offset, best, cur = align(img, offset)
    print(f"Alignment search: score here {cur:.0f}, best {best:.0f} (min {ALIGN_MIN_SCORE})"
          + (f" -> would move to {new_offset}" if new_offset != offset else " -> keep offset"))

    leds = [(label, cx + offset[0], cy + offset[1], kw) for label, cx, cy, kw in LEDS]
    readings = []
    for label, cx, cy, kw in leds:
        r, g, b = region_rgb(img, cx, cy)
        on = r > ON_THRESHOLD
        readings.append((label, cx, cy, on))
        print(f"  {label:>7} @ ({cx},{cy}):  R={r:6.1f}  G={g:6.1f}  B={b:6.1f}  -> {'ON' if on else 'off'}")
    print(f"  threshold R > {ON_THRESHOLD}")
    if all(abs(r - g) < 10 and abs(r - b) < 10 for r, g, b in
           (region_rgb(img, cx, cy) for _, cx, cy, _ in leds)):
        print("  NOTE: R≈G≈B in all regions — camera may be in night/IR (greyscale) mode.")

    # Full frame
    full = img.copy()
    d = ImageDraw.Draw(full)
    for label, cx, cy, on in readings:
        col = (0, 255, 0) if on else (255, 0, 0)
        d.rectangle((cx - LED_RADIUS, cy - LED_RADIUS, cx + LED_RADIUS, cy + LED_RADIUS), outline=col, width=2)
        d.ellipse((cx - 30, cy - 30, cx + 30, cy + 30), outline=(255, 255, 0), width=3)
    full_path = out_dir / "furnace_snapshot_full.jpg"
    full.save(full_path, quality=90)

    # Zoomed crop around the cluster (drawn after scaling so boxes stay crisp)
    xs = [cx for _, cx, _, _ in readings]
    ys = [cy for _, _, cy, _ in readings]
    x0, y0 = max(min(xs) - ZOOM_PAD, 0), max(min(ys) - ZOOM_PAD, 0)
    x1, y1 = min(max(xs) + ZOOM_PAD, img.width), min(max(ys) + ZOOM_PAD, img.height)
    zoom = img.crop((x0, y0, x1, y1)).resize(((x1 - x0) * ZOOM, (y1 - y0) * ZOOM), Image.NEAREST)
    dz = ImageDraw.Draw(zoom)
    for label, cx, cy, on in readings:
        col = (0, 255, 0) if on else (255, 0, 0)
        zx, zy = (cx - x0) * ZOOM, (cy - y0) * ZOOM
        rz = LED_RADIUS * ZOOM
        dz.rectangle((zx - rz, zy - rz, zx + rz, zy + rz), outline=col, width=3)
        dz.text((zx + rz + 6, zy - 6), label, fill=col)
    zoom_path = out_dir / "furnace_snapshot_zoom.jpg"
    zoom.save(zoom_path, quality=90)

    print(f"Saved {full_path}\nSaved {zoom_path}")


if __name__ == "__main__":
    main()
