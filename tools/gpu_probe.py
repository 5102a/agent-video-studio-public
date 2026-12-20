"""Independent, opt-in GPU/NVENC encoder experiment for AVS.

This tool never changes AVS' default render path. It builds one synthetic,
lossless FFV1 reference clip (testsrc2 + color + sine), encodes the same
source with libx264 and/or h264_nvenc, then probes and decodes each result.
NVENC is optional: missing hardware, driver, encoder or unsupported pixel
format is reported as an unavailable experiment while the CPU golden path
continues to run.

Example:
    python -B tools/gpu_probe.py --encoder both --seconds 2 --width 640 \
        --height 360 --out outputs/okr01/gpu-probe/run-20261219-a
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path
from typing import Any

ENCODERS = ("libx264", "h264_nvenc")
SCHEMA = "avs-gpu-probe-v1"
SWEETSPOT_PIX_FMT = "yuv420p"
EXPERIMENT_NOTES = (
    "Experiment only. This tool does not integrate NVENC into avs.media and "
    "does not alter any default AVS encoding or output contract."
)


class ProbeError(ValueError):
    """A user-facing validation or probe error."""


def _no_window() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _run(command: list[str], *, timeout: int = 300) -> tuple[subprocess.CompletedProcess[bytes], float]:
    start = time.perf_counter()
    proc = subprocess.run(
        [str(part) for part in command],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=timeout,
        creationflags=_no_window(),
    )
    return proc, round(time.perf_counter() - start, 6)


def _version_line(tool: str) -> str:
    binary = shutil.which(tool)
    if not binary:
        raise ProbeError(f"{tool} not found on PATH")
    proc, _ = _run([binary, "-version"], timeout=30)
    if proc.returncode != 0 or not proc.stdout:
        raise ProbeError(
            f"{tool} -version failed: {proc.stderr.decode('utf-8', 'replace')[-500:]}"
        )
    return proc.stdout.decode("utf-8", "replace").splitlines()[0].strip()


def _detect_encoders(ffmpeg: str) -> dict[str, bool]:
    proc, _ = _run([ffmpeg, "-hide_banner", "-encoders"], timeout=30)
    if proc.returncode != 0:
        raise ProbeError(
            "ffmpeg -encoders failed: " + proc.stderr.decode("utf-8", "replace")[-500:]
        )
    rows = proc.stdout.decode("utf-8", "replace").splitlines()
    available: dict[str, bool] = {}
    for encoder in ENCODERS:
        available[encoder] = any(
            len(line.split()) >= 2 and line.split()[1] == encoder for line in rows
        )
    return available


def _nvidia_info() -> dict[str, Any]:
    binary = shutil.which("nvidia-smi")
    if not binary:
        return {"status": "unknown", "available": None, "detail": "nvidia-smi not found"}
    query = [
        binary,
        "--query-gpu=name,driver_version,memory.total,memory.used,utilization.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        proc, _ = _run(query, timeout=15)
    except subprocess.SubprocessError as exc:
        return {"status": "unknown", "available": None, "detail": str(exc)[-500:]}
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace")[-500:].strip()
        return {
            "status": "unknown",
            "available": None,
            "detail": detail or f"nvidia-smi exited {proc.returncode}",
        }
    gpus: list[dict[str, Any]] = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 5 or not parts[0]:
            continue
        def number(values: list[str], index: int) -> float | int | None:
            try:
                value = float(values[index])
            except (ValueError, IndexError):
                return None
            return int(value) if value.is_integer() else value

        gpus.append(
            {
                "name": parts[0],
                "driver_version": parts[1] or None,
                "memory_total_mib": number(parts, 2),
                "memory_used_mib": number(parts, 3),
                "utilization_gpu_percent": number(parts, 4),
            }
        )
    if not gpus:
        return {"status": "unknown", "available": None, "detail": "nvidia-smi returned no rows"}
    return {"status": "available", "available": True, "gpus": gpus}


def _cpu_model() -> str | None:
    if platform.system() == "Windows":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return str(value).strip() or None
        except OSError:
            return platform.processor() or None
    return platform.processor() or None


def _memory_bytes() -> int | None:
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ok = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx(
                ctypes.byref(status)
            )
            if ok:
                return int(status.ullTotalPhys)
        except Exception:  # noqa: BLE001 - optional read-only host detail
            return None
    elif hasattr(os, "sysconf"):
        try:
            pages = int(os.sysconf("SC_PHYS_PAGES"))
            size = int(os.sysconf("SC_PAGE_SIZE"))
            return pages * size
        except (ValueError, OSError, AttributeError):
            return None
    return None


def _machine_info() -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "cpu": _cpu_model(),
        "cpu_count": os.cpu_count(),
        "memory_bytes": _memory_bytes(),
    }


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _fraction(value: Any) -> Fraction | None:
    if not isinstance(value, str) or not value or value in ("0/0", "N/A"):
        return None
    try:
        result = Fraction(value)
    except (ValueError, ZeroDivisionError):
        return None
    return result if result > 0 else None


def _parse_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _duration_from_tags(stream: dict[str, Any]) -> float | None:
    """Read Matroska's HH:MM:SS.nnnnnnnnn tag when duration is not numeric."""
    tags = stream.get("tags")
    if not isinstance(tags, dict):
        return None
    raw = tags.get("DURATION") or tags.get("duration")
    if not isinstance(raw, str):
        return None
    parts = raw.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except ValueError:
        return None


