"""Shared deterministic math, palette, camera, and audio-reactive helpers for MV templates."""

from __future__ import annotations

import math
from functools import cache
from typing import Any

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

TEMPLATE_CATALOG_VERSION = "1.0.0"
TEMPLATE_VERSION = "1.0.0"


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def parse_palette(params: dict[str, Any]) -> list[tuple[int, int, int]]:
    raw = params.get("palette") or ["#101830", "#2A4B8D", "#7BDFF2", "#F7F9FC"]
    cols = [hex_to_rgb(c) for c in raw]
    # Ensure at least 3 usable stops by deriving lighter/accent variants deterministically
    while len(cols) < 3:
        r, g, b = cols[-1]
        cols.append((min(255, int(r * 0.6 + 96)), min(255, int(g * 0.6 + 108)), min(255, int(b * 0.6 + 128))))
    return cols


def lerp_rgb(
    c0: tuple[int, int, int], c1: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    u = min(1.0, max(0.0, float(t)))
    return (
        round(c0[0] + (c1[0] - c0[0]) * u),
        round(c0[1] + (c1[1] - c0[1]) * u),
        round(c0[2] + (c1[2] - c0[2]) * u),
    )


def ensure_nonblack_bg(rgb: tuple[int, int, int], floor: int = 24) -> tuple[int, int, int]:
    """Keep background tones softly lifted above the black-frame QA threshold."""
    luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    if luma >= floor:
        return rgb
    bump = math.ceil(floor - luma)
    return (min(255, rgb[0] + bump), min(255, rgb[1] + bump), min(255, rgb[2] + bump))


def reactive_value(params: dict[str, Any], audio_state: dict[str, float]) -> float:
    ar = params.get("audio_reactive")
    if isinstance(ar, dict):
        if not ar.get("enabled", True):
            return 0.0
        source = str(ar.get("source", "rms"))
        gain = float(ar.get("gain", 1.0))
    else:
        source = "rms"
        gain = 1.0
    base = float(audio_state.get(source, audio_state.get("rms", 0.35)))
    return max(0.0, min(2.5, base * gain))


def frame_phase(frame_idx: int, shot_len: int) -> float:
    if shot_len <= 1:
        return 0.0
    return max(0.0, min(1.0, frame_idx / float(shot_len - 1)))


def smoothstep(u: float) -> float:
    x = max(0.0, min(1.0, u))
    return x * x * (3.0 - 2.0 * x)


@cache
def _exposure_limits(plate: bool):
    """Per-channel legal steps in nonlinear RGB, bounded in BT.709 light too."""
    values = np.arange(256) / 255
    light = np.where(values < 0.081, values / 4.5, ((values + 0.099) / 1.099) ** (1 / 0.45))
    # Photographic highlights need additional headroom. A complete rise
    # and fall can span several individually small camera steps.
    step = 0.009 if plate else 0.059
    limit = 9 if plate else 14
    codes = np.arange(256)
    lower = np.maximum(codes - limit, np.searchsorted(light, light - step))
    upper = np.minimum(codes + limit, np.searchsorted(light, light + step, side="right") - 1)
    return lower.tolist() * 3, upper.tolist() * 3


class StageExposure:
    """Shot-local slew limiter for sequential assembly, before titles and cuts."""

    def __init__(self):
        self.last = None

    def apply(self, rgb: np.ndarray, *, plate: bool) -> np.ndarray:
        img = Image.fromarray(rgb)
        if self.last is not None:
            low, high = _exposure_limits(plate)
            img = ImageChops.lighter(img, self.last.point(low))
            img = ImageChops.darker(img, self.last.point(high))
        self.last = img
        return np.asarray(img)


def resize_rgb_array(arr: np.ndarray, width: int, height: int) -> np.ndarray:
    img = Image.fromarray(arr, mode="RGB")
    if img.size != (width, height):
        img = img.resize((width, height), Image.Resampling.BILINEAR)
    return np.asarray(img, dtype=np.uint8)


def apply_camera_motion(
    rgb: np.ndarray,
    params: dict[str, Any],
    phase: float,
    beat_pulse: float = 0.0,
) -> np.ndarray:
    cam = params.get("camera")
    if not isinstance(cam, dict):
        return rgb
    motion = cam.get("motion", "static")
    amount = float(cam.get("amount", 0.0))
    if motion == "static" or amount <= 1e-4:
        return rgb
    h, w = rgb.shape[:2]
    amt = min(0.45, max(0.0, amount))
    eased = smoothstep(phase)

    if motion == "push_in":
        zoom = 1.0 + amt * eased + 0.015 * beat_pulse
        dx, dy = 0.0, 0.0
    elif motion == "pull_out":
        zoom = 1.0 + amt * (1.0 - eased) + 0.015 * beat_pulse
        dx, dy = 0.0, 0.0
    elif motion == "pan_left":
        zoom = 1.0 + amt
        dx = (0.5 - eased) * amt * 0.85
        dy = 0.0
    elif motion == "pan_right":
        zoom = 1.0 + amt
        dx = (eased - 0.5) * amt * 0.85
        dy = 0.0
    elif motion == "drift":
        zoom = 1.0 + amt * 0.75 + 0.01 * beat_pulse
        dx = math.sin(phase * math.tau * 0.5) * amt * 0.35
        dy = math.cos(phase * math.tau * 0.5) * amt * 0.25
    else:
        return rgb

    crop_w = max(2, round(w / zoom))
    crop_h = max(2, round(h / zoom))
    cx = w * (0.5 + dx)
    cy = h * (0.5 + dy)
    x0 = round(max(0.0, min(w - crop_w, cx - crop_w / 2.0)))
    y0 = round(max(0.0, min(h - crop_h, cy - crop_h / 2.0)))
    img = Image.fromarray(rgb, mode="RGB").crop((x0, y0, x0 + crop_w, y0 + crop_h))
    img = img.resize((w, h), Image.Resampling.BILINEAR)
    return np.asarray(img, dtype=np.uint8)


def apply_post_effects(
    rgb: np.ndarray,
    params: dict[str, Any],
    frame_idx: int,
) -> np.ndarray:
    """Apply optional vignette and deterministic grain (grain defaults to 0.0)."""
    grain = float(params.get("grain", 0.0))
    vignette = float(params.get("vignette", 0.18))
    if grain <= 1e-5 and vignette <= 1e-5:
        return rgb
    h, w = rgb.shape[:2]
    out = rgb.astype(np.float32)
    if vignette > 1e-5:
        yy = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
        xx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
        r2 = np.clip((xx * xx + yy * yy) * 0.5, 0.0, 1.4)
        mask = np.clip(1.0 - vignette * 0.55 * (r2 ** 1.3), 0.35, 1.0)
        out *= mask[:, :, None]
    if grain > 1e-5:
        seed = int(params.get("seed", 0))
        rng = np.random.default_rng((seed * 1000003 + frame_idx * 9176 + 17) & 0xFFFFFFFF)
        # Fast quarter-res tile noise upscaled smoothly or direct int noise
        noise = rng.normal(0.0, grain * 14.0, size=(h, w, 1)).astype(np.float32)
        out += noise
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


def vertical_gradient_field(
    small_w: int,
    small_h: int,
    top_rgb: tuple[int, int, int],
    bottom_rgb: tuple[int, int, int],
) -> np.ndarray:
    t = np.linspace(0.0, 1.0, small_h, dtype=np.float32)[:, None, None]
    c0 = np.array(top_rgb, dtype=np.float32)[None, None, :]
    c1 = np.array(bottom_rgb, dtype=np.float32)[None, None, :]
    grad = c0 * (1.0 - t) + c1 * t
    return np.broadcast_to(grad, (small_h, small_w, 3)).copy()


def load_pil_font(font_path: str | None, size_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if font_path:
        try:
            return ImageFont.truetype(font_path, size=max(12, int(size_px)))
        except OSError:
            pass
    # Try bundled or standard macOS/Linux fallback fonts safely
    candidates = [
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=max(12, int(size_px)))
        except OSError:
            continue
    return ImageFont.load_default(size=max(12, int(size_px)))


def draw_centered_text(
    draw: ImageDraw.ImageDraw,
    center: tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: tuple[int, int, int, int],
    *,
    stroke_width: int = 0,
    stroke_fill: tuple[int, int, int, int] = (0, 0, 0, 200),
) -> tuple[int, int, int, int]:
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke_width)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = center[0] - tw / 2.0 - bbox[0]
    y = center[1] - th / 2.0 - bbox[1]
    draw.text(
        (x, y),
        text,
        font=font,
        fill=fill,
        stroke_width=stroke_width,
        stroke_fill=stroke_fill if stroke_width > 0 else None,
    )
    return (int(x + bbox[0]), int(y + bbox[1]), int(x + bbox[2]), int(y + bbox[3]))


def stage_light(
    rgb: np.ndarray,
    params: dict[str, Any],
    frame_idx: int,
    fps: float,
    template_id: str,
) -> np.ndarray:
    """Travel soft light through the shadows without modulating bright edges."""
    h, w = rgb.shape[:2]
    seed = int(params.get("seed", 0))
    intensity = float(params.get("motion_intensity", 1))
    # Ambient movement has its own clock. Low camera/beat gains should not
    # stop the illumination of the paper, glass or photographic emulsion.
    speed = float(params.get("speed", 1))
    t = frame_idx / fps * min(1.1, 0.85 + 0.15 * speed)
    if template_id == "plate.ken_burns_image":
        # Move the diffuse shafts across bright, nearly uniform skies without
        # increasing their amplitude or driving the camera faster.
        t *= 1.4
    x = np.linspace(-1, 1, 240, dtype="f")[None, :]
    y = np.linspace(-1, 1, 144, dtype="f")[:, None]
    # Preserve the solid emitters and record label. Shimmer behind fine
    # lines becomes a moving edge after 4:2:0 subsampling.
    if template_id == "rhythm.spectrum_bars":
        phase = 6 * np.abs(x) + 2 * np.sin(4 * y + t)
        falloff = np.clip((np.abs(y + 0.03) - 0.19) * 6, 0, 1)
    elif template_id == "rhythm.pulse_rings":
        radius = np.hypot(x * w, y * h) / min(w, h)
        phase = -8 * radius + 1.2 * np.sin(4 * x - t)
        falloff = np.clip((radius - 0.42) * 4, 0, 1)
    elif template_id == "typo.lyric_focus":
        # Reflected light from the turning disc fans over the paper sleeve.
        phase = 5 * x - 3 * y + 1.7 * np.sin(3 * y + t)
        falloff = np.clip((0.81 - y) * 12, 0, 1)
    elif template_id == "rhythm.geometric_tunnel":
        # The hub is lit by its fixed rails, not the moving wall light.
        phase = -10 * np.hypot(x, y + 0.09)
        falloff = np.clip((np.hypot(x * w, (y + 0.09) * h) / min(w, h) - 0.38) * 5, 0, 1)
    else:
        # Let the shafts and grain recede into the foreground. Moving
        # texture under a stationary caption destabilizes fine strokes
        # during inter-frame compression, even on a very slow pan.
        phase = 7 * x + 4 * y + 1.3 * np.cos(4 * x + t)
        foreground = np.clip((y - 0.12) * 4, 0, 1)
        falloff = 1 - 0.80 * foreground * np.exp(-((x / 0.65) ** 4))
    # Large 31-bit seeds otherwise quantize the float32 phase to a constant.
    strength = min(1, 0.85 + 0.15 * intensity) if intensity and speed else 0
    # The record is one continuous performance across section changes.
    offset = 0 if template_id == "typo.lyric_focus" else seed % 4096
    light = 12 * (1 + np.sin(phase + 4.6 * t + offset)) * strength * falloff
    shaft = np.asarray(Image.fromarray(light).resize((w, h), Image.Resampling.BILINEAR))
    # Dust and light shafts belong to the same optional atmosphere.
    if template_id == "plate.ken_burns_image" and not params.get("density", 0.35):
        shaft = 0
    grain = float(params.get("grain", 0.20))
    if grain:
        rng = np.random.default_rng((seed * 1000003 + frame_idx * 9176 + 17) & 0xFFFFFFFF)
        # Bounded, achromatic grain. A perceptual response keeps fine texture
        # at small nonzero settings, with zero still explicitly turning it off.
        noise = rng.uniform(-1, 1, size=(h, w)).astype("f")
        envelope = Image.fromarray(np.broadcast_to(falloff, (144, 240))).resize(
            (w, h), Image.Resampling.BILINEAR
        )
        noise *= np.asarray(envelope)
        shaft = shaft + noise * (6.0 * grain**0.10)
    # Window lights and reflections can stay bright across a long pan.
    # Attenuate moving light on the individual highlight, even if the
    # surrounding exposure meter sees mostly shadow.
    gray = Image.fromarray(rgb).convert("L")
    if template_id == "plate.ken_burns_image":
        weight = np.clip((146 - np.asarray(gray, dtype="f")) / 78, 0.32, 1)
        # Keep the mean exposure as the modulation recedes, so the edges
        # between a lit window and a dark frame retain their local contrast.
        if params.get("density", 0.35):
            mean = Image.fromarray(12 * strength * falloff).resize((w, h), Image.Resampling.BILINEAR)
            light = weight * shaft + (1 - weight) * np.asarray(mean)
        else:
            light = weight * shaft
    else:
        light_meter = gray.resize((120, 72), Image.Resampling.BOX)
        level = np.asarray(light_meter.resize((w, h), Image.Resampling.BILINEAR), dtype="f")
        weight = np.clip((144 - level) / 64, 0, 1)
        if template_id != "rhythm.spectrum_bars":
            pixels = np.asarray(gray, dtype="f")
            weight = np.minimum(weight, np.clip((125 - pixels) / 42, 0, 1))
        light = weight * shaft
    out = rgb.astype("f")
    for channel in range(3):
        out[..., channel] += light
    if template_id != "typo.lyric_focus":
        # Negative fill across the lower foreground keeps the reading area
        # quiet in the design itself, even when the clean version plays alone.
        depth = {
            "rhythm.geometric_tunnel": 0.58,
            "plate.ken_burns_image": 0.60,
        }.get(template_id, 0.28)
        lower = np.clip((y - 0.12) / 0.30, 0, 1)
        shade = 1 - depth * lower**2 * (3 - 2 * lower) * np.exp(-((x / 0.73) ** 6))
        out *= np.asarray(Image.fromarray(shade).resize((w, h), Image.Resampling.BILINEAR))[
            ..., None
        ]
        if template_id == "plate.ken_burns_image":
            np.maximum(out, 11, out=out)
    return np.clip(out, 0, 255).astype("uint8")
