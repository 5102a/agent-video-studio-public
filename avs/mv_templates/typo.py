"""Two typographic and lyric-focus deterministic visual templates (typo.*)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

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
    unit = min(width, height)
    cx, cy = width / 2, height * 0.42
    # Leave the centre of the sleeve unprinted for large karaoke text.
    # This is a shot-level composition, including during gaps between cues.
    centered = audio_state.get("center_lyrics", False)
    if centered:
        if width >= height:
            cx = 0.20 * width
        else:
            cy = 0.235 * height
    # The sleeve follows the track. Resetting this bright line on each
    # shot cuts it back to black just before the playhead crosses it again.
    phase = audio_state.get("track_progress", frame_phase(frame_idx, shot_len))
    t = (
        audio_state.get("track_frame", frame_idx)
        / audio_state.get("fps", 30)
        * float(params.get("speed", 1))
    )
    drive = min(1, reactive_value(params, audio_state))
    accent = lerp_rgb((255, 173, 102), parse_palette(params)[2], 0.1)
    x, y = np.meshgrid(np.linspace(-1, 1, 256), np.linspace(-1, 1, 160))
    glow = np.exp(
        -3 * ((x + 1 - 2 * cx / width + 0.13 * math.cos(t)) ** 2 + (y + 1 - 2 * cy / height) ** 2)
    )
    if centered:
        glow *= 1 - 0.74 * np.exp(-((x / 0.38) ** 4 + (y / 0.34) ** 4))
    field = np.array([26, 20, 27]) + glow[..., None] * (67, 32, 21)
    img = Image.fromarray(field.astype("uint8")).resize((width, height))
    draw = ImageDraw.Draw(img, "RGBA")
    radius = min(unit * 0.33, height * 0.248)
    if centered:
        # Keep space between the index marks, the sleeve and the lyric card.
        radius = min(radius, (min(cx, cy) - 0.07 * unit) / 1.23, 0.216 * unit)

    def disc(r):
        return (cx - r, cy - r, cx + r, cy + r)

    # Record sleeve, outer dial and index marks.
    inset = unit * 0.062
    draw.rectangle(
        (inset, inset, width - inset, height - inset),
        outline=(*accent, 117),
        width=max(1, unit // 640),
    )
    if centered:
        draw.ellipse(disc(radius * 1.22), outline=(*accent, 100), width=max(1, unit // 520))
    for k in range(96):
        angle = k * math.tau / 96
        u, v = math.cos(angle), math.sin(angle)
        r = radius * 1.12
        tip = radius * (1.19 if k % 8 == 0 else 1.145)
        draw.line(
            (cx + r * u, cy + r * v, cx + tip * u, cy + tip * v),
            fill=(*accent, 184),
            width=max(1, unit // 480),
        )
    breath = 1.056 + 0.014 * drive + 0.012 * math.sin(2 * t)
    draw.ellipse(disc(radius * breath), outline=(*accent, 30), width=max(1, unit // 280))
    draw.ellipse(disc(radius), fill=(21, 19, 29), outline=(*accent, 156), width=max(1, unit // 400))
    for j in range(1, 30):
        r = radius * (1 - j * 0.022)
        draw.ellipse(
            disc(r),
            outline=(164, 131, 100, 110 if j % 5 else 182),
            width=max(1, round(radius * (0.011 if j % 5 else 0.018))),
        )
    # A continuous pair of rotating reflections, without stepped pie edges.
    a, b = np.meshgrid(np.linspace(-1, 1, 192), np.linspace(-1, 1, 192))
    angle = np.arctan2(b, a) - 0.52 * t
    shine = np.cos(angle) ** 12 * np.clip((1 - np.hypot(a, b)) * 14, 0, 1)
    diameter = round(2 * radius)
    mask = Image.fromarray((shine * 34).astype("uint8")).resize((diameter, diameter))
    img.paste((239, 212, 181), (round(cx - radius), round(cy - radius)), mask)
    draw.ellipse(
        disc(radius * 0.338), fill=(173, 99, 71), outline=accent, width=max(1, unit // 360)
    )
    draw.ellipse(disc(radius * 0.27), outline=(255, 211, 160), width=max(1, unit // 450))
    draw.ellipse(disc(radius * 0.12), fill=(255, 213, 174))
    draw.ellipse(disc(radius * 0.041), fill=(18, 16, 23))
    y = height - inset * 1.5
    length = width - 4 * inset
    draw.line((2 * inset, y, width - 2 * inset, y), fill=(*accent, 74), width=max(1, unit // 640))
    draw.line(
        (2 * inset, y, 2 * inset + phase * length, y),
        fill=(*accent, 154),
        width=max(1, unit // 360),
    )
    return np.asarray(img)


def opening_card(rgb, params, frame_idx, shot_len, fps, font_path):
    """Render the opening lockup in screen space, independent of camera and grain."""
    lines = [
        s.strip()
        for s in (params.get("title_text"), params.get("subtitle_text"))
        if s and s.strip()
    ]
    length = min(shot_len, round(3.4 * fps))
    if not lines or frame_idx >= length:
        return rgb
    h, w = rgb.shape[:2]
    unit = min(w, h)
    fade = max(1, min(round(fps * 0.48), length // 3))
    opacity = smoothstep(min(frame_idx + 1, length - frame_idx) / fade)
    margin = max(2, int(unit * 0.044))
    gap = max(1, int(unit * 0.025))
    rows = []
    for i, text in enumerate(lines):
        size = round(unit * (0.038 if i else 0.085))
        font = load_pil_font(font_path, size)
        stroke = max(1, size // 26)
        box = font.getbbox(text, stroke_width=stroke)
        layer = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]))
        ImageDraw.Draw(layer).text(
            (-box[0], -box[1]),
            text,
            font=font,
            fill=(235, 241, 252) if i else "white",
            stroke_width=stroke,
            stroke_fill=(4, 7, 17),
        )
        rows.append(layer)
    width = max(row.width for row in rows) + 2 * margin
    height = sum(row.height for row in rows) + gap * (len(rows) - 1) + 2 * margin
    card = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle(
        (0, 0, width - 1, height - 1),
        radius=margin // 2,
        fill=(6, 10, 21, 235),
        outline=(66, 74, 86, 243),
        width=max(1, unit // 800),
    )
    left = width // 2 - margin
    draw.line(
        (left, margin // 2, width - left, margin // 2),
        fill=(215, 227, 246),
        width=max(1, unit // 480),
    )
    top = margin
    for row in rows:
        card.alpha_composite(row, ((width - row.width) // 2, top))
        top += row.height + gap
    scale = min(1, w * 0.8 / width, h * 0.28 / height, math.sqrt(0.15 * w * h / (width * height)))
    if scale < 1:
        card = card.resize(
            (max(1, int(width * scale)), max(1, int(height * scale))), Image.Resampling.LANCZOS
        )
    card = card.filter(ImageFilter.GaussianBlur(0.56))
    card.putalpha(card.getchannel("A").point(lambda x: round(x * opacity)))
    img = Image.fromarray(rgb)
    img.paste(card, ((w - card.width) // 2, round(h * 0.10)), card)
    return np.asarray(img)