def _validate_args(
    *,
    out: Path,
    encoder: str,
    seconds: float,
    width: int,
    height: int,
    fps: int,
) -> None:
    if encoder not in ("libx264", "h264_nvenc", "both"):
        raise ProbeError("encoder must be one of: libx264, h264_nvenc, both")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ProbeError("seconds must be a positive number")
    if not math.isfinite(float(seconds)) or seconds <= 0 or seconds > 60:
        raise ProbeError("seconds must be greater than 0 and at most 60")
    if type(width) is not int or not 64 <= width <= 3840 or width % 2:
        raise ProbeError("width must be an even integer in 64..3840")
    if type(height) is not int or not 64 <= height <= 2160 or height % 2:
        raise ProbeError("height must be an even integer in 64..2160")
    if type(fps) is not int or not 1 <= fps <= 120:
        raise ProbeError("fps must be an integer in 1..120")
    if os.path.lexists(out):
        raise FileExistsError(f"refusing to overwrite existing output path: {out}")


def _requested_encoders(encoder: str) -> list[str]:
    return list(ENCODERS) if encoder == "both" else [encoder]


def _source_frames(seconds: float, fps: int) -> int:
    return max(1, round(seconds * fps))


def _source_duration(frames: int, fps: int) -> Fraction:
    return Fraction(frames, fps)


def _make_source(
    ffmpeg: str,
    source: Path,
    *,
    frames: int,
    width: int,
    height: int,
    fps: int,
) -> dict[str, Any]:
    # Ask lavfi for a little extra then trim to an exact frame count. FFV1 is
    # lossless and PCM keeps audio deterministic for repeated experiments.
    pad_seconds = (frames + max(2, fps)) / fps
    audio_samples = round(Fraction(frames * 48000, fps))
    size = f"{width}x{height}"
    command = [
        ffmpeg,
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={size}:rate={fps}:duration={pad_seconds:.9f}",
        "-f",
        "lavfi",
        "-i",
        f"color=c=0x1f3a93:s={size}:r={fps}:d={pad_seconds:.9f}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={pad_seconds:.9f}",
        "-filter_complex",
        (
            "[0:v]hue=h=25*sin(2*PI*t):s=1.0[fg];"
            "[fg][1:v]blend=all_mode=screen:all_opacity=0.18,"
            f"format={SWEETSPOT_PIX_FMT},setsar=1,"
            f"trim=end_frame={frames},setpts=N/FRAME_RATE/TB[v]"
        ),
        "-map",
        "[v]",
        "-map",
        "2:a",
        "-af",
        f"atrim=end_sample={audio_samples},asetpts=N/SR/TB",
        "-frames:v",
        str(frames),
        "-r",
        str(fps),
        "-fps_mode",
        "cfr",
        "-c:v",
        "ffv1",
        "-pix_fmt",
        SWEETSPOT_PIX_FMT,
        "-c:a",
        "pcm_s16le",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        str(source),
    ]
    proc, wall = _run(command)
    result: dict[str, Any] = {
        "provenance": "synthetic-ffmpeg-lavfi-testsrc2-color-sine-ffv1-reference",
        "path": str(source),
        "command": [str(part) for part in command],
        "exit_code": proc.returncode,
        "wall_s": wall,
        "stderr_tail": proc.stderr.decode("utf-8", "replace")[-1200:],
    }
    if proc.returncode != 0 or not source.is_file():
        raise ProbeError(
            "synthetic reference generation failed: "
            + (result["stderr_tail"] or f"exit {proc.returncode}")
        )
    result["size_bytes"] = source.stat().st_size
    result["sha256"] = _sha256(source)
    return result


def _ffprobe(ffprobe: str, path: Path) -> dict[str, Any]:
    command = [
        ffprobe,
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-count_frames",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        str(path),
    ]
    proc, wall = _run(command, timeout=120)
    if proc.returncode != 0:
        raise ProbeError(
            "ffprobe failed: " + proc.stderr.decode("utf-8", "replace")[-1200:]
        )
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ProbeError(f"ffprobe returned invalid JSON: {exc}") from exc
    return {"command": [str(part) for part in command], "wall_s": wall, "data": data}


