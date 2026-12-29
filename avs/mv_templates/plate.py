"""Static image plate template with smooth deterministic Ken Burns motion (plate.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image

from ._base import ensure_nonblack_bg, frame_phase, parse_palette, reactive_value, smoothstep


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
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))

    if plate_image is None:
        # Synthetic deterministic placeholder card if invoked in isolation without disk plate
        c0 = ensure_nonblack_bg(cols[0], 36)
        c1 = cols[2]
        yy = np.linspace(0.0, 1.0, 270, dtype=np.float32)[:, None, None]
        xx = np.linspace(0.0, 1.0, 480, dtype=np.float32)[None, :, None]
        pat = (
            np.array(c0, dtype=np.float32) * (1.0 - yy)
            + np.array(c1, dtype=np.float32) * (yy * 0.6 + xx * 0.4)
        )
        plate = Image.fromarray(np.clip(pat, 0, 255).astype(np.uint8), mode="RGB")
    else:
        plate = plate_image.convert("RGB")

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
    amount = float(cam.get("amount", 0.14))
    amt = min(0.45, max(0.04, amount)) if motion != "static" else 0.08

    if motion == "pull_out":
        zoom = 1.0 + amt * (1.0 - eased) + 0.015 * beat
        dx, dy = 0.0, 0.0
    elif motion == "pan_left":
        zoom = 1.0 + amt + 0.01 * react
        dx, dy = (0.5 - eased) * amt * 0.8, 0.0
    elif motion == "pan_right":
        zoom = 1.0 + amt + 0.01 * react
        dx, dy = (eased - 0.5) * amt * 0.8, 0.0
    elif motion == "drift":
        zoom = 1.0 + amt * 0.8 + 0.015 * beat
        dx = math.sin(phase * math.pi) * amt * 0.4
        dy = math.cos(phase * math.pi) * amt * 0.25
    else:  # push_in or static fallback with gentle Ken Burns drift
        zoom = 1.0 + amt * eased + 0.015 * beat
        dx, dy = 0.0, 0.0

    crop_w = max(2.0, base_w / zoom)
    crop_h = max(2.0, base_h / zoom)
    cx = pw * 0.5 + dx * base_w
    cy = ph * 0.5 + dy * base_h
    x0 = max(0.0, min(pw - crop_w, cx - crop_w * 0.5))
    y0 = max(0.0, min(ph - crop_h, cy - crop_h * 0.5))
    cropped = plate.crop((x0, y0, x0 + crop_w, y0 + crop_h))
    resized = cropped.resize((width, height), Image.Resampling.BILINEAR)
    return np.asarray(resized, dtype=np.uint8)
