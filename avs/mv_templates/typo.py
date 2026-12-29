"""Two typographic and lyric-focus deterministic visual templates (typo.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from ._base import (
    draw_centered_text,
    ensure_nonblack_bg,
    frame_phase,
    lerp_rgb,
    load_pil_font,
    parse_palette,
    reactive_value,
    resize_rgb_array,
    smoothstep,
    vertical_gradient_field,
)


def render_kinetic_title(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
    *,
    font_path: str | None = None,
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 30)
    c1 = ensure_nonblack_bg(cols[1], 48)
    c2 = cols[2]
    speed = float(params.get("speed", 1.0))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    phase = frame_phase(frame_idx, shot_len)
    t = frame_idx * 0.045 * max(0.3, speed)

    sw, sh = (320, 180) if width >= height else (180, 320)
    field = vertical_gradient_field(sw, sh, c0, c1)
    yy = np.linspace(-1.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, sw, dtype=np.float32)[None, :]
    glow = np.exp(-(((xx - 0.15 * math.sin(t)) ** 2 + (yy * 1.2) ** 2) / 0.65))
    field = np.clip(field + glow[:, :, None] * np.array(c2, dtype=np.float32) * (0.28 + 0.14 * react), 0, 255)
    img = Image.fromarray(resize_rgb_array(field.astype(np.uint8), width, height), mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    # Editorial frame rules & kinetic reveal progress
    reveal = smoothstep(min(1.0, phase * 2.8 + 0.08))
    bar_w = int(width * 0.56 * reveal)
    cx, cy = width * 0.5, height * 0.46
    draw.rectangle((cx - bar_w / 2, cy - min(width, height) * 0.15, cx + bar_w / 2, cy - min(width, height) * 0.15 + 4), fill=(*c2, 220))
    draw.rectangle((cx - bar_w / 2, cy + min(width, height) * 0.16, cx + bar_w / 2, cy + min(width, height) * 0.16 + 4), fill=(*c2, 220))

    # Moving corner kinetic ticks so frame-to-frame motion stays lively
    tick_shift = int(math.sin(t * 1.5) * width * 0.04)
    for sign in (-1, 1):
        tx = int(cx + sign * width * 0.34 + tick_shift * sign)
        ty = int(cy)
        draw.ellipse((tx - 8, ty - 8, tx + 8, ty + 8), fill=(*c2, 185))

    title = str(params.get("title_text") or "AGENT VIDEO STUDIO")
    subtitle = str(params.get("subtitle_text") or "OFFLINE MOTION ENGINE")
    min_dim = min(width, height)
    title_sz = max(28, int(min_dim * (0.082 if width >= height else 0.072) * (1.0 + 0.03 * beat)))
    sub_sz = max(18, int(title_sz * 0.44))
    title_font = load_pil_font(font_path, title_sz)
    sub_font = load_pil_font(font_path, sub_sz)

    # Fit title cleanly within 82% of canvas width
    while title_sz > 22:
        tb = draw.textbbox((0, 0), title, font=title_font)
        if tb[2] - tb[0] <= width * 0.82:
            break
        title_sz = int(title_sz * 0.88)
        title_font = load_pil_font(font_path, title_sz)

    slide_y = (1.0 - reveal) * min_dim * 0.06
    alpha = int(min(255, max(80, 255 * reveal)))
    draw_centered_text(
        draw,
        (cx, cy - min_dim * 0.02 + slide_y),
        title,
        title_font,
        fill=(250, 252, 255, alpha),
        stroke_width=3,
        stroke_fill=(c0[0], c0[1], c0[2], 220),
    )
    draw_centered_text(
        draw,
        (cx, cy + min_dim * 0.085 + slide_y * 0.6),
        subtitle,
        sub_font,
        fill=(*lerp_rgb(c2, (255, 255, 255), 0.35), int(alpha * 0.9)),
        stroke_width=2,
        stroke_fill=(c0[0], c0[1], c0[2], 180),
    )
    return np.asarray(img, dtype=np.uint8)


def render_lyric_focus(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
    *,
    font_path: str | None = None,
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 28)
    c1 = ensure_nonblack_bg(cols[1], 44)
    c2 = cols[2]
    speed = float(params.get("speed", 1.0))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.042 * max(0.3, speed)

    sw, sh = (320, 180) if width >= height else (180, 320)
    yy = np.linspace(-1.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, sw, dtype=np.float32)[None, :]
    # Soft calm breathing halo crafted for crisp lyric overlay readability
    rad2 = (xx * 0.85) ** 2 + ((yy - 0.1 * math.sin(t * 0.6)) * 1.1) ** 2
    halo = np.exp(-rad2 / (0.55 + 0.18 * react))
    field = (
        np.array(c0, dtype=np.float32)[None, None, :] * (1.0 - halo[:, :, None] * 0.65)
        + np.array(c1, dtype=np.float32)[None, None, :] * (halo[:, :, None] * 0.65)
    )
    img = Image.fromarray(resize_rgb_array(np.clip(field, 0, 255).astype(np.uint8), width, height), mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    # Smooth audio-reactive horizontal sine ribbon across mid-frame
    n_pts = 96
    wave_y = height * 0.44
    amp = min(width, height) * (0.035 + 0.045 * react + 0.025 * beat)
    for layer, (freq, mult, alpha) in enumerate(((2.2, 1.0, 210), (3.4, 0.55, 120))):
        pts = []
        for i in range(n_pts):
            u = i / float(n_pts - 1)
            env = math.sin(u * math.pi) ** 1.4
            px = width * (0.08 + 0.84 * u)
            py = wave_y + env * amp * mult * math.sin(u * math.tau * freq + t * (2.0 + layer) + layer)
            pts.append((px, py))
        col = lerp_rgb(c1, c2, 0.5 + 0.5 * layer)
        draw.line(pts, fill=(*col, alpha), width=4 - layer)

    # Optional minimalist header tag if title_text provided
    title = params.get("title_text")
    if isinstance(title, str) and title.strip():
        min_dim = min(width, height)
        tag_font = load_pil_font(font_path, max(18, int(min_dim * 0.032)))
        draw_centered_text(
            draw,
            (width * 0.5, height * 0.22),
            title.strip(),
            tag_font,
            fill=(*lerp_rgb(c2, (255, 255, 255), 0.5), 210),
        )

    return np.asarray(img, dtype=np.uint8)
