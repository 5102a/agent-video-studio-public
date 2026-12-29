"""Six beat-driven rhythmic deterministic visual templates (rhythm.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from ._base import (
    ensure_nonblack_bg,
    lerp_rgb,
    parse_palette,
    reactive_value,
    resize_rgb_array,
    vertical_gradient_field,
)


def render_spectrum_bars(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c_bg0 = ensure_nonblack_bg(cols[0], 26)
    c_bg1 = ensure_nonblack_bg(cols[1], 40)
    c_bar0 = cols[1]
    c_bar1 = cols[2]
    seed = int(params.get("seed", 11))
    density = float(params.get("density", 0.65))
    speed = float(params.get("speed", 1.0))
    react = reactive_value(params, audio_state)
    low = float(audio_state.get("low", 0.4))
    mid = float(audio_state.get("mid", 0.4))
    high = float(audio_state.get("high", 0.35))
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.085 * max(0.3, speed)

    sw, sh = (320, 180) if width >= height else (180, 320)
    bg = vertical_gradient_field(sw, sh, c_bg0, c_bg1).astype(np.uint8)
    img = Image.fromarray(resize_rgb_array(bg, width, height), mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    n_bars = int(24 + 32 * density)
    margin_x = int(width * 0.08)
    usable_w = width - 2 * margin_x
    step = usable_w / float(n_bars)
    bar_w = max(4, int(step * 0.68))
    cy = int(height * 0.52)
    max_h = height * 0.34

    # Subtle horizon centerline
    draw.line((margin_x, cy, width - margin_x, cy), fill=(*c_bar1, 90), width=2)

    for i in range(n_bars):
        u = i / max(1.0, n_bars - 1.0)
        # Symmetric spectrum envelope from low -> mid -> high
        dist_center = abs(u - 0.5) * 2.0
        band_val = (
            low * max(0.0, 1.0 - dist_center * 1.2)
            + mid * max(0.0, 1.0 - abs(dist_center - 0.45) * 1.6)
            + high * max(0.0, (dist_center - 0.2) * 1.25)
        )
        harmonic = 0.5 + 0.5 * math.sin(t * 2.3 + i * 0.62 + seed) * math.cos(t * 1.4 - i * 0.37)
        arch = 0.45 + 0.55 * math.sin(u * math.pi)
        level = min(
            0.96,
            max(0.08, (0.12 + 0.34 * band_val + 0.30 * harmonic + 0.14 * beat + 0.08 * react) * arch),
        )
        bh = max(8.0, level * max_h)
        x0 = int(margin_x + i * step + (step - bar_w) * 0.5)
        x1 = x0 + bar_w
        col = lerp_rgb(c_bar0, c_bar1, u * 0.7 + level * 0.3)
        # Main upward bar
        draw.rounded_rectangle((x0, cy - bh, x1, cy - 3), radius=max(2, bar_w // 4), fill=(*col, 235))
        # Soft mirrored reflection downward
        draw.rounded_rectangle(
            (x0, cy + 4, x1, cy + 4 + bh * 0.42),
            radius=max(2, bar_w // 4),
            fill=(*col, 85),
        )
        # Floating peak cap
        cap_y = cy - bh - 10 - 6 * beat
        draw.rectangle((x0, cap_y - 4, x1, cap_y), fill=(245, 250, 255, 220))

    return np.asarray(img, dtype=np.uint8)


def render_pulse_rings(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 26)
    c1 = cols[1]
    c2 = cols[2]
    seed = int(params.get("seed", 12))
    speed = float(params.get("speed", 1.0))
    density = float(params.get("density", 0.6))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.045 * max(0.3, speed)

    sw, sh = (320, 180) if width >= height else (180, 320)
    yy = np.linspace(-1.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, sw, dtype=np.float32)[None, :]
    r = np.sqrt((xx * (sw / float(sh))) ** 2 + yy ** 2)
    glow = np.exp(-((r / (0.65 + 0.25 * react)) ** 2))
    field = np.array(c0, dtype=np.float32)[None, None, :] + glow[:, :, None] * np.array(c1, dtype=np.float32) * 0.55
    img = Image.fromarray(resize_rgb_array(np.clip(field, 0, 255).astype(np.uint8), width, height), mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    cx, cy = width * 0.5, height * 0.5
    max_r = math.hypot(cx, cy) * 0.92
    n_rings = int(6 + 10 * density)
    for i in range(n_rings):
        u = (i / float(n_rings) + t * 0.45) % 1.0
        rad = (0.06 + 0.94 * (u ** 1.3)) * max_r
        fade = math.sin(u * math.pi)
        w_px = max(2, int((2.0 + 7.0 * (1.0 - u)) * (1.0 + 0.35 * beat)))
        col = lerp_rgb(c1, c2, u)
        alpha = int(min(245, max(25, 225 * fade)))
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=(*col, alpha), width=w_px)

    # Radial beat tick spokes
    n_ticks = 36
    base_r = min(width, height) * (0.14 + 0.03 * beat)
    for k in range(n_ticks):
        ang = (k / float(n_ticks)) * math.tau + t * 0.35 + seed * 0.1
        ext = min(width, height) * (0.04 + 0.08 * (0.5 + 0.5 * math.sin(k * 3 + t * 3.0)) + 0.06 * react)
        x0 = cx + math.cos(ang) * base_r
        y0 = cy + math.sin(ang) * base_r
        x1 = cx + math.cos(ang) * (base_r + ext)
        y1 = cy + math.sin(ang) * (base_r + ext)
        draw.line((x0, y0, x1, y1), fill=(*c2, 195), width=3)

    core_r = min(width, height) * (0.06 + 0.025 * beat + 0.015 * react)
    draw.ellipse((cx - core_r, cy - core_r, cx + core_r, cy + core_r), fill=(*c2, 230))
    return np.asarray(img, dtype=np.uint8)


def render_particle_burst(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 26)
    c1 = cols[1]
    c2 = cols[2]
    seed = int(params.get("seed", 13))
    speed = float(params.get("speed", 1.0))
    density = float(params.get("density", 0.65))
    intensity = float(params.get("motion_intensity", 1.0))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.04 * max(0.25, speed)

    sw, sh = (320, 180) if width >= height else (180, 320)
    bg = vertical_gradient_field(sw, sh, c0, ensure_nonblack_bg(c1, 36)).astype(np.uint8)
    img = Image.fromarray(resize_rgb_array(bg, width, height), mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    rng = np.random.default_rng(seed + 1313)
    n_p = int(120 + 220 * density)
    angles = rng.uniform(0.0, math.tau, n_p)
    speeds = rng.uniform(0.35, 1.35, n_p)
    offsets = rng.uniform(0.0, 1.0, n_p)
    sizes = rng.uniform(2.0, 7.5, n_p)
    color_mix = rng.uniform(0.0, 1.0, n_p)

    cx, cy = width * 0.5, height * 0.5
    max_r = math.hypot(cx, cy) * 0.98
    swirl = 0.45 * intensity

    for i in range(n_p):
        life = (offsets[i] + t * speeds[i] * 0.42) % 1.0
        ang = angles[i] + swirl * math.sin(t + offsets[i] * math.tau) + life * 0.65
        rad = (0.04 + 0.96 * (life ** 0.85)) * max_r * (0.9 + 0.14 * react)
        px = cx + math.cos(ang) * rad
        py = cy + math.sin(ang) * rad
        prev_r = max(0.0, rad - (14.0 + 18.0 * beat) * speeds[i])
        tx = cx + math.cos(ang - 0.02) * prev_r
        ty = cy + math.sin(ang - 0.02) * prev_r
        fade = math.sin(life * math.pi)
        alpha = int(min(250, max(20, 240 * fade)))
        col = lerp_rgb(c1, c2, float(color_mix[i]))
        sz = sizes[i] * (0.7 + 0.6 * fade) * (1.0 + 0.25 * beat)
        draw.line((tx, ty, px, py), fill=(*col, int(alpha * 0.45)), width=max(1, int(sz * 0.5)))
        draw.ellipse((px - sz, py - sz, px + sz, py + sz), fill=(*col, alpha))

    return np.asarray(img, dtype=np.uint8)


def render_geometric_tunnel(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 26)
    c1 = cols[1]
    c2 = cols[2]
    seed = int(params.get("seed", 14))
    speed = float(params.get("speed", 1.0))
    density = float(params.get("density", 0.6))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.05 * max(0.25, speed)

    sw, sh = (320, 180) if width >= height else (180, 320)
    bg = vertical_gradient_field(sw, sh, c0, ensure_nonblack_bg(lerp_rgb(c0, c1, 0.35), 34)).astype(np.uint8)
    img = Image.fromarray(resize_rgb_array(bg, width, height), mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    sides = 4 + (seed % 5)  # 4..8 sided polygon corridor
    cx = width * (0.5 + 0.05 * math.sin(t * 0.7))
    cy = height * (0.5 + 0.04 * math.cos(t * 0.6))
    max_r = math.hypot(width, height) * 0.62
    n_layers = int(10 + 14 * density)

    prev_pts = None
    for i in range(n_layers):
        z = (i / float(n_layers) + t * 0.48) % 1.0
        # Perspective projection: closer layers grow quadratically
        rad = (0.04 + 0.96 * (z ** 2.1)) * max_r * (1.0 + 0.06 * beat)
        rot = t * 0.38 + (1.0 - z) * 0.9 + seed * 0.2
        pts = [
            (cx + rad * math.cos(rot + k * math.tau / sides), cy + rad * math.sin(rot + k * math.tau / sides))
            for k in range(sides)
        ]
        col = lerp_rgb(c1, c2, z)
        alpha = int(min(255, max(35, 245 * (z ** 0.75))))
        lw = max(2, int(1.5 + 5.5 * z + 1.5 * react))
        draw.line(pts + [pts[0]], fill=(*col, alpha), width=lw, joint="curve")
        if prev_pts is not None and z > 0.15:
            for p0, p1 in zip(prev_pts, pts, strict=True):
                draw.line((p0[0], p0[1], p1[0], p1[1]), fill=(*col, int(alpha * 0.28)), width=1)
        prev_pts = pts

    return np.asarray(img, dtype=np.uint8)


def render_synthwave_grid(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c_sky = ensure_nonblack_bg(cols[0], 28)
    c_neon = cols[1]
    c_sun = cols[2]
    speed = float(params.get("speed", 1.0))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.055 * max(0.3, speed)

    horizon = int(height * 0.54)
    sw, sh = (320, 180) if width >= height else (180, 320)
    bg = vertical_gradient_field(sw, sh, c_sky, ensure_nonblack_bg(lerp_rgb(c_sky, c_neon, 0.38), 38)).astype(np.uint8)
    img = Image.fromarray(resize_rgb_array(bg, width, height), mode="RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    # Retro sun with horizontal scanline stripes
    sun_r = int(min(width, height) * (0.19 + 0.015 * beat))
    sun_cx = width // 2
    sun_cy = horizon - int(sun_r * 0.22)
    draw.ellipse((sun_cx - sun_r, sun_cy - sun_r, sun_cx + sun_r, sun_cy + sun_r), fill=(*c_sun, 240))
    for stripe in range(7):
        sy = sun_cy + int(sun_r * (0.05 + stripe * 0.13))
        sh_px = max(2, int(sun_r * (0.025 + stripe * 0.008)))
        draw.rectangle((sun_cx - sun_r - 2, sy, sun_cx + sun_r + 2, sy + sh_px), fill=(*c_sky, 245))

    # Dark ground plane below horizon
    ground_col = ensure_nonblack_bg(lerp_rgb(c_sky, (20, 12, 42), 0.5), 24)
    draw.rectangle((0, horizon, width, height), fill=(*ground_col, 255))
    draw.line((0, horizon, width, horizon), fill=(*c_sun, 225), width=3)

    # Perspective scrolling horizontal grid lines
    n_h = 14
    for i in range(n_h):
        u = ((i / float(n_h)) + t * 0.38) % 1.0
        y = horizon + int((u ** 2.15) * (height - horizon))
        alpha = int(80 + 165 * u)
        draw.line((0, y, width, y), fill=(*c_neon, alpha), width=max(1, int(1 + 2.5 * u)))

    # Converging vertical grid lines
    n_v = 15
    vanish_x = width * 0.5 + math.sin(t * 0.35) * width * 0.04
    for k in range(-n_v, n_v + 1):
        bx = width * 0.5 + k * (width * 0.14)
        draw.line((vanish_x, horizon, bx, height), fill=(*c_neon, 155), width=2)

    # Distant mountain silhouette along horizon reactive to audio
    pts = [(0, horizon)]
    steps = 28
    for i in range(steps + 1):
        px = int(width * i / float(steps))
        ridge = abs(math.sin(i * 0.72) * math.cos(i * 0.35 + 1.0)) * (height * (0.065 + 0.025 * react))
        pts.append((px, int(horizon - ridge)))
    pts.append((width, horizon))
    draw.polygon(pts, fill=(*c_sky, 235), outline=(*c_neon, 160))

    return np.asarray(img, dtype=np.uint8)


def render_glitch_beat(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 30)
    c1 = cols[1]
    c2 = cols[2]
    seed = int(params.get("seed", 16))
    speed = float(params.get("speed", 1.0))
    intensity = float(params.get("motion_intensity", 1.0))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.06 * max(0.3, speed)

    # Smooth kinetic geometric backdrop with controlled RGB shift (avoids QA flash-frame spikes)
    sw, sh = (320, 180) if width >= height else (180, 320)
    yy = np.linspace(0.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, sw, dtype=np.float32)[None, :]

    band = 0.5 + 0.5 * np.sin((xx * 6.0 + yy * 3.0) + t * 2.0) * np.cos(yy * 8.0 - t * 1.4)
    c0a = np.array(c0, dtype=np.float32)[None, None, :]
    c1a = np.array(c1, dtype=np.float32)[None, None, :]
    c2a = np.array(c2, dtype=np.float32)[None, None, :]
    field = c0a * (1.0 - band[:, :, None]) + c1a * band[:, :, None]
    diag = np.exp(-((((xx - 0.5) * 1.2 + (yy - 0.5) * 0.8 + 0.25 * math.sin(t)) * 5.0) ** 2))
    field += diag[:, :, None] * c2a * (0.45 + 0.2 * react)
    arr = resize_rgb_array(np.clip(field, 0, 255).astype(np.uint8), width, height)

    # Smooth chromatic channel displacement proportional to beat & continuous phase
    shift = int(round((4.0 + 10.0 * beat + 4.0 * react) * min(1.5, intensity)))
    out = arr.copy()
    if shift > 0:
        out[:, :, 0] = np.roll(arr[:, :, 0], shift, axis=1)
        out[:, :, 2] = np.roll(arr[:, :, 2], -shift, axis=1)

    # Deterministic kinetic glitch slices (bounded count & smooth persistence across 3-frame steps)
    bucket = frame_idx // 3
    rng = np.random.default_rng((seed * 7919 + bucket * 104729) & 0xFFFFFFFF)
    n_slices = 5 + int(4 * beat)
    for _ in range(n_slices):
        y0 = int(rng.integers(0, max(1, height - 24)))
        sh_slice = int(rng.integers(8, max(12, height // 24)))
        y1 = min(height, y0 + sh_slice)
        dx = int(rng.integers(-int(width * 0.045), int(width * 0.045) + 1))
        out[y0:y1] = np.roll(out[y0:y1], dx, axis=1)

    # Subtle CRT scanlines every 4 rows
    out[::4, :, :] = (out[::4, :, :].astype(np.float32) * 0.88).astype(np.uint8)
    return out
