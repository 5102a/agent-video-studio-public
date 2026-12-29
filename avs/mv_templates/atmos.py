"""Five atmospheric deterministic visual templates (atmos.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from ._base import (
    ensure_nonblack_bg,
    frame_phase,
    lerp_rgb,
    parse_palette,
    reactive_value,
    resize_rgb_array,
    vertical_gradient_field,
)


def _field_dims(width: int, height: int) -> tuple[int, int]:
    if width >= height:
        return (480, 270)
    return (270, 480)


def render_starfield_drift(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c_bg0 = ensure_nonblack_bg(cols[0], 26)
    c_bg1 = ensure_nonblack_bg(cols[1], 42)
    c_star = cols[2]
    seed = int(params.get("seed", 1))
    speed = float(params.get("speed", 1.0))
    density = float(params.get("density", 0.65))
    intensity = float(params.get("motion_intensity", 1.0))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    phase = frame_phase(frame_idx, shot_len)
    t = frame_idx * 0.042 * max(0.25, speed)

    sw, sh = _field_dims(width, height)
    field = vertical_gradient_field(sw, sh, c_bg0, c_bg1)
    yy = np.linspace(-1.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, sw, dtype=np.float32)[None, :]
    # Subtle nebula cloud drifting smoothly
    nx = xx * 2.2 + 0.35 * math.cos(t * 0.45 + seed * 0.1)
    ny = yy * 2.2 + 0.25 * math.sin(t * 0.35 + seed * 0.2)
    nebula = 0.5 + 0.5 * np.sin(nx + np.cos(ny * 1.4 + t * 0.5)) * np.cos(ny - nx * 0.6)
    nebula = (nebula ** 2.2) * (0.28 + 0.16 * react)
    accent = np.array(lerp_rgb(c_bg1, c_star, 0.55), dtype=np.float32)[None, None, :]
    field = np.clip(field + nebula[:, :, None] * accent, 0.0, 255.0).astype(np.uint8)
    base = Image.fromarray(resize_rgb_array(field, width, height), mode="RGB")

    draw = ImageDraw.Draw(base, "RGBA")
    rng = np.random.default_rng(seed + 101)
    n_stars = int(90 + 180 * density)
    sx = rng.uniform(0.0, 1.0, n_stars)
    sy = rng.uniform(0.0, 1.0, n_stars)
    depth = rng.uniform(0.25, 1.0, n_stars)
    tw_phase = rng.uniform(0.0, math.tau, n_stars)
    dx_drift = (0.018 + 0.045 * intensity) * t
    dy_drift = (0.008 + 0.018 * intensity) * t

    for i in range(n_stars):
        px = ((sx[i] + dx_drift * depth[i]) % 1.0) * width
        py = ((sy[i] + dy_drift * depth[i]) % 1.0) * height
        tw = 0.55 + 0.45 * math.sin(tw_phase[i] + t * (2.2 + depth[i] * 2.0))
        rad = max(1.0, (1.2 + 2.8 * depth[i]) * (1.0 + 0.28 * beat))
        alpha = int(min(255, (110 + 145 * tw * depth[i])))
        col = lerp_rgb((220, 235, 255), c_star, float(depth[i] * 0.6))
        if depth[i] > 0.78:
            glow_r = rad * 2.4
            draw.ellipse(
                (px - glow_r, py - glow_r, px + glow_r, py + glow_r),
                fill=(col[0], col[1], col[2], int(alpha * 0.22)),
            )
        draw.ellipse((px - rad, py - rad, px + rad, py + rad), fill=(col[0], col[1], col[2], alpha))

    # Diagonal shooting star streak periodically
    streak_t = (phase * 2.5 + (seed % 7) * 0.13) % 1.0
    if streak_t < 0.35:
        u = streak_t / 0.35
        x0 = width * (0.15 + 0.65 * u)
        y0 = height * (0.12 + 0.32 * u)
        ln = min(width, height) * 0.09
        draw.line((x0 - ln, y0 - ln * 0.45, x0, y0), fill=(*c_star, int(210 * (1.0 - u))), width=3)

    return np.asarray(base, dtype=np.uint8)


def render_horizon_mist(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c_sky = ensure_nonblack_bg(cols[0], 30)
    c_mid = ensure_nonblack_bg(cols[1], 52)
    c_glow = cols[2]
    seed = int(params.get("seed", 2))
    speed = float(params.get("speed", 1.0))
    intensity = float(params.get("motion_intensity", 1.0))
    react = reactive_value(params, audio_state)
    t = frame_idx * 0.038 * max(0.25, speed)

    sw, sh = _field_dims(width, height)
    yy = np.linspace(0.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, sw, dtype=np.float32)[None, :]

    horizon_y = 0.56 + 0.02 * math.sin(t * 0.5)
    # Sky gradient + warm/cool glow orb near horizon
    sky_mix = np.clip(yy / max(0.2, horizon_y), 0.0, 1.0)
    c0 = np.array(c_sky, dtype=np.float32)[None, None, :]
    c1 = np.array(c_mid, dtype=np.float32)[None, None, :]
    cg = np.array(c_glow, dtype=np.float32)[None, None, :]
    field = np.broadcast_to(
        c0 * (1.0 - sky_mix[:, :, None]) + c1 * sky_mix[:, :, None],
        (sh, sw, 3),
    ).copy()

    orb_x = 0.5 + 0.06 * math.sin(t * 0.35 + seed)
    orb_y = horizon_y - 0.14
    dist = np.sqrt(((xx - orb_x) * (sw / float(sh))) ** 2 + (yy - orb_y) ** 2)
    orb_halo = np.exp(-((dist / (0.28 + 0.06 * react)) ** 2)) * (0.65 + 0.25 * react)
    orb_core = np.clip(1.0 - dist / (0.11 + 0.015 * react), 0.0, 1.0) ** 1.5
    field += orb_halo[:, :, None] * cg * 0.55 + orb_core[:, :, None] * np.array([255, 248, 232], dtype=np.float32) * 0.55

    # Layered drifting mist ridges
    for layer in range(4):
        base_h = horizon_y - 0.04 + layer * 0.11
        freq = 3.2 + layer * 1.7
        amp = (0.032 + 0.012 * intensity) * (1.0 - layer * 0.14)
        drift = t * (0.45 + layer * 0.32) * (1 if layer % 2 == 0 else -1)
        ridge = base_h + amp * np.sin(xx * math.tau * freq * 0.25 + drift + seed + layer * 1.3)
        ridge += amp * 0.45 * np.cos(xx * math.tau * (freq * 0.45) - drift * 0.7 + layer)
        soft = np.clip((yy - ridge) * (18.0 - layer * 2.5), 0.0, 1.0)
        layer_col = np.array(lerp_rgb(c_mid, c_sky, 0.25 + 0.18 * layer), dtype=np.float32)[None, None, :]
        mist_ribbon = np.exp(-(((yy - ridge) / 0.045) ** 2)) * (0.35 + 0.15 * react)
        field = field * (1.0 - soft[:, :, None] * 0.75) + layer_col * (soft[:, :, None] * 0.75)
        field += mist_ribbon[:, :, None] * cg * 0.45

    field_u8 = np.clip(field, 0.0, 255.0).astype(np.uint8)
    return resize_rgb_array(field_u8, width, height)


def render_ink_wash_flow(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    # Ink wash works best on warm paper or moody slate ground with flowing ink ribbons
    c_paper = ensure_nonblack_bg(cols[-1], 44)
    c_ink = ensure_nonblack_bg(cols[0], 24)
    c_mid = cols[1]
    seed = int(params.get("seed", 3))
    speed = float(params.get("speed", 1.0))
    intensity = float(params.get("motion_intensity", 1.0))
    react = reactive_value(params, audio_state)
    t = frame_idx * 0.04 * max(0.25, speed)

    sw, sh = _field_dims(width, height)
    yy = np.linspace(-1.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, sw, dtype=np.float32)[None, :]

    # Domain-warped organic sumi-e flow field
    warp_x = xx + 0.35 * intensity * np.sin(yy * 2.4 + t * 0.7 + seed * 0.3)
    warp_y = yy + 0.35 * intensity * np.cos(xx * 2.1 - t * 0.55 + seed * 0.5)
    f1 = np.sin(warp_x * 2.8 + warp_y * 1.6 + t * 0.8)
    f2 = np.cos(warp_x * 1.9 - warp_y * 3.1 - t * 0.65)
    flow = 0.5 + 0.5 * np.sin((f1 + f2) * 1.85 + react * 0.9)
    ribbon = np.exp(-(((flow - 0.5) * 4.2) ** 2))
    bloom = np.clip((flow - 0.25) * 1.4, 0.0, 1.0)

    cp = np.array(c_paper, dtype=np.float32)[None, None, :]
    ci = np.array(c_ink, dtype=np.float32)[None, None, :]
    cm = np.array(c_mid, dtype=np.float32)[None, None, :]

    field = cp * (1.0 - bloom[:, :, None] * 0.65) + cm * (bloom[:, :, None] * 0.65)
    field = field * (1.0 - ribbon[:, :, None] * 0.72) + ci * (ribbon[:, :, None] * 0.72)
    # Subtle paper fiber modulation
    fiber = 0.5 + 0.5 * np.sin(yy * 48.0 + xx * 6.0)
    field += (fiber[:, :, None] - 0.5) * 8.0
    field_u8 = np.clip(field, 0.0, 255.0).astype(np.uint8)
    return resize_rgb_array(field_u8, width, height)


def render_rain_glass_bokeh(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 28)
    c1 = ensure_nonblack_bg(cols[1], 44)
    c2 = cols[2]
    seed = int(params.get("seed", 4))
    speed = float(params.get("speed", 1.0))
    density = float(params.get("density", 0.6))
    react = reactive_value(params, audio_state)
    beat = float(audio_state.get("beat_pulse", 0.0))
    t = frame_idx * 0.042 * max(0.25, speed)

    # Render bokeh at half-resolution with Gaussian blur for creamy optics
    bw, bh = width // 2, height // 2
    bg = vertical_gradient_field(bw, bh, c0, c1).astype(np.uint8)
    img = Image.fromarray(bg, mode="RGB")
    overlay = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")

    rng = np.random.default_rng(seed + 404)
    n_bokeh = int(18 + 30 * density)
    bx = rng.uniform(0.05, 0.95, n_bokeh)
    by = rng.uniform(0.08, 0.92, n_bokeh)
    br = rng.uniform(0.025, 0.09, n_bokeh)
    bp = rng.uniform(0.0, math.tau, n_bokeh)
    bc = rng.uniform(0.0, 1.0, n_bokeh)
    min_dim = min(bw, bh)

    for i in range(n_bokeh):
        cx = ((bx[i] + 0.03 * math.sin(t * 0.6 + bp[i])) % 1.0) * bw
        cy = ((by[i] + 0.02 * math.cos(t * 0.5 + bp[i])) % 1.0) * bh
        pulse = 0.72 + 0.28 * math.sin(t * 1.8 + bp[i]) + 0.22 * beat
        rad = br[i] * min_dim * (0.9 + 0.2 * react)
        col = lerp_rgb(c1, c2, float(bc[i]))
        alpha = int(min(210, (70 + 110 * pulse)))
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(*col, alpha))
        draw.ellipse(
            (cx - rad, cy - rad, cx + rad, cy + rad),
            outline=(min(255, col[0] + 40), min(255, col[1] + 40), min(255, col[2] + 40), int(alpha * 0.85)),
            width=2,
        )

    blurred = overlay.filter(ImageFilter.GaussianBlur(radius=max(3, min_dim // 55)))
    img = Image.alpha_composite(img.convert("RGBA"), blurred).convert("RGB")
    img = img.resize((width, height), Image.Resampling.BILINEAR)

    # Crisp glass rain streaks at full resolution
    rdraw = ImageDraw.Draw(img, "RGBA")
    n_drops = int(50 + 90 * density)
    rx = rng.uniform(0.0, 1.0, n_drops)
    ry = rng.uniform(0.0, 1.0, n_drops)
    rv = rng.uniform(0.6, 1.6, n_drops)
    for i in range(n_drops):
        px = ((rx[i] - 0.06 * t * rv[i]) % 1.0) * width
        py = ((ry[i] + 0.34 * t * rv[i]) % 1.0) * height
        ln = (18 + 34 * rv[i]) * (1.0 + 0.2 * react)
        rdraw.line((px, py, px - ln * 0.16, py + ln), fill=(225, 240, 255, 115), width=2)
    return np.asarray(img, dtype=np.uint8)


def render_soft_organic_gradient(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    c0 = ensure_nonblack_bg(cols[0], 32)
    c1 = ensure_nonblack_bg(cols[1], 48)
    c2 = ensure_nonblack_bg(cols[2], 64)
    c3 = cols[3] if len(cols) > 3 else lerp_rgb(c1, c2, 0.5)
    seed = int(params.get("seed", 5))
    speed = float(params.get("speed", 1.0))
    intensity = float(params.get("motion_intensity", 1.0))
    react = reactive_value(params, audio_state)
    t = frame_idx * 0.045 * max(0.25, speed) + seed * 0.37

    sw, sh = _field_dims(width, height)
    yy = np.linspace(0.0, 1.0, sh, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, sw, dtype=np.float32)[None, :]

    # Four orbiting color poles creating an organic aurora mesh
    amp = 0.24 * max(0.3, min(1.5, intensity))
    poles = [
        (0.25 + amp * math.cos(t * 0.7), 0.30 + amp * math.sin(t * 0.6), c0),
        (0.75 + amp * math.sin(t * 0.8), 0.28 + amp * math.cos(t * 0.5), c1),
        (0.30 + amp * math.sin(t * 0.65 + 1.4), 0.76 + amp * math.cos(t * 0.75), c2),
        (0.74 + amp * math.cos(t * 0.55 + 2.1), 0.72 + amp * math.sin(t * 0.85), c3),
    ]
    accum = np.zeros((sh, sw, 3), dtype=np.float32)
    w_sum = np.zeros((sh, sw, 1), dtype=np.float32)
    for px, py, col in poles:
        d2 = (xx - px) ** 2 + (yy - py) ** 2 + 0.08
        w = 1.0 / (d2 ** 1.35)
        accum += w[:, :, None] * np.array(col, dtype=np.float32)[None, None, :]
        w_sum += w[:, :, None]

    field = accum / np.maximum(w_sum, 1e-5)
    # Gentle aurora wave shimmer tied to audio energy
    wave = 0.5 + 0.5 * np.sin((xx * 3.5 + yy * 2.2) + t * 1.4 + np.cos(yy * 4.0 - t))
    field = field * (0.90 + 0.16 * wave[:, :, None] + 0.12 * react)
    field_u8 = np.clip(field, 0.0, 255.0).astype(np.uint8)
    return resize_rgb_array(field_u8, width, height)