def _decode_check(ffmpeg: str, path: Path) -> dict[str, Any]:
    command = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-xerror",
        "-progress",
        "pipe:1",
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-f",
        "null",
        "-",
    ]
    proc, wall = _run(command, timeout=120)
    decoded_frames: int | None = None
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("frame="):
            try:
                decoded_frames = int(line.split("=", 1)[1].strip())
            except ValueError:
                pass
    return {
        "command": [str(part) for part in command],
        "exit_code": proc.returncode,
        "wall_s": wall,
        "decoded_frames": decoded_frames,
        "stderr_tail": proc.stderr.decode("utf-8", "replace")[-1200:],
    }


def _stream_summary(probe_data: dict[str, Any]) -> dict[str, Any]:
    streams = probe_data.get("streams") or []
    video = next((row for row in streams if row.get("codec_type") == "video"), None)
    audio = next((row for row in streams if row.get("codec_type") == "audio"), None)
    if not isinstance(video, dict):
        return {"video": None, "audio": None, "stream_count": len(streams)}
    fields = (
        "index",
        "codec_name",
        "codec_long_name",
        "profile",
        "codec_tag_string",
        "width",
        "height",
        "pix_fmt",
        "sample_aspect_ratio",
        "display_aspect_ratio",
        "r_frame_rate",
        "avg_frame_rate",
        "time_base",
        "start_time",
        "start_pts",
        "duration",
        "duration_ts",
        "nb_frames",
        "nb_read_frames",
        "bit_rate",
        "color_range",
        "color_space",
        "color_transfer",
        "color_primaries",
        "field_order",
    )
    video_summary = {key: video.get(key) for key in fields if key in video}
    audio_fields = (
        "index",
        "codec_name",
        "profile",
        "sample_rate",
        "channels",
        "channel_layout",
        "duration",
        "start_time",
        "bit_rate",
        "nb_read_frames",
    )
    audio_summary = (
        {key: audio.get(key) for key in audio_fields if key in audio}
        if isinstance(audio, dict)
        else None
    )
    return {"video": video_summary, "audio": audio_summary, "stream_count": len(streams)}


def _validation(
    *,
    probe_data: dict[str, Any],
    decode: dict[str, Any],
    expected_frames: int,
    width: int,
    height: int,
    fps: int,
    encoder: str,
    expected_codec: str = "h264",
) -> dict[str, Any]:
    streams = probe_data.get("streams") or []
    video = next((row for row in streams if row.get("codec_type") == "video"), None)
    audio_streams = [row for row in streams if row.get("codec_type") == "audio"]
    checks: dict[str, bool] = {}
    details: list[str] = []
    expected_duration = _source_duration(expected_frames, fps)
    if not isinstance(video, dict):
        return {
            "ok": False,
            "checks": {"video_stream_present": False},
            "details": ["no video stream found"],
            "frame_count": None,
            "duration_s": None,
        }

    avg_rate = _fraction(video.get("avg_frame_rate"))
    r_rate = _fraction(video.get("r_frame_rate"))
    duration_value = _parse_number(video.get("duration"))
    if duration_value is None:
        duration_value = _duration_from_tags(video)
    if duration_value is None:
        duration_value = _parse_number(probe_data.get("format", {}).get("duration"))
    decoded_frames = decode.get("decoded_frames")
    nb_read_frames = _parse_number(video.get("nb_read_frames"))
    checks["video_stream_present"] = True
    checks["codec_name_matches"] = video.get("codec_name") == expected_codec
    checks["width_matches"] = video.get("width") == width
    checks["height_matches"] = video.get("height") == height
    checks["pixel_format_matches"] = video.get("pix_fmt") == SWEETSPOT_PIX_FMT
    checks["avg_frame_rate_matches"] = avg_rate == Fraction(fps)
    checks["r_frame_rate_matches"] = r_rate == Fraction(fps)
    checks["provider_frames_match_read"] = (
        nb_read_frames is not None and int(nb_read_frames) == expected_frames
    )
    checks["decode_ok"] = decode.get("exit_code") == 0
    checks["decoded_frames_match"] = decoded_frames == expected_frames
    checks["duration_matches"] = (
        duration_value is not None
        and abs(float(expected_duration) - duration_value) <= 0.002
    )
    checks["audio_track_present"] = bool(audio_streams)
    audio_duration = None
    if audio_streams:
        audio_duration = _parse_number(audio_streams[0].get("duration"))
        if audio_duration is None:
            audio_duration = _duration_from_tags(audio_streams[0])
        checks["audio_duration_matches"] = (
            audio_duration is not None
            and abs(float(expected_duration) - audio_duration) <= 0.002
        )
    checks["one_video_track"] = sum(
        1 for row in streams if row.get("codec_type") == "video"
    ) == 1
    if encoder == "h264_nvenc":
        # NVENC is allowed to differ from libx264 bytes and exact bitrate; this
        # check records only that a real H.264 stream was produced and decoded.
        checks["nvenc_real_h264_output"] = (
            checks["codec_name_matches"]
            and checks["decode_ok"]
            and checks["decoded_frames_match"]
        )
    elif encoder == "libx264":
        checks["cpu_golden_h264_output"] = (
            checks["codec_name_matches"]
            and checks["decode_ok"]
            and checks["decoded_frames_match"]
        )
    elif encoder == "reference":
        checks["lossless_reference_output"] = (
            checks["codec_name_matches"]
            and checks["decode_ok"]
            and checks["decoded_frames_match"]
        )
    for name, passed in checks.items():
        if not passed:
            details.append(f"failed check: {name}")
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "details": details,
        "frame_count": decoded_frames,
        "provider_read_frames": int(nb_read_frames) if nb_read_frames is not None else None,
        "duration_s": duration_value,
        "audio_duration_s": audio_duration,
        "avg_frame_rate": str(avg_rate) if avg_rate is not None else None,
        "r_frame_rate": str(r_rate) if r_rate is not None else None,
        "pix_fmt": video.get("pix_fmt"),
        "width": video.get("width"),
        "height": video.get("height"),
    }


