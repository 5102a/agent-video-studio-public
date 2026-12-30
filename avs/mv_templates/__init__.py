"""Strict 14-template deterministic offline MV visual engine (Mode B)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

from ..contracts import TEMPLATE_ALLOWLIST, TEMPLATE_VERSIONS, ContractError
from ._base import (
    TEMPLATE_CATALOG_VERSION,
    TEMPLATE_VERSION,
    StageExposure,
    apply_camera_motion,
    apply_post_effects,
    frame_phase,
    stage_light,
)
from .atmos import (
    render_horizon_mist,
    render_ink_wash_flow,
    render_rain_glass_bokeh,
    render_soft_organic_gradient,
    render_starfield_drift,
)
from .plate import render_ken_burns_image
from .rhythm import (
    render_geometric_tunnel,
    render_glitch_beat,
    render_particle_burst,
    render_pulse_rings,
    render_spectrum_bars,
    render_synthwave_grid,
)
from .typo import opening_card, render_kinetic_title, render_lyric_focus

RHYTHM_STAGES = frozenset(
    {
        "rhythm.spectrum_bars",
        "rhythm.pulse_rings",
        "rhythm.geometric_tunnel",
    }
)
SMOOTHED_STAGES = RHYTHM_STAGES | {"typo.lyric_focus"}


_REGISTRY: dict[str, Callable[..., np.ndarray]] = {
    "atmos.starfield_drift": render_starfield_drift,
    "atmos.horizon_mist": render_horizon_mist,
    "atmos.ink_wash_flow": render_ink_wash_flow,
    "atmos.rain_glass_bokeh": render_rain_glass_bokeh,
    "atmos.soft_organic_gradient": render_soft_organic_gradient,
    "rhythm.spectrum_bars": render_spectrum_bars,
    "rhythm.pulse_rings": render_pulse_rings,
    "rhythm.particle_burst": render_particle_burst,
    "rhythm.geometric_tunnel": render_geometric_tunnel,
    "rhythm.synthwave_grid": render_synthwave_grid,
    "rhythm.glitch_beat": render_glitch_beat,
    "typo.kinetic_title": render_kinetic_title,
    "typo.lyric_focus": render_lyric_focus,
    "plate.ken_burns_image": render_ken_burns_image,
}

assert tuple(_REGISTRY.keys()) == TEMPLATE_ALLOWLIST, "Template registry drifted from allowlist"
assert all(TEMPLATE_VERSIONS[tid] == TEMPLATE_VERSION for tid in TEMPLATE_ALLOWLIST), (
    "Template versions drifted from contracts"
)


def list_templates() -> list[dict[str, str]]:
    """Return metadata for all 14 allowlisted deterministic templates."""
    return [
        {"template_id": tid, "template_version": TEMPLATE_VERSION, "family": tid.split(".", 1)[0]}
        for tid in TEMPLATE_ALLOWLIST
    ]


def render_template_frame(
    template_id: str,
    *,
    width: int,
    height: int,
    frame_idx: int,
    shot_len: int,
    params: dict[str, Any],
    audio_state: dict[str, float] | None = None,
    plate_image: Image.Image | None = None,
    font_path: str | None = None,
    exposure: StageExposure | None = None,
) -> np.ndarray:
    """Render one deterministic RGB uint8 (H, W, 3) frame for an allowlisted template."""
    fn = _REGISTRY.get(template_id)
    if fn is None:
        raise ContractError(
            f"template_id not in 14-template allowlist: {template_id!r}",
            code="unknown_template_id",
        )
    if type(width) is not int or type(height) is not int or width < 2 or height < 2:
        raise ContractError("invalid output dimensions", code="invalid_dimensions")
    if type(frame_idx) is not int or frame_idx < 0:
        raise ContractError("frame_idx must be a non-negative integer", code="invalid_frame_idx")
    if type(shot_len) is not int or shot_len < 1:
        raise ContractError("shot_len must be a positive integer", code="invalid_shot_len")

    state = dict(
        audio_state
        or {"rms": 0.4, "onset": 0.3, "beat_pulse": 0.2, "low": 0.4, "mid": 0.4, "high": 0.3}
    )
    if template_id in SMOOTHED_STAGES and not params.get("audio_reactive", {}).get("enabled", True):
        state = {
            k: v
            for k, v in state.items()
            if k in {"fps", "track_frame", "track_progress", "center_lyrics"}
        }
    if template_id == "plate.ken_burns_image":
        rgb = fn(width, height, frame_idx, shot_len, params, state, plate_image=plate_image)
        # plate template applies its own Ken Burns camera motion directly in source coordinates
    elif template_id in ("typo.kinetic_title", "typo.lyric_focus"):
        rgb = fn(width, height, frame_idx, shot_len, params, state, font_path=font_path)
        rgb = apply_camera_motion(
            rgb, params, frame_phase(frame_idx, shot_len), float(state.get("beat_pulse", 0.0))
        )
    else:
        rgb = fn(width, height, frame_idx, shot_len, params, state)
        if template_id not in RHYTHM_STAGES:
            rgb = apply_camera_motion(
                rgb, params, frame_phase(frame_idx, shot_len), float(state.get("beat_pulse", 0.0))
            )

    if template_id in SMOOTHED_STAGES or template_id == "plate.ken_burns_image":
        if template_id in SMOOTHED_STAGES and min(width, height) >= 720:
            rgb = np.asarray(Image.fromarray(rgb).filter(ImageFilter.GaussianBlur(0.68)))
        light_frame = (
            state.get("track_frame", frame_idx) if template_id == "typo.lyric_focus" else frame_idx
        )
        rgb = stage_light(rgb, params, light_frame, state.get("fps", 30), template_id)
        rgb = apply_post_effects(rgb, {**params, "grain": 0}, frame_idx)
        if exposure is not None and (
            template_id in RHYTHM_STAGES or template_id == "plate.ken_burns_image"
        ):
            rgb = exposure.apply(rgb, plate=template_id == "plate.ken_burns_image")
        rgb = opening_card(rgb, params, frame_idx, shot_len, state.get("fps", 30), font_path)
    else:
        rgb = apply_post_effects(rgb, params, frame_idx)
    if rgb.shape != (height, width, 3) or rgb.dtype != np.uint8:
        raise RuntimeError(
            f"template {template_id} returned invalid frame buffer shape={rgb.shape}"
        )
    return rgb


__all__ = [
    "TEMPLATE_CATALOG_VERSION",
    "TEMPLATE_VERSION",
    "list_templates",
    "render_template_frame",
]
