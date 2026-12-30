"""Six beat-driven rhythmic deterministic visual templates (rhythm.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from ._base import (
    apply_camera_motion,
    ensure_nonblack_bg,
    frame_phase,
    lerp_rgb,
    parse_palette,
    reactive_value,
    resize_rgb_array,
    vertical_gradient_field,
)


def _backdrop(field, width, height, params, frame_idx, shot_len):
    """Move the light field behind the display, keeping its bright dial fixed."""
    rgb = apply_camera_motion(field.astype("uint8"), params, frame_phase(frame_idx, shot_len))
    return Image.fromarray(rgb).resize((width, height))


def render_spectrum_bars(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    seed = int(params.get("seed", 11))
    density = float(params.get("density", 0.65))
    speed = float(params.get("speed", 1))
    unit = min(width, height)
    t = frame_idx / audio_state.get("fps", 30) * speed
    gain = float(params.get("motion_intensity", 1))
    react = min(1, reactive_value(params, audio_state))
    bands = [audio_state.get(k, react) for k in ("low", "mid", "high")]
    beat = audio_state.get("beat_pulse", 0)
    cx, cy = width / 2, height * 0.485
    # Only the atmospheric lighting is sampled on a coarse grid. All strokes
    # and silhouettes below are rasterized directly at delivery resolution.
    x, y = np.meshgrid(np.linspace(-1, 1, 256), np.linspace(-1, 1, 160))
    glow = np.exp(-5 * (y + 0.09) ** 2 - 1.7 * x**2)
    bg = np.array(lerp_rgb((5, 13, 38), cols[0], 0.08)) + glow[..., None] * (10, 28, 66)
    bg += np.exp(-34 * y**2)[..., None] * (4, 16, 22)
    img = _backdrop(bg, width, height, params, frame_idx, shot_len)
    # Composite once. Drawing translucent lines straight onto RGB compounds
    # coverage at every join, especially where the waveform changes direction.
    stage = Image.new("RGBA", img.size)
    draw = ImageDraw.Draw(stage)
    rng = np.random.default_rng(seed)
    for u, v, depth in rng.random((int(180 + density * 460), 3)):
        px = u * width
        py = ((v - t * (0.003 + depth * 0.012)) % 1) * height
        r = max(0.5, unit * 0.0017 * depth)
        draw.ellipse((px - r, py - r, px + r, py + r), fill=(121, 200, 255, int(14 + 32 * depth)))
    for k in range(-20, 21):
        draw.line(
            (cx + k * width * 0.012, cy, cx + k * width * 0.13, height),
            fill=(34, 121, 204, 100),
            width=max(1, unit // 640),
        )
    for k in range(17):
        z = ((k + t * 0.72) % 17) / 17
        py = cy + (height - cy) * z**2
        draw.line((0, py, width, py), fill=(46, 134, 214, int(90 * z)), width=max(1, unit // 540))

    points = []
    for i in range(361):
        u = i / 360
        wave = math.sin(72 * u - 3 * t) + 0.5 * math.sin(143 * u + 4 * t)
        amp = unit * 0.012 * math.sin(math.pi * u) * (0.48 + 0.52 * react)
        points.append((width * (0.05 + 0.9 * u), cy + wave * amp))
    draw.line(points, fill=(131, 236, 252, 26), width=max(1, unit // 240))
    draw.line(
        (width * 0.05, cy, width * 0.95, cy), fill=(135, 226, 242, 197), width=max(1, unit // 500)
    )

    count = int((28 + 32 * density) * min(1, width / (1.55 * unit)))
    pitch = width * 0.44 / count
    radius = max(0.5, pitch * 0.31)
    aqua = lerp_rgb((53, 234, 248), cols[2], 0.24)
    violet = lerp_rgb((189, 111, 254), cols[1], 0.16)

    def bar(px, base, end, ink):
        draw.rounded_rectangle(
            (px - radius, min(base, end), px + radius, max(base, end)), radius=radius, fill=ink
        )

    for k in range(count):
        d = (k + 0.5) / count
        b = min(1, int(2 * d))
        f = 2 * d - b
        energy = bands[b] * (1 - f) + bands[b + 1] * f
        ripple = math.sin(2.1 * t + k * 0.52 + seed) * math.cos(1.3 * t - k * 0.25)
        shape = (1 - 0.58 * d) * (0.84 + 0.16 * math.cos(k * 1.75 + seed))
        level = 0.27 + gain**0.5 * (0.47 * energy + 0.14 * react + 0.14 * beat + 0.12 * ripple)
        length = height * 0.37 * shape * max(0.2, min(1, level))
        color = lerp_rgb(aqua, violet, d)
        # Keep the bright emitter stationary. Only the lower-luminance
        # extensions travel, so a peak cannot strobe across the same pixel.
        for sign in (-1, 1):
            px = cx + sign * (k + 0.5) * pitch
            for direction, scale in ((-1, 1), (1, 0.54)):
                base = cy + direction * unit * 0.021
                tip = base + direction * length * scale
                bar(px, base, tip, (*color, 36 if direction < 0 else 28))
                bar(
                    px,
                    base,
                    base + direction * height * 0.068 * shape * scale,
                    (*color, 204 if direction < 0 else 122),
                )
            draw.line(
                (px - radius, cy - unit * 0.029 - length, px + radius, cy - unit * 0.029 - length),
                fill=(*color, 29),
                width=max(1, unit // 310),
            )
    img.paste(stage, mask=stage)
    return np.asarray(img)


def render_pulse_rings(
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float],
) -> np.ndarray:
    cols = parse_palette(params)
    unit = min(width, height)
    cx, cy = width / 2, height / 2
    drive = min(1, reactive_value(params, audio_state))
    beat = audio_state.get("beat_pulse", 0)
    density = float(params.get("density", 0.6))
    speed = min(1.5, float(params.get("speed", 1)))
    intensity = min(1, float(params.get("motion_intensity", 1)))
    t = audio_state.get("travel", frame_idx / audio_state.get("fps", 30)) * speed
    t += int(params.get("seed", 12)) % 113
    ice = lerp_rgb((105, 215, 248), cols[1], 0.22)
    amber = lerp_rgb((255, 172, 100), cols[2], 0.22)
    x, y = np.meshgrid(np.linspace(-1, 1, 256), np.linspace(-1, 1, 160))
    r = np.hypot(x * width, y * height) / unit
    bloom = np.exp(-3.5 * r**2)
    field = np.array(lerp_rgb((7, 14, 34), cols[0], 0.06)) + bloom[..., None] * (15, 33, 55)
    img = _backdrop(field, width, height, params, frame_idx, shot_len)
    draw = ImageDraw.Draw(img, "RGBA")

    def disc(radius):
        return cx - radius, cy - radius, cx + radius, cy + radius

    # Translucent, broad ripples travel outwards from a stationary oscillator.
    # Fade both ends of each cycle to avoid a reset at the centre.
    count = round(6 + 6 * density)
    far = math.hypot(cx, cy)
    for k in range(count):
        u = ((k + t * (0.38 + 0.4 * intensity)) % count) / count
        radius = 0.12 * unit + (far - 0.12 * unit) * u**1.25
        ink = lerp_rgb(ice, amber, u)
        alpha = round((33 + 9 * drive) * math.sin(math.pi * u))
        draw.ellipse(disc(radius), outline=(*ink, alpha), width=max(1, unit // 160))
    for k in range(64):
        a = math.tau * k / 64
        x, y = math.cos(a), math.sin(a)
        start = 0.148 * unit
        length = 0.033 + intensity * (0.017 * math.cos(4 * a + 2 * t) + 0.04 * beat)
        draw.line(
            (
                cx + x * start,
                cy + y * start,
                cx + x * (start + unit * length),
                cy + y * (start + unit * length),
            ),
            fill=(*ice, 37),
            width=max(1, unit // 220),
        )
    for k in range(6):
        radius = unit * (0.045 + 0.016 * k)
        draw.ellipse(
            disc(radius),
            outline=(*lerp_rgb(amber, ice, k / 5), 196 - k * 14),
            width=max(1, round(unit * 0.006)),
        )
    draw.ellipse(disc(unit * 0.027), fill=(*amber, 226))
    return np.asarray(img)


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
    unit = min(width, height)
    cx, cy = width * 0.5, height * 0.455
    react = min(1, reactive_value(params, audio_state))
    speed = float(params.get("speed", 1)) * float(params.get("motion_intensity", 1))
    # Integrate the smoothed drive once upstream. Multiplying the current
    # envelope by absolute time would reverse the dolly on every decay.
    t = audio_state.get("travel", frame_idx / audio_state.get("fps", 30)) * speed
    t += (int(params.get("seed", 0)) % 13) / 4
    # Project push/pull into depth. Scaling the composited fine rails with
    # integer crop boxes makes their edges jump on every crop-size change.
    cam = params.get("camera", {})
    if cam.get("motion") in ("push_in", "pull_out"):
        direction = 1 if cam["motion"] == "push_in" else -1
        t += direction * 4 * cam.get("amount", 0) * frame_phase(frame_idx, shot_len)
    count = int(10 + params.get("density", 0.6) * 8)
    x, y = np.meshgrid(np.linspace(-1, 1, 256), np.linspace(-0.91, 1.09, 160))
    radius = np.hypot(x * width / unit, y * height / unit)
    bloom = np.exp(-(radius**2) * 2.2)
    field = np.array(lerp_rgb((35, 10, 53), cols[0], 0.1)) + bloom[..., None] * (54, 23, 65)
    img = _backdrop(field, width, height, params, frame_idx, shot_len)
    draw = ImageDraw.Draw(img, "RGBA")
    pink = lerp_rgb((252, 84, 177), cols[2], 0.12)
    ice = lerp_rgb((129, 148, 255), cols[1], 0.14)
    far = math.hypot(cx, height - cy) * 1.2
    inner = unit * 0.092
    sides = 8
    rays = [
        (math.cos(a), math.sin(a)) for a in ((k + 0.5) * math.tau / sides for k in range(sides))
    ]

    def point(ray, r):
        return (cx + ray[0] * r, cy + ray[1] * r)

    def gate(r, color, weight):
        draw.line(
            [point(ray, r) for ray in rays + rays[:1]],
            fill=color,
            width=max(1, int(unit * weight)),
            joint="curve",
        )

    for k, ray in enumerate(rays):
        nxt = rays[(k + 1) % sides]
        if k % 2:
            draw.polygon(
                [point(ray, inner), point(nxt, inner), point(nxt, far), point(ray, far)],
                fill=(9, 5, 29, 113),
            )
        for j in range(1, 8):
            d = j / 8
            lane = tuple(a * (1 - d) + b * d for a, b in zip(ray, nxt))
            draw.line(
                (point(lane, inner), point(lane, far)), fill=(*ice, 35), width=max(1, unit // 640)
            )
    gates = Image.new("RGBA", img.size)
    draw = ImageDraw.Draw(gates)
    for k in range(count):
        z = ((k + t * 1.65) % count) / count
        r = inner * (far / inner) ** z
        ink = lerp_rgb(ice, pink, 0.5 + 0.5 * math.cos(9 * z))
        opacity = int((31 + 8 * react) * min(1, 10 * z))
        gate(r, (*ink, opacity), 0.002 + 0.009 * z)
        gate(r * 1.037, (*ink, opacity // 2), 0.002)
    img.paste(gates, mask=gates)
    draw = ImageDraw.Draw(img, "RGBA")
    for k, ray in enumerate(rays):
        ink = pink if k % 4 in (0, 3) else ice
        rail = point(ray, inner), point(ray, far)
        for weight, alpha in ((0.018, 22), (0.006, 128), (0.002, 255)):
            draw.line(rail, fill=(*ink, alpha), width=max(1, int(weight * unit)))
        z = (k * 0.31 + t * 0.45) % 1
        r = inner * (far / inner) ** z
        draw.line(
            (point(ray, r), point(ray, r * 1.32)),
            fill=(248, 223, 255, 14),
            width=max(1, unit // 240),
        )
    for j in range(5):
        gate(inner * (1 + j * 0.18), (*lerp_rgb(ice, pink, j / 4), 194 - j * 19), 0.005)
    draw.polygon([point(ray, inner * 0.92) for ray in rays], fill=(19, 9, 39))
    return np.asarray(img)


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
    shift = round((4.0 + 10.0 * beat + 4.0 * react) * min(1.5, intensity))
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