def _encoder_command(
    ffmpeg: str,
    source: Path,
    output: Path,
    *,
    encoder: str,
    fps: int,
) -> list[str]:
    if encoder == "libx264":
        quality = ["-preset", "veryfast", "-crf", "20"]
    else:
        # p4 is NVENC's balanced preset. Constant-quality VBR lets both
        # encoders target a roughly comparable visual quality.
        quality = ["-preset", "p4", "-rc", "vbr", "-cq", "20", "-b:v", "0"]
    return [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-n",
        "-protocol_whitelist",
        "file",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c:v",
        encoder,
        *quality,
        "-r",
        str(fps),
        "-fps_mode",
        "cfr",
        "-pix_fmt",
        SWEETSPOT_PIX_FMT,
        "-c:a",
        "copy",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-movflags",
        "+faststart",
        str(output),
    ]


def _encode_one(
    ffmpeg: str,
    ffprobe: str,
    encoders_listed: dict[str, bool],
    *,
    encoder: str,
    source: Path,
    output: Path,
    expected_frames: int,
    width: int,
    height: int,
    fps: int,
) -> dict[str, Any]:
    command = _encoder_command(ffmpeg, source, output, encoder=encoder, fps=fps)
    base: dict[str, Any] = {
        "encoder": encoder,
        "available": False,
        "listed_in_ffmpeg": bool(encoders_listed.get(encoder)),
        "command": [str(part) for part in command],
        "output_path": str(output),
        "output_exists": False,
        "exit_code": None,
        "wall_s": None,
        "error": None,
        "size_bytes": None,
        "sha256": None,
        "probe": None,
        "streams": None,
        "decode": None,
        "validation": None,
    }
    if not encoders_listed.get(encoder):
        base["error"] = f"{encoder} is not listed by ffmpeg -encoders"
        return base
    try:
        proc, wall = _run(command)
    except subprocess.SubprocessError as exc:
        base["error"] = f"{encoder} invocation failed: {exc}"
        return base
    stderr = proc.stderr.decode("utf-8", "replace")
    base["exit_code"] = proc.returncode
    base["wall_s"] = wall
    base["stderr_tail"] = stderr[-1600:]
    base["output_exists"] = output.is_file()
    if output.is_file():
        base["size_bytes"] = output.stat().st_size
        base["sha256"] = _sha256(output)
    if proc.returncode != 0:
        base["error"] = (
            f"{encoder} encode failed with exit code {proc.returncode}: "
            + (stderr.strip()[-1000:] or "no stderr")
        )
        return base
    if not output.is_file() or output.stat().st_size == 0:
        base["error"] = f"{encoder} exited 0 but produced no non-empty output"
        return base
    try:
        probe_result = _ffprobe(ffprobe, output)
        decode = _decode_check(ffmpeg, output)
    except (ProbeError, subprocess.SubprocessError) as exc:
        base["error"] = f"{encoder} post-encode inspection failed: {exc}"
        return base
    base["probe"] = probe_result
    base["decode"] = decode
    base["streams"] = _stream_summary(probe_result["data"])
    base["validation"] = _validation(
        probe_data=probe_result["data"],
        decode=decode,
        expected_frames=expected_frames,
        width=width,
        height=height,
        fps=fps,
        encoder=encoder,
    )
    if not base["validation"]["ok"]:
        base["error"] = "output validation failed: " + "; ".join(
            base["validation"]["details"]
        )
        return base
    base["available"] = True
    base["error"] = None
    return base


