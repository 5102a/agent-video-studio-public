"""80ms beat-cut sync hard-gate QA, media probing, and receipt assembly (M6).

Emits strictly validated ``render_artifact_receipt.v1`` documents with exit code
binding: ``0=ok``, ``1=failed``, ``2=needs_review``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import platform
import re
import shutil
import subprocess
import tempfile
import threading
from fractions import Fraction
from operator import sub
from pathlib import Path
from typing import Any

from . import media
from .contracts import (
    RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
    ContractError,
    validate_render_artifact_receipt,
)
from .mv_templates import TEMPLATE_CATALOG_VERSION
from .receipt import detect_tool_versions, utc_now_iso

AVS_VERSION = "0.1.0.dev0"
_SCAN_SIDE = 48
_SILENCE_EVENT_RE = re.compile(r"lavfi\.silence_(start|end)=(\S+)")


def probe_media(mp4_path: Path, *, compute_pcm_sha256: bool = True) -> dict[str, Any]:
    """Probe MP4 video/audio streams, EBU R128 loudness, and optional PCM SHA-256."""
    info = json.loads(
        media._run(
            "ffprobe",
            "-protocol_whitelist",
            "file",
            "-f",
            "mov",
            "-count_frames",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(mp4_path),
        )
    )
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise ContractError("rendered MP4 has no video stream", code="probe_no_video")

    nb_frames_raw = video.get("nb_read_frames") or video.get("nb_frames")
    if not nb_frames_raw or not str(nb_frames_raw).isdigit():
        raise ContractError("unable to determine video frame count", code="probe_no_frames")
    frame_count = int(nb_frames_raw)

    avg_rate_str = video.get("avg_frame_rate") or video.get("r_frame_rate") or "24/1"
    avg_fps = float(Fraction(avg_rate_str))
    fps_int = max(1, round(avg_fps))

    dur_raw = video.get("duration") or info.get("format", {}).get("duration")
    if dur_raw is not None:
        duration_ms = max(1, round(float(dur_raw) * 1000.0))
    else:
        duration_ms = max(1, round(Fraction(frame_count * 1000, fps_int)))

    # Measure EBU R128 loudness & optional PCM SHA-256 on audio stream
    integrated_lufs: float | None = None
    true_peak_dbtp: float | None = None
    pcm_sha256: str | None = None
    if audio is not None:
        try:
            ebur_raw = media._run(
                "ffmpeg",
                "-nostdin",
                "-xerror",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov",
                "-i",
                str(mp4_path),
                "-map",
                "0:a:0",
                "-af",
                "apad=pad_dur=0.1,ebur128=metadata=1:peak=true,ametadata=mode=print:file=-",
                "-f",
                "null",
                "-",
            )
            i_vals = re.findall(rb"(?m)^lavfi\.r128\.I=([-\d.]+)", ebur_raw)
            peaks = re.findall(rb"(?m)^lavfi\.r128\.true_peaks_ch\d+=([\d.]+)", ebur_raw)
            lvl = float(i_vals[-2]) if len(i_vals) >= 5 else (float(i_vals[-1]) if i_vals else None)
            if lvl is not None and math.isfinite(lvl) and -70.0 <= lvl <= 0.0:
                integrated_lufs = round(lvl, 3)
            pk = max((float(p) for p in peaks), default=0.0)
            if pk > 0.0:
                dbtp = 20.0 * math.log10(pk)
                if math.isfinite(dbtp):
                    true_peak_dbtp = max(-96.0, min(6.0, round(dbtp, 3)))
        except (OSError, ValueError, subprocess.SubprocessError):
            integrated_lufs = true_peak_dbtp = None

        if compute_pcm_sha256:
            try:
                pcm_bytes = media._run(
                    "ffmpeg",
                    "-nostdin",
                    "-xerror",
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    "mov",
                    "-i",
                    str(mp4_path),
                    "-map",
                    "0:a:0",
                    "-ac",
                    "2",
                    "-ar",
                    "48000",
                    "-c:a",
                    "pcm_s16le",
                    "-f",
                    "s16le",
                    "-",
                )
                pcm_sha256 = hashlib.sha256(pcm_bytes).hexdigest()
            except (OSError, ValueError, subprocess.SubprocessError):
                pcm_sha256 = None

    def _opt_str(val: Any) -> str | None:
        if isinstance(val, str) and val and val != "unknown":
            return val[:32]
        return None

    return {
        "frame_count": frame_count,
        "fps_int": fps_int,
        "avg_fps": round(avg_fps, 4),
        "width": int(video["width"]),
        "height": int(video["height"]),
        "duration_ms": duration_ms,
        "video_codec": str(video.get("codec_name", "unknown"))[:32],
        "audio_codec": _opt_str(audio.get("codec_name")) if audio else None,
        "audio_sample_rate_hz": (
            int(audio["sample_rate"]) if audio and str(audio.get("sample_rate", "")).isdigit() else None
        ),
        "audio_channels": int(audio["channels"]) if audio and audio.get("channels") is not None else None,
        "pix_fmt": str(video.get("pix_fmt", "unknown"))[:32],
        "color_space": _opt_str(video.get("color_space")),
        "color_primaries": _opt_str(video.get("color_primaries")),
        "color_transfer": _opt_str(video.get("color_transfer")),
        "integrated_lufs": integrated_lufs,
        "true_peak_dbtp": true_peak_dbtp,
        "pcm_sha256": pcm_sha256,
    }


def evaluate_beat_cut_sync(
    resolved_shots: list[dict[str, Any]],
    beats: list[dict[str, Any]],
    *,
    fps: int,
    threshold_ms: int = 80,
) -> dict[str, Any]:
    """Evaluate every non-initial shot cut against the nearest detected music beat."""
    threshold = max(1, int(threshold_ms))
    if len(resolved_shots) <= 1 or not beats:
        return {
            "threshold_ms": threshold,
            "cuts_evaluated": 0,
            "max_offset_ms": None,
            "mean_offset_ms": None,
            "p95_offset_ms": None,
            "pass": True,
            "outliers": [],
        }

    offsets: list[int] = []
    outliers: list[dict[str, Any]] = []
    for shot in resolved_shots[1:]:
        cut_frame = int(shot["start_frame"])
        cut_ms = round(Fraction(cut_frame * 1000, fps))
        nearest = min(beats, key=lambda b: abs(cut_ms - int(b["time_ms"])))
        offset_ms = int(abs(cut_ms - int(nearest["time_ms"])))
        offsets.append(offset_ms)
        if offset_ms > threshold:
            outliers.append(
                {
                    "shot_id": str(shot["shot_id"]),
                    "cut_frame": cut_frame,
                    "nearest_beat_frame": int(nearest["frame"]),
                    "offset_ms": offset_ms,
                }
            )

    sorted_off = sorted(offsets)
    p95_idx = min(len(sorted_off) - 1, max(0, math.ceil(0.95 * len(sorted_off)) - 1))
    return {
        "threshold_ms": threshold,
        "cuts_evaluated": len(offsets),
        "max_offset_ms": int(max(offsets)),
        "mean_offset_ms": round(sum(offsets) / float(len(offsets))),
        "p95_offset_ms": int(sorted_off[p95_idx]),
        "pass": len(outliers) == 0,
        "outliers": outliers,
    }


def _mad_bytes(a: bytes, b: bytes) -> float:
    if a == b:
        return 0.0
    return sum(map(abs, map(sub, a, b))) / float(len(a))


def _scan_video_anomalies(
    mp4_path: Path,
    resolved_shots: list[dict[str, Any]],
    *,
    fps: int,
    expected_frames: int,
    qa_policy: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Stream 48x48 gray frames in O(1) memory to detect black, freeze, and flash frames."""
    black_luma_max = float(qa_policy.get("black_frame_luma_max", 16.0))
    max_consec_black = int(qa_policy.get("max_consecutive_black_frames", 12))
    freeze_mad_max = float(qa_policy.get("freeze_frame_mad_max", 0.5))
    max_freeze_ms = int(qa_policy.get("max_freeze_ms", 2500))
    flash_step_mad = float(qa_policy.get("flash_step_mad", 32.0))
    flash_return_mad = 8.0

    binary = shutil.which("ffmpeg")
    if not binary:
        raise ContractError("ffmpeg not found on PATH", code="ffmpeg_missing")

    size = _SCAN_SIDE * _SCAN_SIDE
    timeout = media._active_timeout()
    cmd = [
        binary,
        "-v",
        "error",
        "-nostdin",
        "-xerror",
        "-protocol_whitelist",
        "file",
        "-f",
        "mov",
        "-i",
        str(mp4_path),
        "-map",
        "0:v:0",
        "-vf",
        f"scale={_SCAN_SIDE}:{_SCAN_SIDE}:flags=area",
        "-fps_mode",
        "passthrough",
        "-frames:v",
        str(expected_frames),
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]

    cut_frames = {int(s["start_frame"]) for s in resolved_shots[1:]}
    shot_by_index: list[str] = []
    for s in resolved_shots:
        shot_by_index.extend([str(s["shot_id"])] * max(0, int(s["end_frame"]) - int(s["start_frame"])))

    black_runs: list[list[int]] = []
    black_start: int | None = None
    black_count = 0

    freeze_count = 0
    max_freeze_run_ms = 0
    freeze_shot_ids: list[str] = []
    freeze_run_start: int | None = None

    flash_frames: list[int] = []

    prev2: bytes | None = None
    prev: bytes | None = None
    prev_mad: float | None = None

    timed_out = threading.Event()
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err_file,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def _expire() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(timeout, _expire)
        timer.daemon = True
        timer.start()
        try:
            assert proc.stdout is not None
            for idx in range(expected_frames):
                chunks: list[bytes] = []
                rem = size
                while rem > 0:
                    buf = proc.stdout.read(rem)
                    if not buf:
                        break
                    chunks.append(buf)
                    rem -= len(buf)
                cur = b"".join(chunks)
                if len(cur) != size:
                    break

                # Black frame check
                mean_luma = sum(cur) / float(size)
                if mean_luma <= black_luma_max:
                    black_count += 1
                    if black_start is None:
                        black_start = idx
                elif black_start is not None:
                    black_runs.append([black_start, idx])
                    black_start = None

                # Freeze & flash checks
                if prev is not None:
                    step = _mad_bytes(prev, cur)
                    if idx not in cut_frames and step <= freeze_mad_max:
                        if freeze_run_start is None:
                            freeze_run_start = idx - 1
                    else:
                        if freeze_run_start is not None:
                            run_frames = idx - freeze_run_start
                            run_ms = round(Fraction(run_frames * 1000, fps))
                            if run_ms >= max_freeze_ms:
                                freeze_count += 1
                                max_freeze_run_ms = max(max_freeze_run_ms, run_ms)
                                sid = shot_by_index[freeze_run_start] if freeze_run_start < len(shot_by_index) else None
                                if sid and sid not in freeze_shot_ids:
                                    freeze_shot_ids.append(sid)
                            freeze_run_start = None

                    if idx >= 2 and prev2 is not None and prev_mad is not None:
                        center = idx - 1
                        if (
                            center not in cut_frames
                            and idx not in cut_frames
                            and min(prev_mad, step) >= flash_step_mad
                            and _mad_bytes(prev2, cur) <= flash_return_mad
                        ):
                            flash_frames.append(center)
                    prev_mad = step
                prev2, prev = prev, cur

            proc.stdout.close()
            proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if timed_out.is_set():
            raise subprocess.TimeoutExpired(cmd, timeout)

    if black_start is not None:
        black_runs.append([black_start, expected_frames])
    if freeze_run_start is not None:
        run_frames = expected_frames - freeze_run_start
        run_ms = round(Fraction(run_frames * 1000, fps))
        if run_ms >= max_freeze_ms:
            freeze_count += 1
            max_freeze_run_ms = max(max_freeze_run_ms, run_ms)
            sid = shot_by_index[freeze_run_start] if freeze_run_start < len(shot_by_index) else None
            if sid and sid not in freeze_shot_ids:
                freeze_shot_ids.append(sid)

    max_consec_found = max((r[1] - r[0] for r in black_runs), default=0)
    flagged_black_runs = [r for r in black_runs if (r[1] - r[0]) > max_consec_black]

    black_report = {
        "detected": len(flagged_black_runs) > 0,
        "count": black_count,
        "max_consecutive": max_consec_found,
        "ranges": flagged_black_runs,
    }
    freeze_report = {
        "detected": freeze_count > 0,
        "count": freeze_count,
        "max_duration_ms": max_freeze_run_ms,
        "shot_ids": freeze_shot_ids,
    }
    flash_report = {
        "detected": len(flash_frames) > 0,
        "count": len(flash_frames),
        "frames": flash_frames,
    }
    return black_report, freeze_report, flash_report


