#!/usr/bin/env python3
"""
furnace_monitor.py — Samples furnace power LEDs every 30s via go2rtc snapshot.

Writes actual power draw to FURNACE_POWER_FILE so boiler_control.py can
retroactively correct its duty-based peak estimates with real measurements.

Run as a systemd service — see furnace-monitor.service.

LED positions (in -90° rotated TAPO C200 frame, recalibrated 2026-12-26 after
the camera was bumped ~48 px; original 2026-11-14 positions in parentheses):
  9 kW:    (572, 1147)   (524, 1149)
  4.5 kW:  (597, 1157)   (549, 1159)
  2.25 kW: (619, 1168)   (571, 1170)

Calibration thresholds (R channel, 6-pixel radius sample):
  ON:  R ≈ 213  |  OFF: R ≈ 84–92  |  Threshold: 150

Auto-alignment: the camera is screwed to the staircase and gets bumped. Every
ALIGN_EVERY_SECS the monitor searches ±ALIGN_SEARCH_PX around the current
offset for the three-LED pattern (fixed spacing). With the basement light on,
unlit LEDs show as small dark dots on the blue panel; a lit LED is a saturated
blob. A candidate offset needs two dark dots plus at most one lit LED. The
offset (relative to LEDS below) is stored in FURNACE_POWER_FILE as led_offset
and only changes when the match is strong (light on); in the dark the panel is
invisible and the last offset is kept — nobody bumps it with the light off.
Tested on 2026-12-26 frames: true position scores ~25, best false match ~7–17.

LED alert: if the pattern can't be found ALIGN_FAIL_ALERT_COUNT searches in a
row while the light is on (frame median luma > LIGHT_ON_MIN_LUMA; measured 92
light on vs 6 light off), led_alert is set in FURNACE_POWER_FILE. boiler_control
forwards it with its server heartbeat, and the server watchdog emails it.
"""

import io
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import requests
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image

from config import FURNACE_POWER_FILE

GO2RTC_URL   = "http://localhost:1984/api/frame.jpeg?src=furnace"
LOG_FILE     = "/home/boiler/boiler/furnace_monitor.log"
SAMPLE_SECS  = 30
LED_RADIUS   = 6
ON_THRESHOLD = 150
# Roll each quarter over ~1 min early. boiler_control reads this file at the top
# of the quarter (cron :00/:15/:30/:45) and takes the just-completed quarter from
# prev_quarter_*. Without the lookahead the rollover (which fires on the first
# sample of the new quarter) lands a few seconds *after* that read, so prev_*
# still holds the quarter-before-last — a 30 min lag. The lookahead must exceed
# one sample interval so a sample always crosses the boundary before :00; the
# resulting ~1 min window drift is immaterial for quarter averages / peak tracking.
QUARTER_LOOKAHEAD_SECS = 60

# (label, center_x, center_y, kW) — ordered highest to lowest so the first
# lit LED found wins (boiler steps: only one element active at a time).
LEDS = [
    ("9kW",    572, 1147, 9.0),
    ("4.5kW",  597, 1157, 4.5),
    ("2.25kW", 619, 1168, 2.25),
]

# ── Auto-alignment ───────────────────────────────────────────────────────────
ALIGN_EVERY_SECS = 300
ALIGN_SEARCH_PX  = 60   # search ± this many px around the current offset
ALIGN_MIN_SCORE  = 15   # weakest dark dot must be this much darker than its surroundings
ALIGN_MARGIN     = 5    # new offset must beat the current one by this much (no jitter)
LIT_MIN_LUMA     = 170  # a lit LED's core is saturated (pink-white), not just red
LIGHT_ON_MIN_LUMA      = 40  # frame median luma: basement light on ≈ 92, off ≈ 6
ALIGN_FAIL_ALERT_COUNT = 3   # consecutive lit-scene search failures before alerting (~15 min)