def _measure_similarity(
    ffmpeg: str,
    reference: Path,
    candidate: Path,
    *,
    fps: int,
) -> dict[str, Any]:
    # Compare decoded video frames against the lossless reference. Exact hashes
    # are audited by the encoder records, never treated as a bit-exact demand.
    result: dict[str, Any] = {
        "reference": str(reference),
        "candidate": str(candidate),
        "ssim": None,
        "psnr": None,
        "unmeasured": [],
    }
    for name in ("ssim", "psnr"):
        command = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "info",
            "-protocol_whitelist",
            "file",
            "-i",
            str(candidate),
            "-i",
            str(reference),
            "-filter_complex",
            (
                f"[0:v:0]settb=1/{fps},setpts=N[a];"
                f"[1:v:0]settb=1/{fps},setpts=N[b];[a][b]{name}"
            ),
            "-an",
            "-f",
            "null",
            "-",
        ]
        proc, wall = _run(command, timeout=120)
        stderr = proc.stderr.decode("utf-8", "replace")
        value: dict[str, Any] | None = None
        for line in stderr.splitlines():
            if name == "ssim" and "SSIM Y:" not in line:
                continue
            if name == "psnr" and "PSNR y:" not in line:
                continue
            payload = line.split("]", 1)[-1].strip()
            if name == "ssim":
                # Example: SSIM Y:0.995... U:... V:... All:0.993...
                parsed: dict[str, float] = {}
                for token in payload.split():
                    if ":" not in token:
                        continue
                    key, raw = token.split(":", 1)
                    key = key.rstrip(":").strip().lower()
                    number = _parse_number(raw)
                    if number is not None:
                        parsed[key] = number
                display = parsed.get("all")
                value = {
                    "all": display,
                    "y": parsed.get("y"),
                    "u": parsed.get("u"),
                    "v": parsed.get("v"),
                    "raw": payload,
                }
            else:
                parsed: dict[str, float] = {}
                for token in payload.split():
                    if ":" not in token:
                        continue
                    key, raw = token.split(":", 1)
                    key = key.rstrip(":").strip().lower()
                    number = _parse_number(raw)
                    if number is not None:
                        parsed[key] = number
                value = {
                    "average": parsed.get("average"),
                    "min": parsed.get("min"),
                    "max": parsed.get("max"),
                    "y": parsed.get("y"),
                    "u": parsed.get("u"),
                    "v": parsed.get("v"),
                    "raw": payload,
                }
            break
        if proc.returncode == 0 and value is not None and any(
            v is not None for k, v in value.items() if k != "raw"
        ):
            result[name] = {
                **value,
                "command": [str(part) for part in command],
                "wall_s": wall,
            }
        else:
            reason = (
                f"{name} filter unavailable or unparsable "
                f"(exit {proc.returncode}; {stderr.strip()[-400:] or 'no output'})"
            )
            result[name] = None
            result["unmeasured"].append(reason)
    return result