def _scan_silence_gaps(
    mp4_path: Path,
    *,
    duration_ms: int,
    qa_policy: dict[str, Any],
) -> dict[str, Any]:
    db_thresh = float(qa_policy.get("silence_db_threshold", -60.0))
    max_sil_ms = int(qa_policy.get("max_silence_ms", 3000))
    dur_s = max(0.1, max_sil_ms / 1000.0)
    ranges_ms: list[list[int]] = []
    try:
        raw = media._run(
            "ffmpeg",
            "-nostdin",
            "-xerror",
            "-protocol_whitelist",
            "file",
            "-f",
            "mov",
            "-i",
            str(mp4_path),
            "-map",
            "0:a:0",
            "-af",
            f"silencedetect=n={db_thresh:.1f}dB:d={dur_s:.3f},ametadata=mode=print:file=-",
            "-f",
            "null",
            "-",
        )
        start_s: float | None = None
        for line in raw.decode("utf-8", "replace").splitlines():
            m = _SILENCE_EVENT_RE.fullmatch(line.strip())
            if not m:
                continue
            edge, val = m.groups()
            if edge == "start":
                start_s = float(val)
            elif edge == "end" and start_s is not None:
                s_ms = max(0, round(start_s * 1000.0))
                e_ms = min(duration_ms, max(s_ms + 1, round(float(val) * 1000.0)))
                if e_ms - s_ms >= max_sil_ms:
                    ranges_ms.append([s_ms, e_ms])
                start_s = None
        if start_s is not None:
            s_ms = max(0, round(start_s * 1000.0))
            e_ms = max(s_ms + 1, duration_ms)
            if e_ms - s_ms >= max_sil_ms:
                ranges_ms.append([s_ms, e_ms])
    except (OSError, ValueError, subprocess.SubprocessError):
        logging.getLogger(__name__).debug("Silence scan unavailable", exc_info=True)

    max_found = max((r[1] - r[0] for r in ranges_ms), default=0)
    return {
        "detected": len(ranges_ms) > 0,
        "count": len(ranges_ms),
        "max_duration_ms": max_found,
        "ranges_ms": ranges_ms,
    }


