"""Static image plate template with smooth deterministic Ken Burns motion (plate.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from ._base import ensure_nonblack_bg, frame_phase, parse_palette


def render_ken_burns_image(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
    *,
    plate_image: Image.Image | None = None,
) -> np.ndarray:
    """Apply smooth Ken Burns pan/zoom to a workspace-verified image plate."""
    cols = parse_palette(params)
    phase = frame_phase(frame_idx, shot_len)
    if plate_image is None:
        # Synthetic deterministic placeholder card if invoked in isolation without disk plate
        c0 = ensure_nonblack_bg(cols[0], 36)
        c1 = cols[2]
        yy = np.linspace(0.0, 1.0, 270, dtype=np.float32)[:, None, None]
        xx = np.linspace(0.0, 1.0, 480, dtype=np.float32)[None, :, None]
        pat = np.array(c0, dtype=np.float32) * (1.0 - yy) + np.array(c1, dtype=np.float32) * (
            yy * 0.6 + xx * 0.4
        )
        plate = Image.fromarray(np.clip(pat, 0, 255).astype(np.uint8), mode="RGB")
    else:
        plate = plate_image if plate_image.mode == "RGB" else plate_image.convert("RGB")

    pw, ph = plate.size
    # Compute cover-fit crop region inside source image, then zoom/pan smoothly
    target_ar = width / float(height)
    src_ar = pw / float(ph)
    if src_ar >= target_ar:
        base_h = float(ph)
        base_w = base_h * target_ar
    else:
        base_w = float(pw)
        base_h = base_w / target_ar

    cam = params.get("camera") if isinstance(params.get("camera"), dict) else {}
    motion = str(cam.get("motion", "push_in"))
    amount = float(cam.get("amount", 0.055))
    intensity = float(params.get("motion_intensity", 1))
    amt = min(0.5, amount * intensity)
    fps = audio_state.get("fps", 30)
    duration = max(1, shot_len - 1) / fps
    # Bound travel in output pixels. Panning traverses the entire overscan,
    # while a zoom sweeps half the diagonal at its fastest corner.
    span = math.hypot(width, height) / 2
    pan = motion in ("pan_left", "pan_right")
    if pan:
        span = width
    elif motion == "drift":
        span *= math.pi
    # Integrate a trapezoidal velocity profile. Ease to rest at both cuts.
    # A vertical window frame travels at full lateral speed during a pan.
    ramp = min(0.3, 1.25 / duration)
    edge = min(phase, 1 - phase)
    distance = edge**2 / (2 * ramp) if edge < ramp else edge - ramp / 2
    u = distance / (1 - ramp)
    if phase > 0.5:
        u = 1 - u
    cruise = min(2.6, 1.05 + 4 * amt) if pan else 2.0
    amt = min(amt, cruise * duration * (1 - ramp) / span)
    x, y = 0.5, 0.5
    if motion in ("pull_out", "zoom_out"):
        zoom = 1 + amt * (1 - u)
    elif pan:
        zoom = 1 + amt
        x = 1 - u if motion == "pan_left" else u
    elif motion == "drift":
        zoom = 1 + amt
        x = 0.5 + 0.4 * math.sin(math.pi * u)
        y = 0.5 + 0.4 * math.cos(math.pi * u)
    elif motion == "static":
        zoom = 1
    else:  # push_in (zoom_in)
        zoom = 1 + amt * u

    crop_w, crop_h = min(pw, base_w / zoom), min(ph, base_h / zoom)
    # Do not include the unused margins of a mismatched source in the pan.
    x0 = (pw - base_w) / 2 + (base_w - crop_w) * x
    y0 = (ph - base_h) / 2 + (base_h - crop_h) * y
    # crop() rounds source coordinates to integers. Keep fractional bounds
    # throughout the separable bicubic reconstruction, including downsampling.
    img = plate.resize(
        (width, height),
        Image.Resampling.BICUBIC,
        box=(x0, y0, min(pw, x0 + crop_w), min(ph, y0 + crop_h)),
    )
    if motion != "static" and amt:
        # Low-pass subpixel texture; retain the broader contour of the artwork.
        blur = min(1.25, min(width, height) / 560)
        img = img.filter(ImageFilter.GaussianBlur((blur * (1.4 if pan else 1), blur)))
    density = float(params.get("density", 0.35))
    if density > 0:
        # Roll off hot highlights and mix a little neutral light into deep
        # reds before 4:2:0 chroma subsampling. Preserve cooler hues.
        strength = min(1, density / 0.35)

        def tone(c):
            # Retain midtone separation through the optical low-pass filter.
            c += 0.15 * strength * min(48, max(0, c - 48))
            if c <= 106:
                return max(12, c)
            return 106 + (c - 106) / (1 + (c - 106) * 0.013 * strength)

        img = img.point(tone)
        red, green, blue = img.split()
        neutral = red.point(lambda r: 0.44 * r + 4)
        img = Image.merge(
            "RGB", (red, ImageChops.lighter(green, neutral), ImageChops.lighter(blue, neutral))
        )
        draw = ImageDraw.Draw(img, "RGBA")
        rng = np.random.default_rng(int(params.get("seed", 0)))
        t = frame_idx / audio_state.get("fps", 30) * intensity * float(params.get("speed", 1))
        unit = min(width, height)
        for i, (a, b, depth) in enumerate(rng.random((round(320 * density), 3))):
            if i < 128:
                px = ((a + 0.016 * math.sin(t * 0.61 + i)) % 1) * width
                py = ((b - t * (0.015 + depth * 0.035)) % 1) * height
                r = unit * (0.001 + 0.003 * depth)
                draw.ellipse(
                    (px - r, py - r, px + r, py + r), fill=(255, 220, 155, round(8 + 10 * depth))
                )
            else:
                px = (a - t * 0.11) % 1 * width
                py = (b + t * (0.38 + depth * 0.25)) % 1 * height
                draw.line(
                    (px, py, px - unit * 0.004, py + unit * 0.026),
                    fill=(194, 217, 241, 13),
                    width=max(1, unit // 800),
                )
    return np.asarray(img)