def _contention_snapshot() -> dict[str, Any]:
    # Process-presence only; no shell or PowerShell is needed. It is a coarse
    # hint, not a claim about precise CPU/GPU utilization.
    try:
        if os.name == "nt":
            def snapshot() -> list[tuple[int, int, str]] | None:
                try:
                    import ctypes
                    from ctypes import wintypes

                    class PROCESSENTRY32W(ctypes.Structure):
                        _fields_ = [
                            ("dwSize", wintypes.DWORD),
                            ("cntUsage", wintypes.DWORD),
                            ("th32ProcessID", wintypes.DWORD),
                            ("th32DefaultHeapID", ctypes.c_void_p),
                            ("th32ModuleID", wintypes.DWORD),
                            ("cntThreads", wintypes.DWORD),
                            ("th32ParentProcessID", wintypes.DWORD),
                            ("pcPriClassBase", ctypes.c_long),
                            ("dwFlags", wintypes.DWORD),
                            ("szExeFile", wintypes.WCHAR * 260),
                        ]

                    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                    create = kernel32.CreateToolhelp32Snapshot
                    create.argtypes = [wintypes.DWORD, wintypes.DWORD]
                    create.restype = wintypes.HANDLE
                    first = kernel32.Process32FirstW
                    first.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
                    first.restype = wintypes.BOOL
                    following = kernel32.Process32NextW
                    following.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
                    following.restype = wintypes.BOOL
                    close = kernel32.CloseHandle
                    close.argtypes = [wintypes.HANDLE]
                    close.restype = wintypes.BOOL
                    handle = create(0x00000002, 0)
                    invalid = ctypes.c_void_p(-1).value
                    if not handle or handle == invalid:
                        return None
                    rows: list[tuple[int, int, str]] = []
                    try:
                        entry = PROCESSENTRY32W()
                        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                        ok = first(handle, ctypes.byref(entry))
                        while ok:
                            rows.append(
                                (
                                    int(entry.th32ProcessID),
                                    int(entry.th32ParentProcessID),
                                    str(entry.szExeFile).lower(),
                                )
                            )
                            ok = following(handle, ctypes.byref(entry))
                    finally:
                        close(handle)
                    return rows
                except Exception:  # noqa: BLE001 - optional telemetry
                    return None

            rows = snapshot()
            if rows is None:
                return {"status": "unknown", "counts": None}
            wanted = {os.getpid()}
            changed = True
            while changed:
                changed = False
                for pid, parent, _ in rows:
                    if parent in wanted and pid not in wanted:
                        wanted.add(pid)
                        changed = True
            watched = {"ffmpeg.exe", "ffprobe.exe", "python.exe", "pythonw.exe"}
            counts: dict[str, int] = {}
            for pid, _, name in rows:
                if pid not in wanted and name in watched:
                    counts[name] = counts.get(name, 0) + 1
            return {"status": "available", "counts": counts}
        proc, _ = _run(["ps", "-eo", "comm="], timeout=10)
        if proc.returncode != 0:
            return {"status": "unknown", "counts": None}
        counts = {}
        for line in proc.stdout.decode("utf-8", "replace").splitlines():
            name = Path(line.strip()).name.lower()
            if name in ("ffmpeg", "ffprobe", "python", "python3"):
                counts[name] = counts.get(name, 0) + 1
        return {"status": "available", "counts": counts}
    except (OSError, subprocess.SubprocessError):
        return {"status": "unknown", "counts": None}


def _contention_detail(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    if before.get("status") != "available" or after.get("status") != "available":
        return {
            "status": "unknown",
            "detail": "process presence probe unavailable; concurrent load cannot be ruled out",
            "before": before,
            "after": after,
        }
    before_media = sum(
        count
        for name, count in before.get("counts", {}).items()
        if name in ("ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe")
    )
    after_media = sum(
        count
        for name, count in after.get("counts", {}).items()
        if name in ("ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe")
    )
    before_all = sum(before.get("counts", {}).values())
    after_all = sum(after.get("counts", {}).values())
    return {
        "status": "available",
        "detail": (
            "coarse process-presence probe only; includes this probe and other "
            "local Python/FFmpeg processes and is not a precise utilization measurement"
        ),
        "before": before,
        "after": after,
        "before_media_processes": before_media,
        "after_media_processes": after_media,
        "before_total_processes": before_all,
        "after_total_processes": after_all,
        "likely_clean": before_all == 0 and after_all == 0,
    }


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# OKR01-S11 GPU/NVENC encoder probe",
        "",
        f"- Schema: `{report['schema']}`",
        f"- Generated: {report['finished_at']}",
        f"- Output directory: `{report['out_dir']}`",
        f"- Experiment scope: {EXPERIMENT_NOTES}",
        f"- FFmpeg: {report['environment']['ffmpeg_version']}",
        f"- FFprobe: {report['environment']['ffprobe_version']}",
        f"- Python: {report['environment']['python_version']}",
        f"- Requested encoder mode: `{report['requested_encoder']}`",
        (
            f"- Synthetic input: {report['input']['width']}x{report['input']['height']} "
            f"@ {report['input']['fps']} fps, {report['input']['frames']} frames "
            f"({report['input']['duration_s']} s), testsrc2 + color + sine"
        ),
        f"- Output: `{report['output']['path']}`",
        f"- Wall time: {report['timings']['total_wall_s']} s",
        "",
        "## Availability",
        "",
        f"- FFmpeg encoder listing: `{json.dumps(report['encoders'], sort_keys=True)}`",
        f"- NVIDIA probe: `{json.dumps(report['nvidia'], ensure_ascii=False, sort_keys=True)}`",
        "",
        "## Encoder comparison",
        "",
        "| encoder | available | exit | wall_s | size_bytes | frames | duration_s | avg_fps | pix_fmt | ssim | psnr | sha256 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | --- |",
    ]
    for row in report["encoders_result"]:
        validation = row.get("validation") or {}
        similarity = row.get("similarity") or {}
        ssim = similarity.get("ssim") or {}
        psnr = similarity.get("psnr") or {}
        size = row.get("size_bytes")
        wall = row.get("wall_s")
        lines.append(
            "| "
            + " | ".join(
                [
                    row["encoder"],
                    str(row.get("available")).lower(),
                    "null" if row.get("exit_code") is None else str(row.get("exit_code")),
                    "null" if wall is None else f"{wall:.3f}",
                    "null" if size is None else str(size),
                    "null"
                    if validation.get("frame_count") is None
                    else str(validation.get("frame_count")),
                    "null"
                    if validation.get("duration_s") is None
                    else f"{validation['duration_s']:.3f}",
                    "null"
                    if validation.get("avg_frame_rate") is None
                    else str(validation.get("avg_frame_rate")),
                    "null" if validation.get("pix_fmt") is None else str(validation.get("pix_fmt")),
                    "null" if ssim.get("all") is None else f"{ssim['all']:.6f}",
                    "null" if psnr.get("average") is None else f"{psnr['average']:.3f}",
                    f"`{row['sha256']}`" if row.get("sha256") else "null",
                ]
            )
            + " |"
        )
    lines += ["", "## Notes", ""]
    for row in report["encoders_result"]:
        if row.get("error"):
            lines.append(f"- `{row['encoder']}`: {row['error']}")
        elif row.get("available"):
            lines.append(
                f"- `{row['encoder']}` produced a validated H.264 stream and decoded "
                f"{row['validation'].get('frame_count')} frames."
            )
    if report.get("unmeasured"):
        lines += ["", "## Unmeasured", ""] + [f"- {item}" for item in report["unmeasured"]]
    if report.get("warnings"):
        lines += ["", "## Warnings", ""] + [f"- {item}" for item in report["warnings"]]
    lines += [
        "",
        "## Non-goals / unverified",
        "",
        "- NVENC is not wired into `avs.media` and remains disabled by default.",
        "- No 1-hour production render, private media, MV, network, payment or publish operation was performed.",
        "- SHA-256 is recorded for audit only; NVENC cross-driver output is not required to be bit-exact.",
        "",
    ]
    return "\n".join(lines)