# Dot detector geometry: a 3x3-ish core vs. a ring split into 8 sectors. A dark
# dot must be darker than *every* sector, which rejects edges and lines (an edge
# is only darker than the sectors on one side).
DOT_R = 6
_yy, _xx = np.mgrid[-DOT_R:DOT_R + 1, -DOT_R:DOT_R + 1]
_dist, _ang = np.hypot(_xx, _yy), np.arctan2(_yy, _xx)
CORE  = _dist <= 1.5
_RING = (_dist >= 3.5) & (_dist <= DOT_R)
SECTORS = [_RING & (_ang >= a) & (_ang < a + np.pi / 4)
           for a in np.linspace(-np.pi, np.pi, 9)[:-1]]

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M",
)


def grab_frame() -> Image.Image:
    r = requests.get(GO2RTC_URL, timeout=10)
    r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).rotate(90, expand=True)


def read_power_kw(img: Image.Image, offset: tuple[int, int] = (0, 0)) -> float:
    ox, oy = offset
    for _label, cx, cy, kw in LEDS:
        cx, cy = cx + ox, cy + oy
        region  = img.crop((cx - LED_RADIUS, cy - LED_RADIUS, cx + LED_RADIUS, cy + LED_RADIUS))
        pixels  = list(region.getdata())
        avg_r   = sum(p[0] for p in pixels) / len(pixels)
        if avg_r > ON_THRESHOLD:
            return kw
    return 0.0


def _dot_maps(img: Image.Image, x0: int, y0: int, x1: int, y1: int):
    """Dot evidence for every candidate LED centre in [x0,x1) x [y0,y1).

    Returns (dark, lit): dark = how much darker the core is than the *darkest*
    ring sector, so it is only high for an isolated dark spot (not an edge);
    lit = bool, saturated red core.
    """
    a = np.asarray(img.crop((x0 - DOT_R, y0 - DOT_R, x1 + DOT_R, y1 + DOT_R)).convert("RGB"),
                   dtype=np.float32)
    win_l = sliding_window_view(a.mean(axis=2), (2 * DOT_R + 1, 2 * DOT_R + 1))
    win_r = sliding_window_view(a[..., 0], (2 * DOT_R + 1, 2 * DOT_R + 1))
    core_l = win_l[..., CORE].mean(axis=-1)
    ring_min = np.min([win_l[..., m].mean(axis=-1) for m in SECTORS], axis=0)
    dark = ring_min - core_l
    lit = (win_r[..., CORE].mean(axis=-1) > ON_THRESHOLD) & (core_l > LIT_MIN_LUMA)
    return dark, lit


def pattern_scores(img: Image.Image, offset: tuple[int, int]) -> np.ndarray:
    """Score every offset within ±ALIGN_SEARCH_PX of `offset`.

    Returns a (2S+1, 2S+1) array indexed [dy+S, dx+S] (relative to `offset`):
    the contrast of the weakest unlit dot, or -inf if >1 LED would be lit.
    """
    S = ALIGN_SEARCH_PX
    ox, oy = offset
    xs = [cx + ox for _, cx, _, _ in LEDS]
    ys = [cy + oy for _, _, cy, _ in LEDS]
    x0, y0 = min(xs) - S, min(ys) - S
    dark, lit = _dot_maps(img, x0, y0, max(xs) + S + 1, max(ys) + S + 1)
    d = np.stack([dark[y - S - y0:y + S + 1 - y0, x - S - x0:x + S + 1 - x0] for x, y in zip(xs, ys)])
    l = np.stack([lit [y - S - y0:y + S + 1 - y0, x - S - x0:x + S + 1 - x0] for x, y in zip(xs, ys)])
    score = np.where(l, np.inf, d).min(axis=0)   # lit LEDs don't count against the score
    score[l.sum(axis=0) > 1] = -np.inf           # only one element is ever on
    return score


def align(img: Image.Image, offset: tuple[int, int]) -> tuple[tuple[int, int], float, float]:
    """Return (best_offset, best_score, current_score). best_offset == offset
    unless a clearly better, strong-enough match was found."""
    S = ALIGN_SEARCH_PX
    score = pattern_scores(img, offset)
    cur = float(score[S, S])
    iy, ix = np.unravel_index(np.argmax(score), score.shape)
    best = float(score[iy, ix])
    if best >= ALIGN_MIN_SCORE and best > cur + ALIGN_MARGIN:
        return (offset[0] + int(ix) - S, offset[1] + int(iy) - S), best, cur
    return offset, best, cur