def _shots_overlapping_frames(
    resolved_shots: list[dict[str, Any]], start_f: int, end_f: int
) -> list[dict[str, Any]]:
    return [
        s
        for s in resolved_shots
        if int(s["start_frame"]) < end_f and int(s["end_frame"]) > start_f
    ]


def run_mv_qa(
    *,
    mp4_path: Path,
    job: dict[str, Any],
    timeline: dict[str, Any],
    resolved_shots: list[dict[str, Any]],
    lyric_safe_margin: dict[str, Any],
    compute_pcm_sha256: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run full media probe + 80ms beat sync + anomaly scan + rework shot aggregation."""
    out_spec = job["output_spec"]
    qa_policy = job["qa_policy"]
    fps = int(out_spec["fps"])
    expected_frames = int(timeline["timing"]["total_frames"])

    probe = probe_media(mp4_path, compute_pcm_sha256=compute_pcm_sha256)
    beat_sync = evaluate_beat_cut_sync(
        resolved_shots,
        timeline.get("beats") or [],
        fps=fps,
        threshold_ms=int(qa_policy.get("max_cut_beat_offset_ms", 80)),
    )
    black_rep, freeze_rep, flash_rep = _scan_video_anomalies(
        mp4_path,
        resolved_shots,
        fps=fps,
        expected_frames=min(expected_frames, probe["frame_count"]),
        qa_policy=qa_policy,
    )
    silence_rep = _scan_silence_gaps(
        mp4_path,
        duration_ms=probe["duration_ms"],
        qa_policy=qa_policy,
    )

    shot_map = {str(s["shot_id"]): s for s in resolved_shots}
    rework_acc: dict[str, dict[str, Any]] = {}

    def _flag(shot_id: str, reason: str, severity: str, detail: str) -> None:
        s = shot_map.get(shot_id)
        if s is None:
            return
        entry = rework_acc.setdefault(
            shot_id,
            {
                "shot_id": shot_id,
                "severity": severity,
                "reasons": [],
                "frame_range": [int(s["start_frame"]), int(s["end_frame"])],
                "details": [],
            },
        )
        if severity == "blocker":
            entry["severity"] = "blocker"
        if reason not in entry["reasons"]:
            entry["reasons"].append(reason)
        entry["details"].append(detail)

    for ol in beat_sync["outliers"]:
        _flag(
            ol["shot_id"],
            "beat_sync_exceeded",
            "blocker",
            f"Cut at frame {ol['cut_frame']} is {ol['offset_ms']} ms from beat frame "
            f"{ol['nearest_beat_frame']} (> {beat_sync['threshold_ms']} ms)",
        )

    for r in black_rep["ranges"]:
        for s in _shots_overlapping_frames(resolved_shots, r[0], r[1]):
            _flag(
                str(s["shot_id"]),
                "black_frame",
                "blocker",
                f"Consecutive black frames [{r[0]}, {r[1]})",
            )

    for sid in freeze_rep["shot_ids"]:
        _flag(
            sid,
            "freeze_frame",
            "blocker",
            f"Freeze hold exceeded {qa_policy.get('max_freeze_ms', 2500)} ms",
        )

    for fr in flash_rep["frames"]:
        for s in _shots_overlapping_frames(resolved_shots, fr, fr + 1):
            _flag(
                str(s["shot_id"]),
                "flash_frame",
                "blocker",
                f"Single-frame flash spike at frame {fr}",
            )

    for sr in silence_rep["ranges_ms"]:
        sf = round(Fraction(sr[0] * fps, 1000))
        ef = max(sf + 1, round(Fraction(sr[1] * fps, 1000)))
        for s in _shots_overlapping_frames(resolved_shots, sf, ef):
            _flag(
                str(s["shot_id"]),
                "silence_gap",
                "warning",
                f"Audio silence gap [{sr[0]}, {sr[1]}] ms",
            )

    require_lyric_margin = bool(qa_policy.get("require_lyric_safe_margin", True))
    if require_lyric_margin and lyric_safe_margin.get("checked") and lyric_safe_margin.get("pass") is False:
        overflow_ids = set(lyric_safe_margin.get("overflow_line_ids") or [])
        for line in timeline.get("lyrics", {}).get("lines", []):
            if line.get("id") in overflow_ids:
                for s in _shots_overlapping_frames(
                    resolved_shots, int(line["start_frame"]), int(line["end_frame"])
                ):
                    _flag(
                        str(s["shot_id"]),
                        "lyric_overflow",
                        "blocker",
                        f"Lyric line {line['id']} overflowed safe margin",
                    )

    rework_shots: list[dict[str, Any]] = []
    for shot in resolved_shots:
        sid = str(shot["shot_id"])
        if sid in rework_acc:
            item = rework_acc[sid]
            rework_shots.append(
                {
                    "shot_id": item["shot_id"],
                    "severity": item["severity"],
                    "reasons": item["reasons"],
                    "frame_range": item["frame_range"],
                    "detail": "; ".join(item["details"])[:512],
                }
            )

    spec_match = (
        probe["width"] == int(out_spec["width"])
        and probe["height"] == int(out_spec["height"])
        and probe["fps_int"] == fps
        and probe["frame_count"] == expected_frames
        and probe["video_codec"] == "h264"
        and probe["pix_fmt"] == "yuv420p"
        and probe["audio_codec"] == "aac"
        and probe["audio_sample_rate_hz"] == 48000
    )
    lyric_ok = (not require_lyric_margin) or (lyric_safe_margin.get("pass") is not False)
    verify_ok = spec_match and beat_sync["pass"] and lyric_ok and len(rework_shots) == 0

    unchecked = ["creative_approval", "real_time_listening_review"]
    if not lyric_safe_margin.get("checked"):
        unchecked.append("lyric_safe_margin: mode=none")

    qa = {
        "verify_ok": verify_ok,
        "beat_cut_sync": beat_sync,
        "anomalies": {
            "black_frames": black_rep,
            "freeze_frames": freeze_rep,
            "silence_gaps": silence_rep,
            "flash_frames": flash_rep,
        },
        "lyric_safe_margin": lyric_safe_margin,
        "unchecked": unchecked,
        "rework_shots": rework_shots,
    }
    return probe, qa


def empty_qa_block(
    *,
    threshold_ms: int = 80,
    lyric_mode: str = "overlay_layer",
) -> dict[str, Any]:
    return {
        "verify_ok": False,
        "beat_cut_sync": {
            "threshold_ms": max(1, int(threshold_ms)),
            "cuts_evaluated": 0,
            "max_offset_ms": None,
            "mean_offset_ms": None,
            "p95_offset_ms": None,
            "pass": False,
            "outliers": [],
        },
        "anomalies": {
            "black_frames": {"detected": False, "count": 0, "max_consecutive": 0, "ranges": []},
            "freeze_frames": {"detected": False, "count": 0, "max_duration_ms": 0, "shot_ids": []},
            "silence_gaps": {"detected": False, "count": 0, "max_duration_ms": 0, "ranges_ms": []},
            "flash_frames": {"detected": False, "count": 0, "frames": []},
        },
        "lyric_safe_margin": {
            "checked": False,
            "mode": lyric_mode if lyric_mode in ("overlay_layer", "ass_burnin", "none") else "overlay_layer",
            "pass": None,
            "min_horizontal_margin_ratio": None,
            "min_vertical_margin_ratio": None,
            "overflow_line_ids": [],
        },
        "unchecked": ["render_not_completed"],
        "rework_shots": [],
    }


def build_render_receipt(
    *,
    job_id: str,
    project_id: str,
    idempotency_key: str,
    input_job_sha256: str | None,
    timeline_sha256: str | None,
    render_mode: str,
    paid: bool,
    status: str,
    started_at: str,
    finished_at: str | None = None,
    next_action: str | None = None,
    errors: list[dict[str, Any]] | None = None,
    artifacts: list[dict[str, Any]] | None = None,
    media_probe: dict[str, Any] | None = None,
    qa: dict[str, Any] | None = None,
    templates_used: list[dict[str, Any]] | None = None,
    input_digests: dict[str, str] | None = None,
    render_elapsed_ms: int = 0,
    peak_temp_disk_mb: float = 0.0,
    temp_cache_cleaned: bool = True,
) -> dict[str, Any]:
    """Assemble and strictly validate a ``render_artifact_receipt.v1`` document."""
    exit_map = {"ok": 0, "failed": 1, "needs_review": 2}
    if status not in exit_map:
        raise ContractError(f"invalid receipt status: {status!r}", code="invalid_status")

    versions = detect_tool_versions(("python", "ffmpeg", "ffprobe"))
    receipt: dict[str, Any] = {
        "schema_version": RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
        "job_id": job_id,
        "project_id": project_id,
        "idempotency_key": idempotency_key,
        "input_job_sha256": input_job_sha256,
        "timeline_sha256": timeline_sha256,
        "render_mode": render_mode,
        "paid": paid,
        "status": status,
        "exit_code": exit_map[status],
        "started_at": started_at,
        "finished_at": finished_at or utc_now_iso(),
        "next_action": next_action,
        "errors": list(errors or []),
        "artifacts": list(artifacts or []),
        "media_probe": media_probe,
        "qa": qa if qa is not None else empty_qa_block(),
        "reproducibility": {
            "avs_version": AVS_VERSION,
            "template_catalog_version": TEMPLATE_CATALOG_VERSION,
            "templates_used": list(templates_used or []),
            "input_digests": dict(input_digests or {}),
            "ffmpeg_version": versions.get("ffmpeg", "unavailable"),
            "ffprobe_version": versions.get("ffprobe", "unavailable"),
            "python_version": versions.get("python", platform.python_version()),
            "platform": f"{platform.system().lower()}-{platform.machine().lower()}"[:64],
            "render_elapsed_ms": max(0, int(render_elapsed_ms)),
            "peak_temp_disk_mb": round(max(0.0, float(peak_temp_disk_mb)), 3),
            "temp_cache_cleaned": bool(temp_cache_cleaned),
        },
    }
    check = validate_render_artifact_receipt(receipt)
    if not check["ok"]:
        raise ContractError(
            "receipt validation failed: " + "; ".join(check["errors"]),
            code="receipt_validation_failed",
            errors=check["errors"],
        )
    return receipt