def run_probe(
    *,
    out: Path,
    encoder: str = "both",
    seconds: float = 3.0,
    width: int = 1280,
    height: int = 720,
    fps: int = 24,
    argv: list[str] | None = None,
) -> dict[str, Any]:
    out = Path(out)
    _validate_args(out=out, encoder=encoder, seconds=seconds, width=width, height=height, fps=fps)
    total_start = time.perf_counter()
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ProbeError("ffmpeg and ffprobe must both be available on PATH")
    ffmpeg_version = _version_line("ffmpeg")
    ffprobe_version = _version_line("ffprobe")
    encoders_listed = _detect_encoders(ffmpeg)
    nvidia = _nvidia_info()
    frames = _source_frames(seconds, fps)
    duration_s = float(_source_duration(frames, fps))
    probe_argv = [sys.executable, "-B", "tools/gpu_probe.py", *(
        [str(item) for item in argv] if argv is not None else sys.argv[1:]
    )]
    out.mkdir(parents=True, exist_ok=False)
    source = out / "source-ffv1.mkv"
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    contention_before = _contention_snapshot()
    unmeasured = [
        "one-hour production render: not run by design",
        "default AVS pipeline integration: not tested and not changed",
        "cross-driver NVENC bit-exactness: not required; only H.264 decode/SSIM/PSNR checks",
    ]
    warnings: list[str] = []
    try:
        input_record = _make_source(
            ffmpeg,
            source,
            frames=frames,
            width=width,
            height=height,
            fps=fps,
        )
        source_probe = _ffprobe(ffprobe, source)
        source_decode = _decode_check(ffmpeg, source)
        source_streams = _stream_summary(source_probe["data"])
        source_validation = _validation(
            probe_data=source_probe["data"],
            decode=source_decode,
            expected_frames=frames,
            width=width,
            height=height,
            fps=fps,
            encoder="reference",
            expected_codec="ffv1",
        )
        if not source_validation["ok"]:
            raise ProbeError(
                "synthetic reference validation failed: "
                + "; ".join(source_validation["details"])
            )
        encoders_result: list[dict[str, Any]] = []
        for name in _requested_encoders(encoder):
            output = out / f"{name}.mp4"
            row = _encode_one(
                ffmpeg,
                ffprobe,
                encoders_listed,
                encoder=name,
                source=source,
                output=output,
                expected_frames=frames,
                width=width,
                height=height,
                fps=fps,
            )
            if row.get("available"):
                row["similarity"] = _measure_similarity(
                    ffmpeg, source, output, fps=fps
                )
                if row["similarity"].get("ssim") is None:
                    unmeasured.append(
                        f"{name}: SSIM unavailable; see similarity.unmeasured"
                    )
                if row["similarity"].get("psnr") is None:
                    unmeasured.append(
                        f"{name}: PSNR unavailable; see similarity.unmeasured"
                    )
            encoders_result.append(row)
            if name == "h264_nvenc" and not row.get("available"):
                warnings.append(
                    "h264_nvenc unavailable; CPU libx264 remains the safe reference path"
                )
    finally:
        total_wall = round(time.perf_counter() - total_start, 6)
    contention_after = _contention_snapshot()
    contention = _contention_detail(contention_before, contention_after)
    if contention.get("status") == "unknown":
        unmeasured.append("contention: coarse process-presence probe unavailable")
    elif not contention.get("likely_clean"):
        contention["detail"] += (
            "; unrelated python/pythonw processes were visible in this shared "
            "session, so wall times are not a clean isolated baseline"
        )
    if nvidia.get("status") != "available":
        unmeasured.append(
            "NVIDIA telemetry: nvidia-smi unavailable; GPU presence remains unknown"
        )
    by_encoder = {row["encoder"]: row for row in encoders_result}
    requested = _requested_encoders(encoder)
    if encoder in ("both", "libx264"):
        overall_ok = bool(by_encoder.get("libx264", {}).get("available"))
    else:
        overall_ok = bool(by_encoder.get("h264_nvenc", {}).get("available"))
    if encoder != "both" and not overall_ok:
        warnings.append(f"requested encoder(s) did not produce a validated output: {requested}")
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "ok": overall_ok,
        "started_at": started_at,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "argv": probe_argv,
        "out_dir": str(out.resolve()),
        "requested_encoder": encoder,
        "input": {
            "kind": "synthetic",
            "filtergraph": "testsrc2 + color(screen blend/hue) + sine(440Hz) -> FFV1 reference",
            "width": width,
            "height": height,
            "fps": fps,
            "frames": frames,
            "duration_s": duration_s,
            "reference": input_record,
            "probe": source_probe,
            "decode": source_decode,
            "streams": source_streams,
            "validation": source_validation,
        },
        "environment": {
            "ffmpeg_version": ffmpeg_version,
            "ffprobe_version": ffprobe_version,
            "python_version": platform.python_version(),
            "ffmpeg_path": ffmpeg,
            "ffprobe_path": ffprobe,
            "machine": _machine_info(),
        },
        "encoders": encoders_listed,
        "nvidia": nvidia,
        "encoders_result": encoders_result,
        "output": {
            "path": str(out.resolve()),
            "json_path": str((out / "gpu_probe.json").resolve()),
            "markdown_path": str((out / "gpu_probe.md").resolve()),
        },
        "timings": {"total_wall_s": total_wall},
        "contention": contention,
        "unmeasured": sorted(set(unmeasured)),
        "warnings": warnings,
        "default_pipeline_modified": False,
        "experiment_only": True,
        "notes": EXPERIMENT_NOTES,
    }
    # Reports are written with exclusive create. The outer output path was
    # already validated as fresh, so this also protects against partial reruns.
    json_path = out / "gpu_probe.json"
    md_path = out / "gpu_probe.md"
    with json_path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    md_path.write_text(_markdown(report), encoding="utf-8")
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run an isolated synthetic CPU/NVENC encoder experiment. "
            "NVENC is optional and never changes AVS' default render path."
        )
    )
    parser.add_argument("--out", type=Path, required=True, help="fresh output directory (must not exist)")
    parser.add_argument(
        "--encoder",
        choices=("libx264", "h264_nvenc", "both"),
        default="both",
        help="encoder experiment to run (default: both)",
    )
    parser.add_argument(
        "--seconds",
        type=float,
        default=3.0,
        help="synthetic clip duration in seconds (default: 3; max: 60)",
    )
    parser.add_argument("--width", type=int, default=1280, help="even width (default: 1280)")
    parser.add_argument("--height", type=int, default=720, help="even height (default: 720)")
    parser.add_argument("--fps", type=int, default=24, help="integer frame rate (default: 24)")
    parser.add_argument("--json", action="store_true", help="print the JSON report on stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        report = run_probe(
            out=args.out,
            encoder=args.encoder,
            seconds=args.seconds,
            width=args.width,
            height=args.height,
            fps=args.fps,
            argv=argv,
        )
    except (ProbeError, OSError, subprocess.SubprocessError) as exc:
        print(f"gpu_probe failed: {exc}", file=sys.stderr)
        return 1
    result = {
        "ok": report["ok"],
        "out": report["out_dir"],
        "report_json": report["output"]["json_path"],
        "report_md": report["output"]["markdown_path"],
        "encoders": {
            row["encoder"]: {
                "available": row["available"],
                "exit_code": row["exit_code"],
                "wall_s": row["wall_s"],
                "frames": (row.get("validation") or {}).get("frame_count"),
                "error": row.get("error"),
            }
            for row in report["encoders_result"]
        },
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(json.dumps(result, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