def scene_luma(img: Image.Image) -> float:
    """Median brightness of the frame — tells whether the basement light is on."""
    return float(np.median(np.asarray(img.convert("L").reduce(4))))


def update_led_alert(state: dict, now: datetime, light_on: bool, score: float) -> None:
    """Track consecutive failed searches in a lit scene; set/clear state["led_alert"].
    In the dark the panel is invisible, so a dark search says nothing either way."""
    if not light_on:
        return
    if score >= ALIGN_MIN_SCORE:
        if state.get("led_alert"):
            logging.warning("LED pattern found again — alert cleared")
        state["align_fail_count"] = 0
        state.pop("align_fail_since", None)
        state.pop("led_alert", None)
        return
    state["align_fail_count"] = state.get("align_fail_count", 0) + 1
    state.setdefault("align_fail_since", now.strftime("%Y-%m-%d %H:%M"))
    if state["align_fail_count"] >= ALIGN_FAIL_ALERT_COUNT and not state.get("led_alert"):
        state["led_alert"] = (
            "Furnace camera: LED pattern not found with the basement light on "
            f"(since {state['align_fail_since']}). Camera moved or blocked? "
            "Power readings are unreliable until fixed."
        )
        logging.warning(state["led_alert"])


def quarter_key(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:") + f"{(dt.minute // 15) * 15:02d}"


def load_state() -> dict:
    try:
        return json.loads(Path(FURNACE_POWER_FILE).read_text())
    except Exception:
        return {}


def save_state(state: dict) -> None:
    Path(FURNACE_POWER_FILE).parent.mkdir(parents=True, exist_ok=True)
    Path(FURNACE_POWER_FILE).write_text(json.dumps(state, indent=2))


def main() -> None:
    logging.info("furnace_monitor starting")
    last_align = float("-inf")  # align on the first sample
    while True:
        try:
            now    = datetime.now()
            img    = grab_frame()
            state  = load_state()
            offset = tuple(state.get("led_offset", (0, 0)))

            if time.monotonic() - last_align >= ALIGN_EVERY_SECS:
                last_align = time.monotonic()
                try:
                    new_offset, best, cur = align(img, offset)
                    light_on = scene_luma(img) > LIGHT_ON_MIN_LUMA
                    update_led_alert(state, now, light_on, best)
                    if new_offset != offset:
                        logging.warning(
                            f"LED offset {offset} -> {new_offset} "
                            f"(pattern score {best:.0f}, was {cur:.0f}) — camera moved?"
                        )
                        offset = new_offset
                        state["led_offset"]      = list(offset)
                        state["led_offset_time"] = now.isoformat()
                except Exception as e:
                    logging.warning(f"Alignment failed: {e}")

            power_kw = read_power_kw(img, offset)
            qkey     = quarter_key(now + timedelta(seconds=QUARTER_LOOKAHEAD_SECS))

            if state.get("current_quarter_key") != qkey:
                # Archive completed quarter before resetting
                if state.get("current_quarter_key"):
                    state["prev_quarter_key"]    = state["current_quarter_key"]
                    state["prev_quarter_avg_kw"] = state.get("current_quarter_avg_kw", 0.0)
                state["current_quarter_key"]     = qkey
                state["current_quarter_samples"] = []

            state["current_quarter_samples"].append(power_kw)
            samples                        = state["current_quarter_samples"]
            state["current_quarter_avg_kw"] = sum(samples) / len(samples)
            state["current_kw"]            = power_kw
            state["current_time"]          = now.isoformat()

            save_state(state)
            logging.info(
                f"{power_kw:.2f} kW  "
                f"(quarter avg {state['current_quarter_avg_kw']:.2f} kW, {len(samples)} samples)"
            )

        except Exception as e:
            logging.warning(f"Sample failed: {e}")

        time.sleep(SAMPLE_SECS)


if __name__ == "__main__":
    main()
