"""Offline MV assembly for local clips, deterministic templates and mixed shots.

Both output roles share the same transitions and static overlays. The final
role also receives the dynamic lyrics layer before encoding and QA.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from collections import Counter
from contextlib import closing, nullcontext
from fractions import Fraction
from itertools import repeat
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from . import budget, ingest_normalizer, media
from .contracts import (
    MAX_TIMELINE_BYTES,
    TEMPLATE_VERSIONS,
    ContractError,
    atomic_write_json,
    effective_lyrics_overlay,
    hybrid_plan_stamp,
    load_contract_json,
    resolve_workspace_relpath,
    sha256_file,
    validate_hybrid_render_job,
    validate_music_timeline,
    validate_workspace_root,
)
from .lyrics_overlay import LyricOverlayEngine, require_lyrics_backend, resolve_font_spec
from .mv_qa import build_render_receipt, empty_qa_block, run_mv_qa
from .mv_templates import RHYTHM_STAGES, SMOOTHED_STAGES, render_template_frame
from .mv_templates._base import StageExposure, smoothstep
from .receipt import utc_now_iso

_SAFE_ID_FALLBACK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_IDEMP_FALLBACK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")


def _dir_size_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                continue
    return total


def _default_thumb_relpath(output_relpath: str) -> str:
    p = Path(output_relpath)
    name = f"{p.stem}_thumb.jpg"
    return name if p.parent == Path(".") else (p.parent / name).as_posix()


def _default_sheet_relpath(output_relpath: str) -> str:
    p = Path(output_relpath)
    name = f"{p.stem}_contact_sheet.jpg"
    return name if p.parent == Path(".") else (p.parent / name).as_posix()


def _resolve_shots(
    job: dict[str, Any],
    timeline: dict[str, Any],
) -> list[dict[str, Any]]:
    """Resolve ``frames`` / ``beat_range`` / ``section_ref`` timing to contiguous frame spans."""
    total_frames = int(timeline["timing"]["total_frames"])
    beats = timeline.get("beats") or []
    sections = {sec["id"]: sec for sec in timeline.get("sections") or []}

    resolved: list[dict[str, Any]] = []
    for shot in job["shots"]:
        sid = str(shot["shot_id"])
        timing = shot["timing"]
        mode = timing["mode"]
        if mode == "frames":
            sf = int(timing["start_frame"])
            ef = int(timing["end_frame"])
        elif mode == "beat_range":
            sb = int(timing["start_beat"])
            eb = int(timing["end_beat"])
            off = int(timing.get("beat_offset_frames", 0))
            if sb >= len(beats):
                raise ContractError(
                    f"shot {sid}: start_beat {sb} out of range (beats={len(beats)})",
                    code="invalid_shot_timing",
                )
            sf = max(0, min(total_frames - 1, int(beats[sb]["frame"]) + off))
            if eb < len(beats):
                ef = max(sf + 1, min(total_frames, int(beats[eb]["frame"]) + off))
            elif eb == len(beats):
                ef = total_frames
            else:
                raise ContractError(
                    f"shot {sid}: end_beat {eb} out of range (beats={len(beats)})",
                    code="invalid_shot_timing",
                )
        elif mode == "section_ref":
            sec = sections.get(timing["section_id"])
            if sec is None:
                raise ContractError(
                    f"shot {sid}: unknown section_id {timing['section_id']!r}",
                    code="invalid_shot_timing",
                )
            s0 = int(sec["start_frame"])
            s1 = int(sec["end_frame"])
            sub_count = int(timing.get("sub_count", 1))
            sub_index = int(timing.get("sub_index", 0))
            span = s1 - s0
            sf = s0 + (span * sub_index) // sub_count
            ef = s0 + (span * (sub_index + 1)) // sub_count
        else:
            raise ContractError(f"shot {sid}: unsupported timing mode {mode!r}", code="invalid_shot_timing")

        if not (0 <= sf < ef <= total_frames):
            raise ContractError(
                f"shot {sid}: resolved range [{sf}, {ef}) outside [0, {total_frames})",
                code="invalid_shot_timing",
            )
        resolved.append(
            {
                "shot_id": sid,
                "start_frame": sf,
                "end_frame": ef,
                "shot": shot,
            }
        )

    # Verify seamless contiguous coverage [0, total_frames)
    expected = 0
    for item in resolved:
        if item["start_frame"] != expected:
            raise ContractError(
                f"shot {item['shot_id']}: timeline gap or overlap at frame {item['start_frame']} "
                f"(expected {expected})",
                code="timeline_coverage_error",
            )
        expected = item["end_frame"]
    if expected != total_frames:
        raise ContractError(
            f"shots end at frame {expected}, expected total_frames={total_frames}",
            code="timeline_coverage_error",
        )
    return resolved


def _build_audio_states(
    timeline: dict[str, Any], shots: list[dict[str, Any]] | None = None
) -> list[dict[str, float]]:
    """Precompute per-frame audio features (rms, onset, beat_pulse, low/mid/high)."""
    fps = int(timeline["timing"]["fps"])
    total_frames = int(timeline["timing"]["total_frames"])
    ec = timeline["energy_curve"]
    step_ms = int(ec["step_ms"])
    vals = ec["values"]
    onsets = ec.get("onset_strength") or vals
    bands = ec.get("band_energy") or {"low": vals, "mid": vals, "high": vals}
    beat_times_ms = [int(b["time_ms"]) for b in timeline.get("beats") or []]

    states: list[dict[str, float]] = []
    b_ptr = 0
    for frame in range(total_frames):
        t_ms = float(Fraction(frame * 1000, fps))
        idx = min(len(vals) - 1, max(0, round(t_ms / step_ms)))
        while b_ptr + 1 < len(beat_times_ms) and beat_times_ms[b_ptr + 1] <= t_ms:
            b_ptr += 1
        beat_pulse = 0.0
        if beat_times_ms:
            dt = t_ms - beat_times_ms[b_ptr]
            if 0.0 <= dt <= 350.0:
                beat_pulse = math.exp(-dt / 110.0)
        states.append(
            {
                "rms": float(vals[idx]),
                "onset": float(onsets[min(idx, len(onsets) - 1)]),
                "beat_pulse": float(beat_pulse),
                "low": float(bands["low"][min(idx, len(bands["low"]) - 1)]),
                "mid": float(bands["mid"][min(idx, len(bands["mid"]) - 1)]),
                "high": float(bands["high"][min(idx, len(bands["high"]) - 1)]),
            }
        )
    # Evaluate the EMA at a fixed time constant across both delivery rates.
    # Pre-integration keeps a random seek independent of render order.
    decay = [(0.8 ** (30 / fps), False)] * total_frames
    for item in shots or ():
        shot = item["shot"]
        smoothing = 0.0
        if shot.get("template_id") in SMOOTHED_STAGES:
            smoothing = float(shot["params"].get("audio_reactive", {}).get("smoothing", 0.8))
        rhythm = shot.get("template_id") in RHYTHM_STAGES
        if rhythm:
            smoothing = max(0.9, smoothing)
        start, end = item["start_frame"], item["end_frame"]
        decay[start:end] = [(smoothing ** (30 / fps), rhythm)] * (end - start)
    travel = 0.0
    previous = states[0]
    limit = 0.045 * 30 / fps
    for index, (state, (factor, rhythm)) in enumerate(zip(states, decay, strict=True)):
        for key, value in state.items():
            if rhythm:
                delta = (value - previous[key]) * (1 - factor)
                state[key] = previous[key] + min(limit, max(-limit, delta))
            else:
                state[key] = previous[key] * factor + value * (1 - factor)
        state["fps"] = fps
        state["track_frame"] = index
        state["track_progress"] = index / max(1, total_frames - 1)
        state["travel"] = travel
        travel += (0.72 + 0.4 * state["rms"] + 0.55 * state["beat_pulse"]) / fps
        previous = state
    return states


def _blend_transition(
    prev_rgb: np.ndarray,
    cur_rgb: np.ndarray,
    *,
    kind: str,
    progress: float,
) -> np.ndarray:
    """Blend outgoing previous-shot frame into incoming current-shot frame."""
    u = smoothstep(progress)
    if kind == "dissolve":
        out = prev_rgb.astype(np.float32) * (1.0 - u) + cur_rgb.astype(np.float32) * u
        return np.clip(out, 0.0, 255.0).astype(np.uint8)
    if kind == "fade_black":
        # Keep dip floor lightly lifted (~20 luma) to avoid tripping black-frame QA on short dips
        floor = np.full_like(prev_rgb, 20, dtype=np.float32)
        if u < 0.5:
            a = u * 2.0
            out = prev_rgb.astype(np.float32) * (1.0 - a) + floor * a
        else:
            a = (u - 0.5) * 2.0
            out = floor * (1.0 - a) + cur_rgb.astype(np.float32) * a
        return np.clip(out, 0.0, 255.0).astype(np.uint8)
    if kind == "ink":
        h, w = cur_rgb.shape[:2]
        xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
        yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        wave = 0.08 * np.sin(yy * math.tau * 3.0) + 0.05 * np.cos(xx * math.tau * 2.0)
        mask = np.clip((u * 1.25 - (xx + wave) * 0.95) * 5.0, 0.0, 1.0)[:, :, None]
        out = prev_rgb.astype(np.float32) * (1.0 - mask) + cur_rgb.astype(np.float32) * mask
        return np.clip(out, 0.0, 255.0).astype(np.uint8)
    if kind == "mist":
        h, w = cur_rgb.shape[:2]
        yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        mask = np.clip((u * 1.3 - yy * 0.85) * 3.2, 0.0, 1.0)[:, :, None]
        veil = math.sin(u * math.pi) * 0.25
        blended = prev_rgb.astype(np.float32) * (1.0 - mask) + cur_rgb.astype(np.float32) * mask
        out = blended * (1.0 - veil) + 215.0 * veil
        return np.clip(out, 0.0, 255.0).astype(np.uint8)
    return cur_rgb


def _composite_rgba_overlay(rgb: np.ndarray, overlay_rgba: np.ndarray) -> np.ndarray:
    alpha = overlay_rgba[:, :, 3:4].astype(np.float32) / 255.0
    fg = overlay_rgba[:, :, :3].astype(np.float32)
    bg = rgb.astype(np.float32)
    return np.clip(fg * alpha + bg * (1.0 - alpha), 0.0, 255.0).astype(np.uint8)


def _start_mp4_encoder(
    *,
    output_path: Path,
    audio_path: Path,
    width: int,
    height: int,
    fps: int,
    total_frames: int,
    crf: int,
    audio_bitrate_kbps: int,
    plan_stamp: str,
) -> tuple[subprocess.Popen[bytes], Any]:
    binary = shutil.which("ffmpeg")
    if not binary:
        raise ContractError("ffmpeg not found on PATH", code="ffmpeg_missing")

    target_samples = round(Fraction(total_frames * 48000, fps))
    audio_filter = f"aresample=48000,apad=whole_len={target_samples},atrim=end_sample={target_samples}"
    cmd = [
        binary,
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-xerror",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "wav,flac,mp3",
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-vf",
        "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-x264-params",
        "colormatrix=bt709:colorprim=bt709:transfer=bt709",
        "-r",
        str(fps),
        "-fps_mode",
        "cfr",
        "-af",
        audio_filter,
        "-c:a",
        "aac",
        "-b:a",
        f"{audio_bitrate_kbps}k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-metadata",
        f"comment={plan_stamp}",
        "-movie_timescale",
        "48000",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    stderr_file = tempfile.TemporaryFile()  # noqa: SIM115 - owned by _finish_encoder
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=stderr_file,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return proc, stderr_file


def _finish_encoder(proc: subprocess.Popen[bytes], stderr_file: Any, label: str) -> None:
    try:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
        rc = proc.wait(timeout=media._active_timeout())
        stderr_file.seek(0)
        err = stderr_file.read().decode("utf-8", "replace")
        if rc != 0:
            raise ContractError(
                f"{label} ffmpeg encode failed (rc={rc}): {err[-800:]}",
                code="ffmpeg_encode_failed",
            )
    finally:
        stderr_file.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _verify_encoded_video(path: Path, expected_stamp: str, *, fps: int, frames: int) -> None:
    """Reject swapped outputs or missing BT.709 metadata before publication."""
    info = json.loads(media._run(
        "ffprobe", "-protocol_whitelist", "file", "-f", "mov", "-select_streams", "v:0",
        "-show_entries", "format_tags=comment:stream=pix_fmt,color_space,color_primaries,"
        "color_transfer,sample_aspect_ratio,avg_frame_rate,r_frame_rate,nb_frames",
        "-of", "json", str(path),
    ))
    if info.get("format", {}).get("tags", {}).get("comment") != expected_stamp:
        raise ContractError(f"{path.name}: wrong role stamp", code="plan_stamp_mismatch")
    streams = info.get("streams", [])
    if not streams or streams[0].get("pix_fmt") != "yuv420p" or any(
        streams[0].get(field) != "bt709"
        for field in ("color_space", "color_primaries", "color_transfer")
    ):
        raise ContractError(f"{path.name}: expected BT.709 yuv420p", code="video_format_mismatch")
    video = streams[0]
    if (
        video.get("sample_aspect_ratio") != "1:1"
        or video.get("nb_frames") != str(frames)
        or video.get("avg_frame_rate") != f"{fps}/1"
        or video.get("r_frame_rate") != f"{fps}/1"
    ):
        raise ContractError(f"{path.name}: incorrect SAR, rate or length", code="video_format_mismatch")


def _save_preview_image(image: Image.Image, target_path: Path, *, quality: int) -> None:
    """Save preview thumbnail or contact sheet using the true format of its file suffix."""
    suffix = target_path.suffix.lower()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".png":
        image.save(target_path, format="PNG")
    elif suffix in (".jpg", ".jpeg"):
        image.save(target_path, format="JPEG", quality=quality)
    elif suffix == ".webp":
        image.save(target_path, format="WEBP", quality=quality)
    else:
        raise ContractError(
            f"unsupported preview image suffix: {suffix!r}",
            code="unsupported_preview_format",
        )


def _write_preview_images(
    *,
    thumb_frame: np.ndarray,
    sheet_samples: list[tuple[str, np.ndarray]],
    thumb_path: Path,
    sheet_path: Path,
    width: int,
    height: int,
) -> None:
    # Preview thumbnail (scaled cleanly preserving aspect)
    thumb_w = 640 if width >= height else 360
    thumb_h = 360 if width >= height else 640
    thumb_img = Image.fromarray(thumb_frame, mode="RGB").resize(
        (thumb_w, thumb_h), Image.Resampling.BILINEAR
    )
    _save_preview_image(thumb_img, thumb_path, quality=88)

    # Contact sheet grid (up to 16 sampled shots)
    if not sheet_samples:
        sheet_samples = [("shot_00", thumb_frame)]
    samples = sheet_samples[:16]
    cols = min(4, len(samples))
    rows = math.ceil(len(samples) / float(cols))
    tile_w = 320 if width >= height else 180
    tile_h = 180 if width >= height else 320
    pad = 8
    sheet = Image.new("RGB", (cols * tile_w + (cols + 1) * pad, rows * tile_h + (rows + 1) * pad), (18, 20, 28))
    draw = ImageDraw.Draw(sheet)
    for idx, (label, rgb) in enumerate(samples):
        r, c = divmod(idx, cols)
        x = pad + c * (tile_w + pad)
        y = pad + r * (tile_h + pad)
        tile = Image.fromarray(rgb, mode="RGB").resize((tile_w, tile_h), Image.Resampling.BILINEAR)
        sheet.paste(tile, (x, y))
        draw.rectangle((x, y, x + min(tile_w, 110), y + 20), fill=(10, 12, 18))
        draw.text((x + 6, y + 4), label[:14], fill=(235, 240, 250))
    _save_preview_image(sheet, sheet_path, quality=86)


def _probe_audio_stream_spec(audio_path: Path) -> tuple[int, int]:
    """Return ``(sample_rate_hz, total_samples)`` of a local workspace audio file."""
    if audio_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wav:
                return int(wav.getframerate()), int(wav.getnframes())
        except (wave.Error, OSError) as exc:
            raise ContractError(
                f"unreadable WAV input {audio_path.name}: {exc}",
                code="audio_probe_failed",
            ) from exc
    info = json.loads(
        media._run(
            "ffprobe",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            "wav,flac,mp3",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate,duration_ts,nb_frames,duration",
            "-of",
            "json",
            str(audio_path),
        )
    )
    streams = info.get("streams") or []
    if not streams:
        raise ContractError(f"audio input {audio_path.name} has no audio stream", code="audio_probe_failed")
    s0 = streams[0]
    sr_raw = s0.get("sample_rate")
    if not sr_raw or not str(sr_raw).isdigit():
        raise ContractError(f"unable to read sample_rate for {audio_path.name}", code="audio_probe_failed")
    sr = int(sr_raw)
    if s0.get("duration_ts") is not None and str(s0["duration_ts"]).isdigit():
        total_samples = int(s0["duration_ts"])
    elif s0.get("duration") is not None:
        total_samples = round(float(s0["duration"]) * sr)
    else:
        raise ContractError(f"unable to read sample count for {audio_path.name}", code="audio_probe_failed")
    return sr, total_samples


def _safe_meta_from_raw(raw_job: Any) -> dict[str, Any]:
    job_id = "unknown"
    project_id = "unknown"
    idempotency_key = "unknown-job-key"
    render_mode = "code_motion"
    paid = False
    threshold_ms = 80
    lyric_mode = "overlay_layer"
    if isinstance(raw_job, dict):
        if isinstance(raw_job.get("job_id"), str) and _SAFE_ID_FALLBACK_RE.fullmatch(raw_job["job_id"]):
            job_id = raw_job["job_id"]
        if isinstance(raw_job.get("project_id"), str) and _SAFE_ID_FALLBACK_RE.fullmatch(raw_job["project_id"]):
            project_id = raw_job["project_id"]
        if isinstance(raw_job.get("idempotency_key"), str) and _IDEMP_FALLBACK_RE.fullmatch(raw_job["idempotency_key"]):
            idempotency_key = raw_job["idempotency_key"]
        if raw_job.get("render_mode") in ("code_motion", "ai_video", "hybrid_composite"):
            render_mode = raw_job["render_mode"]
        if type(raw_job.get("paid")) is bool:
            paid = raw_job["paid"]
        qp = raw_job.get("qa_policy")
        if isinstance(qp, dict) and type(qp.get("max_cut_beat_offset_ms")) is int and qp["max_cut_beat_offset_ms"] >= 1:
            threshold_ms = qp["max_cut_beat_offset_ms"]
        lo = raw_job.get("lyrics_overlay")
        if isinstance(lo, dict) and lo.get("mode") in ("overlay_layer", "ass_burnin", "none"):
            lyric_mode = lo["mode"]
    return {
        "job_id": job_id,
        "project_id": project_id,
        "idempotency_key": idempotency_key,
        "render_mode": render_mode,
        "paid": paid,
        "threshold_ms": threshold_ms,
        "lyric_mode": lyric_mode,
    }


def hybrid_render(
    workspace: str | Path,
    job_relpath: str,
    receipt_relpath: str,
) -> dict[str, Any]:
    """Execute an offline ``hybrid_render_job.v1`` and always emit a v1 receipt."""
    started_at = utc_now_iso()
    t0 = time.monotonic()

    root = validate_workspace_root(workspace)

    def _receipt_path() -> Path:
        return resolve_workspace_relpath(
            root, receipt_relpath, must_exist=False, expect_file=True, extensions=(".json",)
        )

    receipt_path = _receipt_path()
    layout_rel = Path(receipt_relpath).with_name("lyrics_layouts.v1.json").as_posix()

    def _layout_path() -> Path:
        return resolve_workspace_relpath(root, layout_rel, must_exist=False)

    raw_job: Any = None
    job_sha: str | None = None
    timeline_sha: str | None = None
    input_digests: dict[str, str] = {}
    templates_used: list[dict[str, Any]] = []
    peak_temp_mb = 0.0
    temp_cleaned = True
    temp_dir: Path | None = None

    def _emit_failure(
        code: str,
        message: str,
        *,
        next_action: str = "fix_job_input",
        retryable: bool = False,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        nonlocal temp_cleaned, peak_temp_mb
        if temp_dir is not None and temp_dir.exists():
            peak_temp_mb = max(peak_temp_mb, _dir_size_bytes(temp_dir) / (1024.0 * 1024.0))
            shutil.rmtree(temp_dir, ignore_errors=True)
            temp_cleaned = not temp_dir.exists()
        meta = _safe_meta_from_raw(raw_job)
        err_item: dict[str, Any] = {
            "code": code,
            "severity": "blocker",
            "message": message[:1000],
            "retryable": retryable,
        }
        if detail:
            err_item["detail"] = detail
        elapsed_ms = round((time.monotonic() - t0) * 1000.0)
        receipt = build_render_receipt(
            job_id=meta["job_id"],
            project_id=meta["project_id"],
            idempotency_key=meta["idempotency_key"],
            input_job_sha256=job_sha,
            timeline_sha256=timeline_sha,
            render_mode=meta["render_mode"],
            paid=False,  # Offline runtime never executes paid rendering
            status="failed",
            started_at=started_at,
            next_action=next_action,
            errors=[err_item],
            artifacts=[],
            media_probe=None,
            qa=empty_qa_block(threshold_ms=meta["threshold_ms"], lyric_mode=meta["lyric_mode"]),
            templates_used=templates_used,
            input_digests=input_digests,
            render_elapsed_ms=elapsed_ms,
            peak_temp_disk_mb=peak_temp_mb,
            temp_cache_cleaned=temp_cleaned,
        )
        atomic_write_json(_receipt_path(), receipt)
        return receipt

    try:
        job_path = resolve_workspace_relpath(
            root, job_relpath, must_exist=True, expect_file=True, extensions=(".json",)
        )
        raw_job, job_sha = load_contract_json(job_path)
        input_digests["job"] = job_sha

        # Fail-closed check for paid=true before full schema error aggregation
        if isinstance(raw_job, dict) and raw_job.get("paid") is True:
            return _emit_failure(
                "paid_mode_forbidden",
                "Offline AVS kernel forbids paid=true render jobs.",
                next_action="set_paid_false",
            )

        # Fail-closed P1-1 check: code_motion forbids prerendered_clip
        if (
            isinstance(raw_job, dict)
            and raw_job.get("render_mode") == "code_motion"
            and isinstance(raw_job.get("shots"), list)
        ):
            for shot in raw_job["shots"]:
                if isinstance(shot, dict) and shot.get("kind") == "prerendered_clip":
                    return _emit_failure(
                        "code_motion_forbids_prerendered_clip",
                        f"Shot {shot.get('shot_id', '?')} uses kind='prerendered_clip' "
                        "which is forbidden when render_mode=='code_motion'.",
                        next_action="switch_to_template_or_hybrid_composite",
                    )

        # Preserve actionable error codes for invalid clip spans and template versions.
        if isinstance(raw_job, dict) and isinstance(raw_job.get("shots"), list):
            for shot in raw_job["shots"]:
                if not isinstance(shot, dict):
                    continue
                if shot.get("kind") == "prerendered_clip":
                    start, end = shot.get("in_frame"), shot.get("out_frame")
                    if type(start) is int and type(end) is int and end <= start:
                        return _emit_failure(
                            "prerendered_clip_frame_out_of_bounds",
                            f"Shot {shot.get('shot_id', '?')}: out_frame must exceed in_frame",
                        )
                elif shot.get("kind") == "template":
                    tid = shot.get("template_id")
                    tv = shot.get("template_version")
                    if tid in TEMPLATE_VERSIONS and tv != TEMPLATE_VERSIONS[tid]:
                        return _emit_failure(
                            "unsupported_template_version",
                            f"Shot {shot.get('shot_id', '?')} requests template {tid}@{tv!r}, "
                            f"but registered version is {TEMPLATE_VERSIONS[tid]!r}.",
                            next_action="pin_supported_template_version",
                        )

        job_check = validate_hybrid_render_job(raw_job, allow_paid=False)
        if not job_check["ok"]:
            return _emit_failure(
                "job_validation_failed",
                "Invalid hybrid_render_job.v1: " + "; ".join(job_check["errors"][:5]),
                next_action="fix_job_contract",
            )
        job: dict[str, Any] = raw_job
        if job["render_mode"] == "ai_video" and any(
            s["kind"] != "prerendered_clip" for s in job["shots"]
        ):
            return _emit_failure("ai_video_requires_clips", "ai_video accepts only local video shots")
        lyrics_spec = effective_lyrics_overlay(job)

        # Fail-closed lyrics backend probe early (e.g. libass_unavailable)
        require_lyrics_backend(lyrics_spec["mode"])

        # Resolve and hash-verify inputs: audio + music_timeline
        audio_in = job["inputs"]["audio"]
        audio_path = resolve_workspace_relpath(
            root,
            audio_in["relpath"],
            must_exist=True,
            expect_file=True,
            extensions=(".wav", ".flac", ".mp3"),
        )
        actual_audio_sha = sha256_file(audio_path)
        if actual_audio_sha != audio_in["sha256"]:
            return _emit_failure(
                "asset_hash_mismatch",
                f"Audio input SHA-256 mismatch for {audio_in['relpath']}",
                next_action="refresh_input_digests",
            )
        input_digests["audio"] = actual_audio_sha

        tl_in = job["inputs"]["music_timeline"]
        tl_path = resolve_workspace_relpath(
            root, tl_in["relpath"], must_exist=True, expect_file=True, extensions=(".json",)
        )
        timeline, actual_tl_sha = load_contract_json(tl_path, max_bytes=MAX_TIMELINE_BYTES)
        timeline_sha = actual_tl_sha
        if actual_tl_sha != tl_in["sha256"]:
            return _emit_failure(
                "asset_hash_mismatch",
                f"music_timeline SHA-256 mismatch for {tl_in['relpath']}",
                next_action="refresh_input_digests",
            )
        input_digests["music_timeline"] = actual_tl_sha

        tl_check = validate_music_timeline(timeline)
        if not tl_check["ok"]:
            return _emit_failure(
                "timeline_validation_failed",
                "Invalid music_timeline.v1: " + "; ".join(tl_check["errors"][:5]),
                next_action="regenerate_music_timeline",
            )

        # P1-2: Cross-bind 48 kHz master audio to music_timeline.audio
        expected_norm_sha = str(timeline["audio"]["normalized_sha256"])
        if actual_audio_sha != expected_norm_sha:
            return _emit_failure(
                "audio_timeline_mismatch",
                "inputs.audio.sha256 does not match music_timeline.audio.normalized_sha256; "
                "re-run music-analyze or reference the normalized 48 kHz WAV.",
                next_action="use_normalized_timeline_audio",
            )
        actual_sr, actual_samples = _probe_audio_stream_spec(audio_path)
        if actual_sr != 48000:
            return _emit_failure(
                "audio_sample_rate_mismatch",
                f"inputs.audio sample rate is {actual_sr} Hz, expected 48000 Hz.",
                next_action="normalize_audio_to_48khz",
            )
        expected_samples = int(timeline["audio"]["total_samples"])
        if actual_samples != expected_samples:
            return _emit_failure(
                "audio_sample_count_mismatch",
                f"inputs.audio has {actual_samples} samples, expected "
                f"music_timeline.audio.total_samples={expected_samples}.",
                next_action="regenerate_music_timeline",
            )

        out_spec = job["output_spec"]
        fps = int(out_spec["fps"])
        width = int(out_spec["width"])
        height = int(out_spec["height"])
        total_frames = int(timeline["timing"]["total_frames"])
        if int(timeline["timing"]["fps"]) != fps:
            return _emit_failure(
                "fps_mismatch",
                f"output_spec.fps ({fps}) does not match music_timeline.timing.fps "
                f"({timeline['timing']['fps']})",
                next_action="align_timeline_fps",
            )

        # Resolve and hash-verify all declared workspace assets
        asset_paths: dict[str, Path] = {}
        for entry in job["assets"]:
            aid = str(entry["asset_id"])
            apath = resolve_workspace_relpath(
                root, entry["relpath"], must_exist=True, expect_file=True
            )
            asha = sha256_file(apath)
            if asha != entry["sha256"]:
                return _emit_failure(
                    "asset_hash_mismatch",
                    f"Asset {aid} ({entry['relpath']}) SHA-256 mismatch",
                    next_action="refresh_asset_digests",
                )
            asset_paths[aid] = apath
            input_digests[f"asset:{aid}"] = asha

        # Resolve outputs safely inside workspace
        final_rel = str(out_spec["output_relpath"])
        final_out_path = resolve_workspace_relpath(
            root, final_rel, must_exist=False, expect_file=True, extensions=(".mp4",)
        )
        clean_rel: str | None = out_spec.get("clean_output_relpath")
        clean_out_path: Path | None = None
        if clean_rel is not None:
            clean_out_path = resolve_workspace_relpath(
                root, clean_rel, must_exist=False, expect_file=True, extensions=(".mp4",)
            )
        thumb_rel = out_spec.get("preview_thumbnail_relpath") or _default_thumb_relpath(final_rel)
        sheet_rel = out_spec.get("preview_sheet_relpath") or _default_sheet_relpath(final_rel)
        thumb_out_path = resolve_workspace_relpath(
            root,
            thumb_rel,
            must_exist=False,
            expect_file=True,
            extensions=(".png", ".jpg", ".jpeg", ".webp"),
        )
        sheet_out_path = resolve_workspace_relpath(
            root,
            sheet_rel,
            must_exist=False,
            expect_file=True,
            extensions=(".png", ".jpg", ".jpeg", ".webp"),
        )

        outputs = [final_out_path, thumb_out_path, sheet_out_path]
        if clean_out_path is not None:
            outputs.append(clean_out_path)
        names = {str(p).casefold() for p in outputs}
        if len(names) != len(outputs) or any(str(p).casefold() in names for p in asset_paths.values()):
            return _emit_failure("output_path_collision", "Outputs must differ from assets and each other")

        # Disk & start budget check
        disk_budget_mb = int(job["qa_policy"]["disk_budget_mb"])
        free_bytes = shutil.disk_usage(root).free
        if free_bytes < disk_budget_mb * 1024 * 1024:
            return _emit_failure(
                "disk_budget_exceeded",
                f"Available disk ({free_bytes // (1024 * 1024)} MiB) below disk_budget_mb ({disk_budget_mb} MiB)",
                next_action="free_disk_space",
                retryable=True,
            )
        budget.require_start_budget(
            budget.existing_budget_anchor(final_out_path),
            width=width,
            height=height,
            fps=fps,
            frames=total_frames,
            audio_seconds=total_frames / float(fps),
            jobs=1,
            cache_enabled=False,
            stage="final",
        )

        # Resolve shots contiguously across [0, total_frames)
        resolved_shots = _resolve_shots(job, timeline)

        # Validate the complete CFR source before starting either encoder. Count
        # only once when multiple shots refer to the same verified asset.
        counts: dict[Path, int] = {}
        clip_indices: dict[str, list[int]] = {}
        for item in resolved_shots:
            shot = item["shot"]
            if shot["kind"] == "prerendered_clip":
                path = asset_paths[shot["asset_id"]]
                if path not in counts:
                    counts[path] = ingest_normalizer.count_frames(path, fps)
                clip_indices[item["shot_id"]] = ingest_normalizer.frame_indices(
                    shot, counts[path], item["end_frame"] - item["start_frame"]
                )

        # Record template usage counts
        tpl_counts: Counter[tuple[str, str]] = Counter()
        for item in resolved_shots:
            shot = item["shot"]
            if shot["kind"] == "template":
                tpl_counts[(str(shot["template_id"]), str(shot["template_version"]))] += 1
        templates_used = [
            {"template_id": tid, "template_version": tver, "shot_count": cnt}
            for (tid, tver), cnt in sorted(tpl_counts.items())
        ]

        # Prepare lyrics overlay engine & safe margin pre-evaluation
        custom_font_path: Path | None = None
        if lyrics_spec.get("font_family") == "CustomAssetFont":
            faid = lyrics_spec.get("font_asset_id")
            if faid not in asset_paths:
                return _emit_failure(
                    "font_asset_missing",
                    f"Declared font_asset_id {faid!r} not found in assets",
                    next_action="fix_font_asset",
                )
            custom_font_path = asset_paths[faid]

        lyrics_engine = LyricOverlayEngine(
            width=width,
            height=height,
            fps=fps,
            lyrics_lines=timeline.get("lyrics", {}).get("lines") or [],
            overlay_spec=lyrics_spec,
            custom_font_path=custom_font_path,
        )
        lyric_safe_margin = lyrics_engine.evaluate_safe_margins()
        layouts = lyrics_engine.export_layouts()
        if layouts is not None:
            destination = _layout_path()
            if any(
                str(destination).casefold() == str(p).casefold()
                for p in (receipt_path, job_path, tl_path, *asset_paths.values())
            ):
                return _emit_failure("output_path_collision", "Lyric sidecar overlaps another file")
            if destination.exists():
                existing, _ = load_contract_json(destination, max_bytes=MAX_TIMELINE_BYTES)
                if (
                    not isinstance(existing, dict)
                    or existing.get("schema_version") != layouts["schema_version"]
                ):
                    return _emit_failure(
                        "output_path_collision", "Unrelated file at lyric sidecar path"
                    )

        # Shared CJK font path for typo.* templates
        typo_font_path_obj, _, _ = resolve_font_spec(
            str(lyrics_spec.get("font_family", "PingFang SC")),
            custom_font_path=custom_font_path,
        )
        typo_font_path = str(typo_font_path_obj) if typo_font_path_obj else None

        # Preload static plate & overlay images
        loaded_plates: dict[str, Image.Image] = {}
        loaded_overlays: dict[str, np.ndarray] = {}
        for entry in job["assets"]:
            aid = str(entry["asset_id"])
            if entry["kind"] in ("image", "overlay_image"):
                with Image.open(asset_paths[aid]) as im:
                    if entry["kind"] == "image":
                        loaded_plates[aid] = im.convert("RGB")
                    # Also keep RGBA resized copy if used in overlay_asset_ids
                    loaded_overlays[aid] = np.asarray(
                        im.convert("RGBA").resize((width, height), Image.Resampling.BILINEAR),
                        dtype=np.uint8,
                    )

        # Precompute per-frame audio features & plan stamp
        audio_states = _build_audio_states(timeline, resolved_shots)
        final_stamp = hybrid_plan_stamp("final_mv", input_digests)
        clean_stamp = hybrid_plan_stamp("clean_mv", input_digests)

        # Create isolated temp staging directory inside workspace (cleaned on completion)
        cleanup_temp = bool(job["qa_policy"].get("cleanup_temp_cache", True))
        temp_dir = Path(tempfile.mkdtemp(prefix=".avs_hybrid_tmp_", dir=str(root)))
        stage_final = temp_dir / "final_mv.mp4"
        stage_clean = temp_dir / "clean_mv.mp4" if clean_out_path is not None else None
        stage_thumb = temp_dir / f"preview_thumbnail{thumb_out_path.suffix.lower()}"
        stage_sheet = temp_dir / f"contact_sheet{sheet_out_path.suffix.lower()}"

        crf = int(out_spec.get("crf", 16))
        abr = int(out_spec.get("audio_bitrate_kbps", 192))

        # Single-pass dual encoder: clean_mv (before lyrics) + final_mv (after lyrics)
        final_proc, final_err = _start_mp4_encoder(
            output_path=stage_final,
            audio_path=audio_path,
            width=width,
            height=height,
            fps=fps,
            total_frames=total_frames,
            crf=crf,
            audio_bitrate_kbps=abr,
            plan_stamp=final_stamp,
        )
        clean_proc = None
        clean_err = None
        try:
            if stage_clean is not None:
                clean_proc, clean_err = _start_mp4_encoder(
                    output_path=stage_clean,
                    audio_path=audio_path,
                    width=width,
                    height=height,
                    fps=fps,
                    total_frames=total_frames,
                    crf=crf,
                    audio_bitrate_kbps=abr,
                    plan_stamp=clean_stamp,
                )

            thumb_target_frame = min(total_frames - 1, round(total_frames * 0.35))
            thumb_frame: np.ndarray | None = None
            sheet_samples: list[tuple[str, np.ndarray]] = []
            prev_tail_frame: np.ndarray | None = None

            assert final_proc.stdin is not None
            for shot_idx, item in enumerate(resolved_shots):
                sid = item["shot_id"]
                shot = item["shot"]
                sf = item["start_frame"]
                ef = item["end_frame"]
                shot_len = ef - sf
                mid_local = shot_len // 2

                tr = shot.get("transition_in") or {"kind": "cut", "frames": 0}
                tr_kind = str(tr.get("kind", "cut"))
                tr_frames = int(tr.get("frames", 0))
                if shot_idx == 0 and tr_kind != "fade_black":
                    tr_kind = "cut"
                    tr_frames = 0
                if tr_frames >= shot_len:
                    tr_frames = max(0, shot_len - 1)

                overlay_ids = shot.get("overlay_asset_ids") or []
                exposure = StageExposure()
                last_shot_rgb: np.ndarray | None = None

                if shot["kind"] == "prerendered_clip":
                    source = closing(ingest_normalizer.clip_frames(
                        asset_paths[shot["asset_id"]], shot, clip_indices[sid],
                        width=width, height=height, fps=fps, temp_dir=temp_dir,
                        budget_bytes=disk_budget_mb * 1024 * 1024,
                    ))
                else:
                    source = nullcontext(repeat(None, shot_len))

                with source as frames:
                    for local_idx, source_frame in zip(range(shot_len), frames, strict=True):
                        global_frame = sf + local_idx
                        astate = audio_states[global_frame]
                        if lyrics_spec["mode"] != "none" and lyrics_engine.laid_out:
                            astate["center_lyrics"] = lyrics_engine.position == "middle_center"

                        if source_frame is None:
                            plate_img = None
                            pid = shot["params"].get("plate_asset_id")
                            if pid:
                                plate_img = loaded_plates.get(pid)
                            rgb = render_template_frame(
                                shot["template_id"],
                                width=width,
                                height=height,
                                frame_idx=local_idx,
                                shot_len=shot_len,
                                params=shot["params"],
                                audio_state=astate,
                                plate_image=plate_img,
                                font_path=typo_font_path,
                                exposure=exposure,
                            )
                        else:
                            rgb = source_frame

                        # Apply static RGBA asset overlays (part of base visual before lyrics)
                        for oid in overlay_ids:
                            ov = loaded_overlays.get(oid)
                            if ov is not None:
                                rgb = _composite_rgba_overlay(rgb, ov)

                        # Apply incoming shot transition over opening tr_frames
                        if tr_kind != "cut" and tr_frames >= 2 and local_idx < tr_frames:
                            prog = (local_idx + 1) / float(tr_frames + 1)
                            outgoing = prev_tail_frame if prev_tail_frame is not None else np.full_like(rgb, 20)
                            rgb = _blend_transition(outgoing, rgb, kind=tr_kind, progress=prog)

                        last_shot_rgb = rgb

                        # Split 1: Clean MV (before lyrics overlay)
                        if clean_proc is not None and clean_proc.stdin is not None:
                            clean_proc.stdin.write(rgb.tobytes())

                        # Split 2: Final MV (with Pillow RGBA dynamic bilingual lyrics overlay)
                        final_rgb = lyrics_engine.composite_on_rgb(rgb, global_frame)
                        final_proc.stdin.write(final_rgb.tobytes())

                        if global_frame == thumb_target_frame:
                            thumb_frame = final_rgb.copy()
                        if source_frame is not None and local_idx == shot_len - 1:
                            # Sample before the generator releases its rewind spool.
                            peak_temp_mb = max(peak_temp_mb, _dir_size_bytes(temp_dir) / (1024 * 1024))
                        if local_idx == mid_local and len(sheet_samples) < 16:
                            sheet_samples.append((sid, final_rgb.copy()))

                prev_tail_frame = last_shot_rgb

            _finish_encoder(final_proc, final_err, "final_mv")
            if clean_proc is not None and clean_err is not None:
                _finish_encoder(clean_proc, clean_err, "clean_mv")
        except BaseException:
            for p, ef_handle in ((final_proc, final_err), (clean_proc, clean_err)):
                if p is not None:
                    if p.stdin and not p.stdin.closed:
                        try:
                            p.stdin.close()
                        except OSError:
                            pass
                    if p.poll() is None:
                        p.kill()
                        p.wait()
                if ef_handle is not None:
                    ef_handle.close()
            raise

        _verify_encoded_video(stage_final, final_stamp, fps=fps, frames=total_frames)
        if stage_clean is not None:
            _verify_encoded_video(stage_clean, clean_stamp, fps=fps, frames=total_frames)
        for aid, path in asset_paths.items():
            if path in counts and sha256_file(path) != input_digests[f"asset:{aid}"]:
                return _emit_failure("asset_hash_mismatch", f"Asset changed during render: {path.name}")

        # Generate preview thumbnail and contact sheet from captured frames
        if thumb_frame is None:
            thumb_frame = sheet_samples[0][1] if sheet_samples else np.full((height, width, 3), 32, dtype=np.uint8)
        _write_preview_images(
            thumb_frame=thumb_frame,
            sheet_samples=sheet_samples,
            thumb_path=stage_thumb,
            sheet_path=stage_sheet,
            width=width,
            height=height,
        )

        # Measure peak temporary disk usage BEFORE moving outputs & cleanup
        peak_temp_mb = max(peak_temp_mb, _dir_size_bytes(temp_dir) / (1024.0 * 1024.0))

        # Publish artifacts atomically into declared workspace output paths
        for path in outputs:
            resolve_workspace_relpath(root, path.relative_to(root).as_posix(), must_exist=False)
        _receipt_path()
        final_out_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage_final, final_out_path)
        artifacts: list[dict[str, Any]] = [
            {
                "role": "final_mv",
                "relpath": final_rel,
                "size_bytes": int(final_out_path.stat().st_size),
                "sha256": sha256_file(final_out_path),
                "plan_stamp": final_stamp,
            }
        ]
        if stage_clean is not None and clean_out_path is not None and clean_rel is not None:
            clean_out_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage_clean, clean_out_path)
            artifacts.append(
                {
                    "role": "clean_mv",
                    "relpath": clean_rel,
                    "size_bytes": int(clean_out_path.stat().st_size),
                    "sha256": sha256_file(clean_out_path),
                    "plan_stamp": clean_stamp,
                }
            )
        thumb_out_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage_thumb, thumb_out_path)
        artifacts.append(
            {
                "role": "preview_thumbnail",
                "relpath": thumb_rel,
                "size_bytes": int(thumb_out_path.stat().st_size),
                "sha256": sha256_file(thumb_out_path),
            }
        )
        sheet_out_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage_sheet, sheet_out_path)
        artifacts.append(
            {
                "role": "contact_sheet",
                "relpath": sheet_rel,
                "size_bytes": int(sheet_out_path.stat().st_size),
                "sha256": sha256_file(sheet_out_path),
            }
        )

        # Clean up temporary working directory if requested (default true)
        if cleanup_temp:
            shutil.rmtree(temp_dir, ignore_errors=False)
            temp_cleaned = not temp_dir.exists()
        else:
            temp_cleaned = False

        # Run full M6 QA gate on published final_mv
        media_probe, qa = run_mv_qa(
            mp4_path=final_out_path,
            job=job,
            timeline=timeline,
            resolved_shots=resolved_shots,
            lyric_safe_margin=lyric_safe_margin,
            compute_pcm_sha256=True,
        )

        for item in resolved_shots:
            if item["shot"].get("mute_source_audio") is False:
                qa["unchecked"].append(f"{item['shot_id']}: source audio ignored, master only")

        elapsed_ms = round((time.monotonic() - t0) * 1000.0)
        if qa["verify_ok"] and qa["beat_cut_sync"]["pass"] and not qa["rework_shots"]:
            status = "ok"
            next_action = None
            errors: list[dict[str, Any]] = []
        else:
            status = "needs_review"
            if not qa["beat_cut_sync"]["pass"]:
                next_action = "rework_offbeat_shots"
            elif qa["lyric_safe_margin"].get("pass") is False:
                next_action = "fix_lyric_overflow"
            else:
                next_action = "rework_flagged_shots"
            errors = [
                {
                    "code": rw["reasons"][0],
                    "severity": rw["severity"],
                    "message": rw["detail"],
                    "retryable": False,
                    "shot_id": rw["shot_id"],
                }
                for rw in qa["rework_shots"]
            ]

        receipt = build_render_receipt(
            job_id=str(job["job_id"]),
            project_id=str(job["project_id"]),
            idempotency_key=str(job["idempotency_key"]),
            input_job_sha256=job_sha,
            timeline_sha256=timeline_sha,
            render_mode=str(job["render_mode"]),
            paid=False,
            status=status,
            started_at=started_at,
            next_action=next_action,
            errors=errors,
            artifacts=artifacts,
            media_probe=media_probe,
            qa=qa,
            templates_used=templates_used,
            input_digests=input_digests,
            render_elapsed_ms=elapsed_ms,
            peak_temp_disk_mb=peak_temp_mb,
            temp_cache_cleaned=temp_cleaned,
        )
        if layouts is not None:
            atomic_write_json(_layout_path(), layouts)
        atomic_write_json(_receipt_path(), receipt)
        return receipt

    except ContractError as exc:
        return _emit_failure(exc.code, str(exc), next_action="fix_job_input")
    except budget.BudgetError as exc:
        return _emit_failure("budget_gate_failed", str(exc), next_action="free_resources", retryable=True)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _emit_failure("render_failed", str(exc), next_action="inspect_render_error")
