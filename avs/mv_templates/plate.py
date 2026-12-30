"""Static image plate template with smooth deterministic Ken Burns motion (plate.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw

from ._base import ensure_nonblack_bg, frame_phase, parse_palette, smoothstep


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
    eased = smoothstep(phase)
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
    # Approach the ends of a pan slowly so reversing the shot does not
    # immediately sweep the same narrow, backlit edge across the frame.
    u = 0.12 * phase + 0.88 * eased
    x, y = 0.5, 0.5
    if motion in ("pull_out", "zoom_out"):
        zoom = 1 + amt * (1 - u)
    elif motion in ("pan_left", "pan_right"):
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
    x0 = (pw - crop_w) * x
    y0 = (ph - crop_h) * y
    # crop() rounds source coordinates to integers. Keep fractional bounds
    # throughout the separable bicubic reconstruction, including downsampling.
    img = plate.resize(
        (width, height),
        Image.Resampling.BICUBIC,
        box=(x0, y0, min(pw, x0 + crop_w), min(ph, y0 + crop_h)),
    )
    density = float(params.get("density", 0.35))
    if density > 0:
        # A low-frequency veil adds halation to moving, backlit details.
        # Keep the unfiltered image as the main layer even on fast moves.
        fps = audio_state.get("fps", 30)
        travel = 0 if motion == "static" else amt * fps * max(width, height) / shot_len
        if travel > 0:
            span = max(8, min(32, round(1.5 * travel)))
            veil = img.resize(
                (max(1, width // span), max(1, height // span)), Image.Resampling.BOX
            ).resize(img.size, Image.Resampling.BILINEAR)
            # Preserve low-contrast ink, whose detail a uniform blur loses.
            delta = ImageChops.difference(img.convert("L"), veil.convert("L"))
            strength = min(1, density / 0.35) * smoothstep(travel / 4)
            mask = delta.point(lambda d: round(125 * strength * smoothstep((d - 12) / 32)))
            img = Image.composite(veil, img, mask)
        # Keep exposure consistent across adjacent shots of the same art.
        shoulder = 0.012 * min(1, density / 0.35)
        img = img.point(lambda c: c if c <= 104 else 104 + (c - 104) / (1 + (c - 104) * shoulder))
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
