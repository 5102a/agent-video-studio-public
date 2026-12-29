"""Deterministic task budgets, disk/memory start gates, and owned cache pruning.

The module is pure standard library. Estimation and planning are read-only;
the only mutation is an explicit ``apply_prune(..., confirm=True)`` call.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import shutil
import stat
import sys
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal, localcontext
from pathlib import Path
from typing import Any

from .receipt import is_safe_relative_path, loads_strict_json

SCHEMA_VERSION = "avs.budget.v1"
OWNERSHIP_SCHEMA_VERSION = "avs.cache_ownership.v1"
OWNERSHIP_FILENAME = "ownership.json"

# Conservative size estimates from AVS output dimensions. These are not
# measured codec sizes; see ESTIMATE_FORMULA and the report.
FFV1_CONSERVATIVE_FACTOR = 1.5
MP4_SIZE_RATIO = 0.35
DEFAULT_MARGIN_RATIO = 0.2

# Source constants mirrored from the existing AVS implementation.
AUDIO_SAMPLE_RATE = 48000
AUDIO_CHANNELS = 2
PCM_BYTES_PER_SAMPLE = 2
FLOAT32_BYTES_PER_SAMPLE = 4
AUDIO_PCM_BYTES_PER_SECOND = AUDIO_SAMPLE_RATE * AUDIO_CHANNELS * PCM_BYTES_PER_SAMPLE
AUDIO_FLOAT32_BYTES_PER_SECOND = (
    AUDIO_SAMPLE_RATE * AUDIO_CHANNELS * FLOAT32_BYTES_PER_SAMPLE
)
MIX_WINDOW_SAMPLES = 960
PCM_WINDOW_BYTES = MIX_WINDOW_SAMPLES * PCM_BYTES_PER_SAMPLE * AUDIO_CHANNELS
PCM_SEAM_WINDOW_BYTES = PCM_WINDOW_BYTES * 2
MAX_AUDIO_TRACKS = 32
SOUND_SCORE_WINDOW_BYTES = AUDIO_FLOAT32_BYTES_PER_SECOND
FFV1_GOP_FRAMES = 12
MAX_EQUAL_SHOT_BATCH_FRAMES = 2048
INSPECT_SIDE = 48
INSPECT_LIMIT = 12000
INSPECT_FRAME_BYTES = INSPECT_SIDE * INSPECT_SIDE

# Fixed conservative allowances for staging overhead outside encoded payloads.
PROCESS_BASE_MEMORY_BYTES = 32 * 1024 * 1024
CHAPTER_OVERHEAD_BYTES = 16 * 1024 * 1024
MIX_OVERHEAD_BYTES = 16 * 1024 * 1024
INSPECT_FEED_ESTIMATE_BYTES = 8 * 1024 * 1024
REVIEW_REPORT_ESTIMATE_BYTES = 2 * 1024 * 1024
FINAL_OVERHEAD_BYTES = 16 * 1024 * 1024

# Structured contract bounds. Values above these are rejected with ValueError.
MAX_BYTE_QUANTITY = 10**18
MAX_REQUIRED_BYTES = MAX_BYTE_QUANTITY
MAX_OWNER_BYTES = MAX_BYTE_QUANTITY
MAX_KEEP_BYTES = MAX_BYTE_QUANTITY
MAX_AVAILABLE_BYTES = MAX_BYTE_QUANTITY
MAX_MEMORY_BYTES = MAX_BYTE_QUANTITY
MAX_MANIFEST_ENTRIES = 4096
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_OWNER_SLUG_LENGTH = 64
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_OWNER_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_CLI_NUMBER_CHARS = 64

ESTIMATE_FORMULA = (
    "pcm_bytes = ceil(48000 Hz * 2 ch * 2 B * audio_seconds); "
    "ffv1_estimate_bytes = ceil(width * height * 1.5 B/pixel * frames "
    "* FFV1_CONSERVATIVE_FACTOR 1.5); "
    "final_mp4_estimate_bytes = ceil(ffv1_estimate_bytes * MP4_SIZE_RATIO 0.35); "
    "working_bytes = pcm_bytes + ffv1_estimate_bytes + final_mp4_estimate_bytes; "
    "cache_bytes = cache_enabled ? ceil(pcm_bytes / jobs) + ceil(ffv1_estimate_bytes / jobs) : 0; "
    "total_bytes = working_bytes + cache_bytes; "
    "safety_margin_bytes = ceil(total_bytes * margin_ratio); "
    "recommended_free_bytes = total_bytes + safety_margin_bytes. "
    "Stages use working_bytes + temp_bytes + cache_bytes; "
    "ffv1_gop_bytes = min(frames, 12) * width * height * 1.5; "
    "chapter temp includes ffv1_gop_bytes + pcm_bytes + CHAPTER_OVERHEAD_BYTES; "
    "mix float32 per track = ceil(audio_seconds * 48000 * 2 * 4) "
    "(23,040,000 B/min/track), 32 track raws + 2 mixed/master + MIX_OVERHEAD_BYTES; "
    "review frames = min(frames, 12000) * 48 * 48; "
    "final temp includes ffv1_estimate_bytes + ffv1_gop_bytes + FINAL_OVERHEAD_BYTES. "
    "memory_peak_bytes = max(stage memory peaks): "
    "chapter/final = 32 MiB process base + jobs * gop_bytes + 7,680 B PCM seam; "
    "mix = 32 MiB process base + 34 * 384,000 B float32 windows + 7,680 B seam; "
    "review = 32 MiB process base + min(frames, 12000) * 48 * 48 "
    "+ 8 MiB inspect feed + 7,680 B seam. "
    "total_peak_disk_bytes = max(total_bytes, all stage peak_disk_bytes); "
    "peak_recommended_free_bytes = total_peak_disk_bytes "
    "+ ceil(total_peak_disk_bytes * margin_ratio). "
    "FFV1 and MP4 figures are conservative estimates, not measured encode sizes."
)


class BudgetError(ValueError):
    """Structured contract error for invalid budget parameters."""


class OwnershipManifestError(BudgetError):
    """Raised when a cache ownership manifest is missing, corrupt, or unsafe."""


def _tool_versions() -> dict[str, str]:
    return {"python": platform.python_version()}


def _public_path(path: str | os.PathLike[str]) -> str:
    """Return only a safe basename, never a local absolute path."""
    try:
        name = Path(path).name
    except (TypeError, ValueError):
        return "."
    if not name or ":" in name or "/" in name or "\\" in name:
        return "."
    return name


def _strict_int(value: Any, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int:
        raise BudgetError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise BudgetError(f"{name} must be between {minimum} and {maximum}")
    return value


def _strict_byte_count(
    value: Any,
    name: str,
    *,
    maximum: int = MAX_BYTE_QUANTITY,
) -> int:
    if type(value) is not int:
        raise BudgetError(f"{name} must be an integer")
    if value < 0:
        raise BudgetError(f"{name} must be non-negative")
    if value > maximum:
        raise BudgetError(f"{name} exceeds the supported maximum of {maximum} bytes")
    return value


def _validate_margin_ratio(value: Any) -> tuple[int | float, Decimal]:
    if type(value) is bool or type(value) not in (int, float):
        raise BudgetError("margin_ratio must be a finite number from 0 to 1")
    if type(value) is int:
        if not 0 <= value <= 1:
            raise BudgetError("margin_ratio must be between 0 and 1")
        return value, Decimal(value)
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise BudgetError("margin_ratio must be between 0 and 1")
    return value, Decimal(str(value))


def _validate_audio_seconds(value: Any) -> tuple[int | float, Decimal]:
    if type(value) is bool or type(value) not in (int, float):
        raise BudgetError("audio_seconds must be a finite number from 0 to 7200")
    if type(value) is int:
        if not 0 <= value <= 7200:
            raise BudgetError("audio_seconds must be between 0 and 7200")
        return value, Decimal(value)
    if not math.isfinite(value) or not 0 <= value <= 7200:
        raise BudgetError("audio_seconds must be between 0 and 7200")
    return value, Decimal(str(value))


def _ceil_decimal(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def _ceil_decimal_product(value: Decimal, factor: int) -> int:
    """Multiply with ample precision, then round upward to whole bytes."""
    with localcontext() as context:
        context.prec = 60
        return _ceil_decimal(value * Decimal(factor))


def _ceil_int_fraction(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _required_with_margin(amount: int, margin: Decimal) -> int:
    if amount == 0:
        return 0
    return amount + _ceil_decimal_product(margin, amount)


def estimate_budget(
    width: int,
    height: int,
    fps: int,
    frames: int,
    audio_seconds: float = 60,
    jobs: int = 1,
    cache_enabled: bool = True,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
) -> dict[str, Any]:
    """Return deterministic legacy totals, staged disk peaks, and memory peaks."""
    width = _strict_int(width, "width", 2, 4096)
    height = _strict_int(height, "height", 2, 4096)
    if width % 2 or height % 2:
        raise BudgetError("width and height must be even")
    fps = _strict_int(fps, "fps", 1, 120)
    frames = _strict_int(frames, "frames", 1, 10_000_000)
    jobs = _strict_int(jobs, "jobs", 1, 4)
    if type(cache_enabled) is not bool:
        raise BudgetError("cache_enabled must be a boolean")
    audio_value, audio_dec = _validate_audio_seconds(audio_seconds)
    margin_value, margin_dec = _validate_margin_ratio(margin_ratio)

    # 48 kHz stereo s16le PCM (chapters.py / sound.py) and float32 track raws.
    pcm_bytes = _ceil_decimal_product(audio_dec, AUDIO_PCM_BYTES_PER_SECOND)
    mix_float32_bytes = _ceil_decimal_product(
        audio_dec, AUDIO_FLOAT32_BYTES_PER_SECOND
    )

    # Raw yuv420p frame bytes (8-bit 1.5 B/pixel), FFV1 conservative estimate,
    # and final H.264 MP4 estimate derived from the conservative figure.
    yuv_frame_bytes = width * height * 3 // 2
    raw_frame_total = yuv_frame_bytes * frames
    ffv1_estimate_bytes = _ceil_int_fraction(
        raw_frame_total * int(FFV1_CONSERVATIVE_FACTOR * 2), 2
    )
    final_mp4_estimate_bytes = _ceil_int_fraction(
        ffv1_estimate_bytes * int(MP4_SIZE_RATIO * 100), 100
    )

    working_bytes = pcm_bytes + ffv1_estimate_bytes + final_mp4_estimate_bytes
    if cache_enabled:
        cache_bytes = (
            _ceil_int_fraction(pcm_bytes, jobs)
            + _ceil_int_fraction(ffv1_estimate_bytes, jobs)
        )
    else:
        cache_bytes = 0
    total_bytes = working_bytes + cache_bytes
    safety_margin_bytes = _ceil_decimal_product(margin_dec, total_bytes)
    recommended_free_bytes = total_bytes + safety_margin_bytes

    gop_frames = min(frames, FFV1_GOP_FRAMES)
    ffv1_gop_bytes = yuv_frame_bytes * gop_frames
    inspect_frames = min(frames, INSPECT_LIMIT)
    inspect_frame_buffer_bytes = inspect_frames * INSPECT_FRAME_BYTES
    base_memory = PROCESS_BASE_MEMORY_BYTES
    stage_cache = cache_bytes

    chapter_working = pcm_bytes + ffv1_estimate_bytes
    chapter_temp = ffv1_gop_bytes + pcm_bytes + CHAPTER_OVERHEAD_BYTES
    chapter_peak = chapter_working + chapter_temp + stage_cache
    chapter_memory = base_memory + jobs * ffv1_gop_bytes + PCM_SEAM_WINDOW_BYTES

    if audio_value == 0:
        mix_working = 0
        mix_temp = 0
        mix_cache = 0
        mix_peak = 0
        mix_memory = base_memory
        mix_formula = (
            "audio_seconds=0: no mix artifacts or track raws; "
            "memory_peak_bytes = PROCESS_BASE_MEMORY_BYTES."
        )
    else:
        mix_working = pcm_bytes
        mix_temp = (
            (MAX_AUDIO_TRACKS + 2) * mix_float32_bytes + MIX_OVERHEAD_BYTES
        )
        mix_cache = 0
        mix_peak = mix_working + mix_temp + mix_cache
        mix_memory = (
            base_memory
            + (MAX_AUDIO_TRACKS + 2) * SOUND_SCORE_WINDOW_BYTES
            + PCM_SEAM_WINDOW_BYTES
        )
        mix_formula = (
            "working_bytes = pcm_bytes (published mix.wav); "
            "temp_bytes = (MAX_AUDIO_TRACKS 32 + 2 mixed/master) * "
            "ceil(audio_seconds * 384,000 B/s) + MIX_OVERHEAD_BYTES "
            "(48000 Hz * 2ch * 4B float32 = 23,040,000 B/min/track); "
            "cache_bytes = 0; "
            "memory_peak_bytes = PROCESS_BASE_MEMORY_BYTES + "
            "(32 + 2) * 384,000 B one-second float32 stereo windows "
            "+ 7,680 B PCM seam windows."
        )

    review_working = final_mp4_estimate_bytes
    review_temp = (
        INSPECT_FEED_ESTIMATE_BYTES
        + REVIEW_REPORT_ESTIMATE_BYTES
        + PCM_SEAM_WINDOW_BYTES
    )
    review_cache = stage_cache
    review_peak = review_working + review_temp + review_cache
    review_memory = (
        base_memory
        + inspect_frame_buffer_bytes
        + INSPECT_FEED_ESTIMATE_BYTES
        + PCM_SEAM_WINDOW_BYTES
    )

    final_working = working_bytes
    final_temp = ffv1_estimate_bytes + ffv1_gop_bytes + FINAL_OVERHEAD_BYTES
    final_cache = cache_bytes
    final_peak = final_working + final_temp + final_cache
    final_memory = base_memory + jobs * ffv1_gop_bytes + PCM_SEAM_WINDOW_BYTES

    stages: dict[str, dict[str, Any]] = {
        "chapter": {
            "working_bytes": chapter_working,
            "temp_bytes": chapter_temp,
            "cache_bytes": stage_cache,
            "peak_disk_bytes": chapter_peak,
            "memory_peak_bytes": chapter_memory,
            "jobs": jobs,
            "gop_bytes": ffv1_gop_bytes,
            "formula": (
                "working_bytes = pcm_bytes + ffv1_estimate_bytes; "
                "temp_bytes = min(frames, 12) * width*height*1.5 "
                "+ pcm_bytes + CHAPTER_OVERHEAD_BYTES; "
                "cache_bytes = cache_bytes when cache_enabled else 0; "
                "peak_disk_bytes = working + temp + cache; "
                "memory_peak_bytes = PROCESS_BASE_MEMORY_BYTES + jobs * gop_bytes "
                "+ 2 * 960 * 4 B PCM seam windows."
            ),
        },
        "mix": {
            "working_bytes": mix_working,
            "temp_bytes": mix_temp,
            "cache_bytes": mix_cache,
            "peak_disk_bytes": mix_peak,
            "memory_peak_bytes": mix_memory,
            "float32_track_bytes": mix_float32_bytes,
            "formula": mix_formula,
        },
        "review": {
            "working_bytes": review_working,
            "temp_bytes": review_temp,
            "cache_bytes": review_cache,
            "peak_disk_bytes": review_peak,
            "memory_peak_bytes": review_memory,
            "inspect_frames": inspect_frames,
            "inspect_frame_buffer_bytes": inspect_frame_buffer_bytes,
            "formula": (
                "working_bytes = final_mp4_estimate_bytes; "
                "temp_bytes = INSPECT_FEED_ESTIMATE_BYTES + "
                "REVIEW_REPORT_ESTIMATE_BYTES + 7,680 B PCM seam windows; "
                "cache_bytes = cache_bytes when cache_enabled else 0; "
                "peak_disk_bytes = working + temp + cache; "
                "memory_peak_bytes = PROCESS_BASE_MEMORY_BYTES + "
                "min(frames, 12000) * 48 * 48 + INSPECT_FEED_ESTIMATE_BYTES "
                "+ 7,680 B PCM seam windows."
            ),
        },
        "final": {
            "working_bytes": final_working,
            "temp_bytes": final_temp,
            "cache_bytes": final_cache,
            "peak_disk_bytes": final_peak,
            "memory_peak_bytes": final_memory,
            "jobs": jobs,
            "clip_snapshot_bytes": ffv1_estimate_bytes,
            "gop_bytes": ffv1_gop_bytes,
            "formula": (
                "working_bytes = pcm_bytes + ffv1_estimate_bytes + "
                "final_mp4_estimate_bytes; "
                "temp_bytes = ffv1_estimate_bytes (clip snapshot copies) + "
                "min(frames, 12) * width*height*1.5 + FINAL_OVERHEAD_BYTES; "
                "cache_bytes = cache_bytes when cache_enabled else 0; "
                "peak_disk_bytes = working + temp + cache; "
                "memory_peak_bytes = PROCESS_BASE_MEMORY_BYTES + "
                "jobs * gop_bytes + 7,680 B PCM seam windows."
            ),
        },
    }

    stage_disk_peak_bytes = max(
        int(stage["peak_disk_bytes"]) for stage in stages.values()
    )
    total_peak_disk_bytes = max(total_bytes, stage_disk_peak_bytes)
    memory_peak_bytes = max(
        int(stage["memory_peak_bytes"]) for stage in stages.values()
    )
    peak_temp_bytes = max(int(stage["temp_bytes"]) for stage in stages.values())
    peak_cache_bytes = max(int(stage["cache_bytes"]) for stage in stages.values())
    peak_safety_margin_bytes = _ceil_decimal_product(
        margin_dec, total_peak_disk_bytes
    )
    peak_recommended_free_bytes = total_peak_disk_bytes + peak_safety_margin_bytes

    constants = {
        "FFV1_CONSERVATIVE_FACTOR": FFV1_CONSERVATIVE_FACTOR,
        "MP4_SIZE_RATIO": MP4_SIZE_RATIO,
        "DEFAULT_MARGIN_RATIO": DEFAULT_MARGIN_RATIO,
        "AUDIO_SAMPLE_RATE": AUDIO_SAMPLE_RATE,
        "AUDIO_CHANNELS": AUDIO_CHANNELS,
        "PCM_BYTES_PER_SAMPLE": PCM_BYTES_PER_SAMPLE,
        "FLOAT32_BYTES_PER_SAMPLE": FLOAT32_BYTES_PER_SAMPLE,
        "AUDIO_PCM_BYTES_PER_SECOND": AUDIO_PCM_BYTES_PER_SECOND,
        "AUDIO_FLOAT32_BYTES_PER_SECOND": AUDIO_FLOAT32_BYTES_PER_SECOND,
        "MIX_WINDOW_SAMPLES": MIX_WINDOW_SAMPLES,
        "PCM_WINDOW_BYTES": PCM_WINDOW_BYTES,
        "PCM_SEAM_WINDOW_BYTES": PCM_SEAM_WINDOW_BYTES,
        "MAX_AUDIO_TRACKS": MAX_AUDIO_TRACKS,
        "SOUND_SCORE_WINDOW_BYTES": SOUND_SCORE_WINDOW_BYTES,
        "FFV1_GOP_FRAMES": FFV1_GOP_FRAMES,
        "MAX_EQUAL_SHOT_BATCH_FRAMES": MAX_EQUAL_SHOT_BATCH_FRAMES,
        "INSPECT_SIDE": INSPECT_SIDE,
        "INSPECT_LIMIT": INSPECT_LIMIT,
        "INSPECT_FRAME_BYTES": INSPECT_FRAME_BYTES,
        "PROCESS_BASE_MEMORY_BYTES": PROCESS_BASE_MEMORY_BYTES,
        "CHAPTER_OVERHEAD_BYTES": CHAPTER_OVERHEAD_BYTES,
        "MIX_OVERHEAD_BYTES": MIX_OVERHEAD_BYTES,
        "INSPECT_FEED_ESTIMATE_BYTES": INSPECT_FEED_ESTIMATE_BYTES,
        "REVIEW_REPORT_ESTIMATE_BYTES": REVIEW_REPORT_ESTIMATE_BYTES,
        "FINAL_OVERHEAD_BYTES": FINAL_OVERHEAD_BYTES,
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "tool_versions": _tool_versions(),
        "estimate_note": (
            "Deterministic conservative budget from static AVS constants. "
            "FFV1 and MP4 sizes are estimates, not measured encode peaks."
        ),
        "formula": ESTIMATE_FORMULA,
        "constants": constants,
        "inputs": {
            "width": width,
            "height": height,
            "fps": fps,
            "frames": frames,
            "audio_seconds": audio_value,
            "jobs": jobs,
            "cache_enabled": cache_enabled,
            "margin_ratio": margin_value,
        },
        "pcm_bytes": pcm_bytes,
        "ffv1_estimate_bytes": ffv1_estimate_bytes,
        "final_mp4_estimate_bytes": final_mp4_estimate_bytes,
        "working_bytes": working_bytes,
        "cache_bytes": cache_bytes,
        "total_bytes": total_bytes,
        "safety_margin_bytes": safety_margin_bytes,
        "recommended_free_bytes": recommended_free_bytes,
        "memory_peak_bytes": memory_peak_bytes,
        "peak_temp_bytes": peak_temp_bytes,
        "peak_cache_bytes": peak_cache_bytes,
        "final_composition_peak_bytes": final_peak,
        "stage_disk_peak_bytes": stage_disk_peak_bytes,
        "total_peak_disk_bytes": total_peak_disk_bytes,
        "peak_disk_bytes": total_peak_disk_bytes,
        "peak_safety_margin_bytes": peak_safety_margin_bytes,
        "peak_recommended_free_bytes": peak_recommended_free_bytes,
        "stages": stages,
    }


def _validated_existing_path(path: str | os.PathLike[str], *, label: str = "path") -> Path:
    try:
        raw = os.fspath(path)
    except TypeError as exc:
        raise BudgetError(f"{label} must be a filesystem path") from exc
    if type(raw) is not str or not raw.strip():
        raise BudgetError(f"{label} must be a non-empty filesystem path")
    if len(raw) > 4096 or "\0" in raw:
        raise BudgetError(f"{label} exceeds the supported path length or is invalid")
    lexical = Path(raw)
    if not lexical.is_absolute():
        if lexical.drive or lexical.root:
            raise BudgetError(f"{label} must not be drive-relative")
        lexical = Path.cwd() / lexical
    anchor = lexical.anchor
    if anchor:
        current = Path(anchor)
        if not os.path.lexists(current):
            raise FileNotFoundError(f"{label} does not exist: {_public_path(raw)}")
        try:
            root_info = os.lstat(current)
        except OSError as exc:
            raise BudgetError(
                f"{label} cannot be inspected: {_public_path(raw)}"
            ) from exc
        if _is_reparse_stat(root_info):
            raise BudgetError(f"{label} anchor is a symlink/reparse point")
        remaining = lexical.parts[1:]
    else:
        current = Path(".")
        remaining = lexical.parts

    for part in remaining:
        current = current / part
        if not os.path.lexists(current):
            raise FileNotFoundError(f"{label} does not exist: {_public_path(raw)}")
        try:
            info = os.lstat(current)
        except OSError as exc:
            raise BudgetError(
                f"{label} cannot be inspected: {_public_path(raw)}"
            ) from exc
        if _is_reparse_stat(info) and not _is_macos_system_alias(current):
            raise BudgetError(
                f"{label} or parent is a symlink/reparse point: {_public_path(current)}"
            )
    return Path(raw)


def existing_budget_anchor(path: str | os.PathLike[str]) -> Path:
    """Return path if it lexists, otherwise its nearest existing ancestor."""
    candidate = Path(path)
    if not candidate.is_absolute():
        if candidate.drive or candidate.root:
            raise BudgetError("path must not be drive-relative")
        candidate = Path.cwd() / candidate
    while not os.path.lexists(candidate):
        parent = candidate.parent
        if parent == candidate:
            return candidate
        candidate = parent
    return candidate


def _disk_available_bytes(path: Path) -> int:
    usage = shutil.disk_usage(path)
    free = usage.free
    if type(free) is not int or free < 0:
        raise BudgetError("filesystem reported an invalid available byte count")
    if free > MAX_AVAILABLE_BYTES:
        raise BudgetError("filesystem available bytes exceed the supported maximum")
    return free


def check_disk_budget(
    path: str | os.PathLike[str],
    required_bytes: int,
    *,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
    available_bytes: int | None = None,
) -> dict[str, Any]:
    """Read-only single-figure disk preflight; existing keyword signature is preserved."""
    margin_value, margin_dec = _validate_margin_ratio(margin_ratio)
    required = _strict_byte_count(
        required_bytes, "required_bytes", maximum=MAX_REQUIRED_BYTES
    )
    target = _validated_existing_path(path)
    if available_bytes is None:
        available = _disk_available_bytes(target)
    else:
        available = _strict_byte_count(
            available_bytes, "available_bytes", maximum=MAX_AVAILABLE_BYTES
        )
    required_with_margin = _required_with_margin(required, margin_dec)
    shortfall = max(0, required_with_margin - available)
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_versions": _tool_versions(),
        "mode": "disk",
        "path": _public_path(target),
        "available_bytes": available,
        "required_bytes": required,
        "margin_ratio": margin_value,
        "required_with_margin": required_with_margin,
        "ok": shortfall == 0,
        "shortfall_bytes": shortfall,
    }


def _probe_available_memory_bytes() -> int | None:
    """Return currently available physical memory in bytes, or None if unknown."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class MemoryStatusEx(ctypes.Structure):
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

            status = MemoryStatusEx()
            status.dwLength = ctypes.sizeof(MemoryStatusEx)
            probe = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
            probe.argtypes = [ctypes.POINTER(MemoryStatusEx)]
            probe.restype = wintypes.BOOL
            if not probe(ctypes.byref(status)):
                return None
            value = int(status.ullAvailPhys)
            return value if 0 <= value <= MAX_MEMORY_BYTES else None
        if sys.platform == "darwin":
            return _probe_darwin_available_memory_bytes()
        proc_meminfo = Path("/proc/meminfo")
        if proc_meminfo.is_file():
            with proc_meminfo.open("r", encoding="ascii") as stream:
                for line in stream:
                    if line.startswith("MemAvailable:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            value = int(parts[1]) * 1024
                            return value if 0 <= value <= MAX_MEMORY_BYTES else None
            return None
        if hasattr(os, "sysconf"):
            pages = int(os.sysconf("SC_AVPHYS_PAGES"))
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            value = pages * page_size
            return value if 0 <= value <= MAX_MEMORY_BYTES else None
    except (OSError, ValueError, AttributeError, ImportError):
        return None
    return None


def check_start_budget(
    path: str | os.PathLike[str],
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int | None = None,
    frames: int = 1,
    audio_seconds: float = 60,
    jobs: int = 1,
    cache_enabled: bool = True,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
    available_bytes: int | None = None,
    memory_available_bytes: int | None = None,
) -> dict[str, Any]:
    """Composite start gate checking every disk stage, total peak, and memory peak."""
    margin_value, margin_dec = _validate_margin_ratio(margin_ratio)
    fps_value = 24 if fps is None else fps
    budget = estimate_budget(
        width,
        height,
        fps_value,
        frames,
        audio_seconds=audio_seconds,
        jobs=jobs,
        cache_enabled=cache_enabled,
        margin_ratio=margin_value,
    )
    target = _validated_existing_path(path)
    if available_bytes is None:
        available = _disk_available_bytes(target)
    else:
        available = _strict_byte_count(
            available_bytes, "available_bytes", maximum=MAX_AVAILABLE_BYTES
        )

    stage_order = ("chapter", "mix", "review", "final")
    stage_shortfalls: dict[str, int | None] = {}
    stage_results: dict[str, dict[str, Any]] = {}
    stages: dict[str, dict[str, Any]] = {}
    for name in stage_order:
        stage = budget["stages"][name]
        peak = int(stage["peak_disk_bytes"])
        required = _required_with_margin(peak, margin_dec)
        shortfall = max(0, required - available)
        stage_ok = shortfall == 0
        stage_shortfalls[name] = shortfall
        gate = {
            "peak_disk_bytes": peak,
            "required_with_margin": required,
            "available_bytes": available,
            "margin_ratio": margin_value,
            "ok": stage_ok,
            "shortfall_bytes": shortfall,
        }
        stage_results[name] = gate
        stages[name] = {**stage, **gate}

    total_peak = int(budget["total_peak_disk_bytes"])
    total_required = max(
        int(budget["peak_recommended_free_bytes"]),
        int(budget["recommended_free_bytes"]),
    )
    total_shortfall = max(0, total_required - available)
    stage_shortfalls["total"] = total_shortfall

    memory_peak = int(budget["memory_peak_bytes"])
    if memory_available_bytes is None:
        memory_available = _probe_available_memory_bytes()
        memory_checked = memory_available is not None
    else:
        memory_available = _strict_byte_count(
            memory_available_bytes,
            "memory_available_bytes",
            maximum=MAX_MEMORY_BYTES,
        )
        memory_checked = True
    if memory_checked and memory_available is not None:
        memory_shortfall: int | None = max(0, memory_peak - memory_available)
        memory_ok = memory_shortfall == 0
    else:
        memory_shortfall = None
        memory_ok = False
    stage_shortfalls["memory"] = memory_shortfall

    disk_ok = all(
        int(stage_shortfalls[name] or 0) == 0
        for name in (*stage_order, "total")
    )
    blocked_stages = [
        name
        for name in (*stage_order, "total", "memory")
        if stage_shortfalls[name] is None or int(stage_shortfalls[name] or 0) > 0
    ]
    ok = disk_ok and memory_ok

    return {
        "schema_version": SCHEMA_VERSION,
        "tool_versions": _tool_versions(),
        "mode": "start_budget",
        "path": _public_path(target),
        "ok": ok,
        "ready_for_start": ok,
        "disk_ok": disk_ok,
        "memory_ok": memory_ok,
        "memory_checked": memory_checked,
        "available_bytes": available,
        "required_bytes": int(budget["total_bytes"]),
        "required_with_margin": total_required,
        "peak_required_with_margin": int(budget["peak_recommended_free_bytes"]),
        "shortfall_bytes": total_shortfall,
        "disk_shortfall_bytes": total_shortfall,
        "memory_available_bytes": memory_available,
        "memory_peak_bytes": memory_peak,
        "memory_shortfall_bytes": memory_shortfall,
        "blocked_stages": blocked_stages,
        "stage_shortfalls": stage_shortfalls,
        "stage_results": stage_results,
        "stages": stages,
        "final_composition_peak_bytes": int(budget["final_composition_peak_bytes"]),
        "stage_disk_peak_bytes": int(budget["stage_disk_peak_bytes"]),
        "total_peak_disk_bytes": total_peak,
        "margin_ratio": margin_value,
        "budget": budget,
    }


def require_start_budget(
    path: str | os.PathLike[str],
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int | None = None,
    frames: int = 1,
    audio_seconds: float = 60,
    jobs: int = 1,
    cache_enabled: bool = True,
    margin_ratio: float = DEFAULT_MARGIN_RATIO,
    available_bytes: int | None = None,
    memory_available_bytes: int | None = None,
    stage: str | None = None,
) -> dict[str, Any]:
    """Run check_start_budget() and raise BudgetError when start is blocked."""
    report = check_start_budget(
        path,
        width=width,
        height=height,
        fps=fps,
        frames=frames,
        audio_seconds=audio_seconds,
        jobs=jobs,
        cache_enabled=cache_enabled,
        margin_ratio=margin_ratio,
        available_bytes=available_bytes,
        memory_available_bytes=memory_available_bytes,
    )
    if not report.get("ok") or not report.get("ready_for_start"):
        blocked = ", ".join(str(item) for item in report.get("blocked_stages", ())) or "unknown"
        prefix = f"{stage}: " if stage else ""
        raise BudgetError(
            f"{prefix}start budget check failed (blocked: {blocked}; "
            f"disk_shortfall_bytes={report.get('disk_shortfall_bytes')}, "
            f"memory_shortfall_bytes={report.get('memory_shortfall_bytes')})"
        )
    return report


def _probe_darwin_available_memory_bytes() -> int | None:
    """Query macOS available physical memory via Mach host_statistics64."""
    import ctypes
    import ctypes.util

    libc_name = ctypes.util.find_library("c")
    if not libc_name:
        return None
    libc = ctypes.CDLL(libc_name)

    class VMStatistics64(ctypes.Structure):
        _fields_ = [
            ("free_count", ctypes.c_uint32),
            ("active_count", ctypes.c_uint32),
            ("inactive_count", ctypes.c_uint32),
            ("wire_count", ctypes.c_uint32),
            ("zero_fill_count", ctypes.c_uint64),
            ("reactivations", ctypes.c_uint64),
            ("pageins", ctypes.c_uint64),
            ("pageouts", ctypes.c_uint64),
            ("faults", ctypes.c_uint64),
            ("cow_faults", ctypes.c_uint64),
            ("lookups", ctypes.c_uint64),
            ("hits", ctypes.c_uint64),
            ("purges", ctypes.c_uint64),
            ("purgeable_count", ctypes.c_uint32),
            ("speculative_count", ctypes.c_uint32),
            ("decompressions", ctypes.c_uint64),
            ("compressions", ctypes.c_uint64),
            ("swapins", ctypes.c_uint64),
            ("swapouts", ctypes.c_uint64),
            ("compressor_page_count", ctypes.c_uint32),
            ("throttled_count", ctypes.c_uint32),
            ("external_page_count", ctypes.c_uint32),
            ("internal_page_count", ctypes.c_uint32),
            ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
        ]

    host_vm_info64 = 4
    count = ctypes.c_uint32(ctypes.sizeof(VMStatistics64) // 4)
    stats = VMStatistics64()
    libc.mach_host_self.restype = ctypes.c_uint32
    libc.host_statistics64.argtypes = [
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.POINTER(VMStatistics64),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    libc.host_statistics64.restype = ctypes.c_int
    if libc.host_statistics64(
        libc.mach_host_self(), host_vm_info64, ctypes.byref(stats), ctypes.byref(count)
    ) != 0:
        return None
    page_size = int(os.sysconf("SC_PAGE_SIZE"))
    value = int(stats.free_count + stats.inactive_count) * page_size
    return value if 0 <= value <= MAX_MEMORY_BYTES else None


def _is_macos_system_alias(path: Path) -> bool:
    """Return True only for immutable macOS root aliases (/tmp, /var, /etc -> private/*)."""
    if sys.platform != "darwin":
        return False
    parts = path.parts
    if len(parts) != 2 or parts[0] != "/" or parts[1] not in ("tmp", "var", "etc"):
        return False
    try:
        return os.readlink(path) == f"private/{parts[1]}"
    except OSError:
        return False


def _is_reparse_stat(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & FILE_ATTRIBUTE_REPARSE_POINT)


def _is_link_or_reparse(path: str | os.PathLike[str]) -> bool:
    """Return True when the existing path is a symlink, junction, or reparse point."""
    try:
        if not os.path.lexists(path):
            return False
        return _is_reparse_stat(os.lstat(path))
    except OSError:
        return False


def _validated_root_argument(cache_root: str | os.PathLike[str]) -> Path:
    try:
        raw = os.fspath(cache_root)
    except TypeError as exc:
        raise BudgetError("cache_root must be a filesystem path") from exc
    if type(raw) is not str or not raw.strip():
        raise BudgetError("cache_root must be a non-empty filesystem path")
    if len(raw) > 4096 or "\0" in raw:
        raise BudgetError("cache_root exceeds the supported path length or is invalid")
    path = Path(raw)
    if not path.is_absolute():
        path = Path.cwd() / path
    if any(part == ".." for part in path.parts):
        raise BudgetError("cache_root must not contain parent traversal segments")
    return path


def _checked_root(cache_root: str | os.PathLike[str]) -> Path:
    """Validate every existing path component before calling Path.resolve()."""
    lexical = _validated_root_argument(cache_root)
    anchor = lexical.anchor
    if anchor:
        current = Path(anchor)
        if not os.path.lexists(current):
            raise BudgetError(
                f"cache_root does not exist: {_public_path(lexical)}"
            )
        root_info = os.lstat(current)
        if _is_reparse_stat(root_info):
            raise BudgetError("cache_root anchor is a symlink/reparse point")
        remaining = lexical.parts[1:]
    else:
        current = Path(".")
        root_info = None
        remaining = lexical.parts

    final_info = root_info
    for part in remaining:
        current = current / part
        if not os.path.lexists(current):
            raise BudgetError(
                f"cache_root does not exist: {_public_path(lexical)}"
            )
        info = os.lstat(current)
        if _is_reparse_stat(info):
            if _is_macos_system_alias(current):
                info = os.stat(current)
            else:
                raise BudgetError(
                    f"cache_root or parent is a symlink/reparse point: {part}"
                )
        final_info = info
    if final_info is None or not stat.S_ISDIR(final_info.st_mode):
        raise BudgetError(
            f"cache_root must be a directory: {_public_path(lexical)}"
        )
    # Every component was verified as a real directory before resolution.
    return lexical.resolve(strict=True)


def _validate_manifest_name(manifest_name: Any) -> str:
    if type(manifest_name) is not str:
        raise BudgetError("manifest_name must be a string")
    if (
        not manifest_name
        or not is_safe_relative_path(manifest_name)
        or "/" in manifest_name
    ):
        raise BudgetError(
            "manifest_name must be a simple filename inside cache_root"
        )
    return manifest_name


def _validate_owner_slug(owner_id: Any) -> str:
    if type(owner_id) is str and len(owner_id) > 4096:
        raise BudgetError("owner_id exceeds the supported length")
    if (
        type(owner_id) is not str
        or len(owner_id) > MAX_OWNER_SLUG_LENGTH
        or ".." in owner_id
        or not _OWNER_SLUG_RE.fullmatch(owner_id)
    ):
        raise BudgetError(
            "owner_id must be a safe slug of letters, digits, '.', '_' or '-'"
        )
    return owner_id


def _validate_cache_dir(cache_dir: Any, manifest_name: str) -> str:
    if type(cache_dir) is str and len(cache_dir) > 4096:
        raise BudgetError("cache_dir exceeds the supported length")
    if type(cache_dir) is not str or not is_safe_relative_path(cache_dir):
        raise BudgetError("cache_dir must be a safe relative path inside cache_root")
    parts = cache_dir.split("/")
    reserved = {
        manifest_name.casefold(),
        f".{manifest_name}.tmp".casefold(),
    }
    if parts[0].casefold() in reserved:
        raise BudgetError("cache_dir must not overlap the ownership manifest")
    return cache_dir


def _cache_dir_parts(cache_dir: str) -> tuple[str, ...]:
    return tuple(cache_dir.split("/"))


def _cache_dirs_overlap(left: str, right: str) -> bool:
    left_parts, right_parts = _cache_dir_parts(left), _cache_dir_parts(right)
    common = min(len(left_parts), len(right_parts))
    return left_parts[:common] == right_parts[:common]


def _is_strict_iso_datetime(value: Any) -> bool:
    if type(value) is not str or len(value) > 64:
        return False
    if "T" not in value and " " not in value:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _validate_manifest_entry(
    entry: Any, *, manifest_name: str = OWNERSHIP_FILENAME
) -> dict[str, Any]:
    if type(entry) is not dict:
        raise OwnershipManifestError("ownership manifest entry must be an object")
    expected = {"owner_id", "cache_dir", "bytes", "created_at"}
    if set(entry) != expected:
        raise OwnershipManifestError(
            "ownership manifest entry keys do not match the v1 contract"
        )
    try:
        owner = _validate_owner_slug(entry["owner_id"])
        cache_dir = _validate_cache_dir(entry["cache_dir"], manifest_name)
        entry_bytes = _strict_byte_count(
            entry["bytes"], "bytes", maximum=MAX_OWNER_BYTES
        )
    except BudgetError as exc:
        raise OwnershipManifestError(str(exc)) from exc
    created_at = entry["created_at"]
    if not _is_strict_iso_datetime(created_at):
        raise OwnershipManifestError(
            "created_at must be a timezone-aware ISO-8601 datetime with a time"
        )
    return {
        "owner_id": owner,
        "cache_dir": cache_dir,
        "bytes": entry_bytes,
        "created_at": created_at,
    }


def _validate_manifest_document(
    document: Any, *, manifest_name: str = OWNERSHIP_FILENAME
) -> dict[str, Any]:
    if type(document) is not dict or set(document) != {"schema_version", "entries"}:
        raise OwnershipManifestError(
            "ownership manifest must contain exactly schema_version and entries"
        )
    if document["schema_version"] != OWNERSHIP_SCHEMA_VERSION:
        raise OwnershipManifestError("unsupported ownership manifest schema_version")
    entries = document["entries"]
    if type(entries) is not list:
        raise OwnershipManifestError("ownership manifest entries must be a list")
    if len(entries) > MAX_MANIFEST_ENTRIES:
        raise OwnershipManifestError("ownership manifest has too many entries")

    normalized: list[dict[str, Any]] = []
    total_bytes = 0
    for raw_entry in entries:
        entry = _validate_manifest_entry(raw_entry, manifest_name=manifest_name)
        for existing in normalized:
            if _cache_dirs_overlap(existing["cache_dir"], entry["cache_dir"]):
                raise OwnershipManifestError(
                    "ownership manifest has duplicate or overlapping cache_dir entries"
                )
        total_bytes += entry["bytes"]
        if total_bytes > MAX_BYTE_QUANTITY:
            raise OwnershipManifestError(
                "ownership manifest total bytes exceed the supported maximum"
            )
        normalized.append(entry)
    return {"schema_version": OWNERSHIP_SCHEMA_VERSION, "entries": normalized}


def _manifest_path(root: Path, manifest_name: str) -> Path:
    return root / manifest_name


def _load_manifest(
    cache_root: str | os.PathLike[str],
    manifest_name: str = OWNERSHIP_FILENAME,
) -> dict[str, Any]:
    """Load and strictly validate the ownership manifest; never guess on damage."""
    name = _validate_manifest_name(manifest_name)
    root = _checked_root(cache_root)
    path = _manifest_path(root, name)
    if not os.path.lexists(path):
        raise OwnershipManifestError("ownership manifest is missing")
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise OwnershipManifestError("ownership manifest cannot be read") from exc
    if _is_reparse_stat(info) or not stat.S_ISREG(info.st_mode):
        raise OwnershipManifestError(
            "ownership manifest must be a regular file inside cache_root"
        )
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_MANIFEST_BYTES + 1)
    except OSError as exc:
        raise OwnershipManifestError("ownership manifest cannot be read") from exc
    if len(data) > MAX_MANIFEST_BYTES:
        raise OwnershipManifestError("ownership manifest exceeds the size limit")
    try:
        raw = loads_strict_json(data, max_bytes=MAX_MANIFEST_BYTES)
    except (ValueError, RecursionError, UnicodeError) as exc:
        raise OwnershipManifestError("ownership manifest is not strict JSON") from exc
    return _validate_manifest_document(raw, manifest_name=name)


def _write_manifest(
    root: Path,
    manifest_name: str,
    manifest: dict[str, Any],
) -> None:
    """Atomically write a validated manifest after re-checking root and targets."""
    name = _validate_manifest_name(manifest_name)
    checked = _checked_root(root)
    validated = _validate_manifest_document(manifest, manifest_name=name)
    target = _manifest_path(checked, name)
    temp = checked / f".{name}.tmp"
    for candidate, label in ((target, "manifest"), (temp, "manifest temp file")):
        if os.path.lexists(candidate):
            info = os.lstat(candidate)
            if _is_reparse_stat(info) or not stat.S_ISREG(info.st_mode):
                raise OwnershipManifestError(
                    f"{label} must be a regular file inside cache_root"
                )

    payload = (
        json.dumps(
            validated,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    try:
        with temp.open("wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if os.path.lexists(target) and _is_link_or_reparse(target):
            raise OwnershipManifestError(
                "manifest target became a symlink/reparse point"
            )
        os.replace(temp, target)
    except OSError as exc:
        try:
            if os.path.lexists(temp) and stat.S_ISREG(os.lstat(temp).st_mode):
                temp.unlink()
        except OSError:
            pass
        raise OwnershipManifestError("failed to write ownership manifest") from exc


def _resolve_registered_dir(
    root: Path,
    cache_dir: str,
    *,
    require_exists: bool,
    manifest_name: str = OWNERSHIP_FILENAME,
) -> Path:
    """Validate existing components without following links, then resolve safely."""
    relative = _validate_cache_dir(cache_dir, manifest_name)
    current = root
    exists = True
    for part in _cache_dir_parts(relative):
        current = current / part
        if not os.path.lexists(current):
            exists = False
            break
        info = os.lstat(current)
        if _is_reparse_stat(info):
            raise BudgetError(
                f"symlink/reparse path component rejected: {part}"
            )
        if not stat.S_ISDIR(info.st_mode):
            raise BudgetError(
                f"cache directory component is not a directory: {part}"
            )
    if require_exists and not exists:
        raise OwnershipManifestError("registered cache directory is missing")
    candidate = root.joinpath(*_cache_dir_parts(relative))
    resolved = candidate.resolve(strict=exists)
    if resolved == root or not resolved.is_relative_to(root):
        raise OwnershipManifestError("cache directory escapes cache_root")
    return resolved


def _safe_target_under_root(root: Path, cache_dir: str) -> Path:
    return _resolve_registered_dir(root, cache_dir, require_exists=True)


def _validate_tree_no_links(target: Path) -> None:
    """Reject any symlink, junction, reparse point, or unusual entry in a tree."""
    root_info = os.lstat(target)
    if _is_reparse_stat(root_info) or not stat.S_ISDIR(root_info.st_mode):
        raise BudgetError("cache directory must be a real directory")
    stack = [target]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    child = Path(entry.path)
                    try:
                        info = os.lstat(child)
                    except OSError as exc:
                        raise BudgetError(
                            "cache directory entry cannot be stat-checked"
                        ) from exc
                    if _is_reparse_stat(info):
                        raise BudgetError(
                            "symlink/reparse path inside cache directory rejected"
                        )
                    if stat.S_ISDIR(info.st_mode):
                        stack.append(child)
                    elif not stat.S_ISREG(info.st_mode):
                        raise BudgetError(
                            "unsupported file type inside cache directory"
                        )
        except OSError as exc:
            raise BudgetError("cache directory tree cannot be scanned") from exc


def register_owner(
    cache_root: str | os.PathLike[str],
    owner_id: str,
    cache_dir: str,
    bytes: int,
    *,
    manifest_name: str = OWNERSHIP_FILENAME,
) -> dict[str, Any]:
    """Register or update one owner directory inside a verified cache root."""
    name = _validate_manifest_name(manifest_name)
    owner = _validate_owner_slug(owner_id)
    directory = _validate_cache_dir(cache_dir, name)
    entry_bytes = _strict_byte_count(bytes, "bytes", maximum=MAX_OWNER_BYTES)
    root = _checked_root(cache_root)
    _resolve_registered_dir(
        root, directory, require_exists=False, manifest_name=name
    )

    path = _manifest_path(root, name)
    if os.path.lexists(path):
        manifest = _load_manifest(root, name)
    else:
        manifest = {"schema_version": OWNERSHIP_SCHEMA_VERSION, "entries": []}

    entries = [dict(item) for item in manifest["entries"]]
    existing_index = None
    for index, item in enumerate(entries):
        if item["owner_id"] == owner and item["cache_dir"] == directory:
            existing_index = index
            continue
        if _cache_dirs_overlap(item["cache_dir"], directory):
            raise BudgetError(
                "cache directory conflicts with an existing registered directory"
            )

    if existing_index is not None:
        entries[existing_index]["bytes"] = entry_bytes
    else:
        entries.append(
            {
                "owner_id": owner,
                "cache_dir": directory,
                "bytes": entry_bytes,
                "created_at": _utc_now_iso(),
            }
        )

    updated = _validate_manifest_document(
        {"schema_version": OWNERSHIP_SCHEMA_VERSION, "entries": entries},
        manifest_name=name,
    )
    _write_manifest(root, name, updated)
    return updated


def _compute_prune_plan(
    manifest: dict[str, Any],
    owner_id: str,
    keep_bytes: int,
) -> dict[str, Any]:
    target_entries = [
        dict(entry)
        for entry in manifest["entries"]
        if entry["owner_id"] == owner_id
    ]
    if not target_entries:
        raise BudgetError("owner is not registered in the ownership manifest")

    total_bytes = sum(entry["bytes"] for entry in target_entries)
    remaining = total_bytes
    candidates = sorted(
        target_entries,
        key=lambda entry: (-entry["bytes"], entry["cache_dir"]),
    )
    delete_entries: list[dict[str, Any]] = []
    for entry in candidates:
        if remaining <= keep_bytes:
            break
        delete_entries.append(entry)
        remaining -= entry["bytes"]

    selected = {(entry["owner_id"], entry["cache_dir"]) for entry in delete_entries}
    kept_entries = [
        entry
        for entry in target_entries
        if (entry["owner_id"], entry["cache_dir"]) not in selected
    ]
    freed_bytes = sum(entry["bytes"] for entry in delete_entries)
    return {
        "delete_entries": delete_entries,
        "delete_dirs": [entry["cache_dir"] for entry in delete_entries],
        "kept_entries": kept_entries,
        "kept": [dict(entry) for entry in kept_entries],
        "freed_bytes": freed_bytes,
        "planned_freed_bytes": freed_bytes,
        "kept_bytes": remaining,
        "total_owner_bytes": total_bytes,
    }


def plan_prune(
    cache_root: str | os.PathLike[str],
    owner_id: str,
    keep_bytes: int,
    *,
    manifest_name: str = OWNERSHIP_FILENAME,
) -> dict[str, Any]:
    """Compute a deterministic dry-run prune plan without writing or deleting."""
    name = _validate_manifest_name(manifest_name)
    owner = _validate_owner_slug(owner_id)
    keep = _strict_byte_count(keep_bytes, "keep_bytes", maximum=MAX_KEEP_BYTES)
    root = _checked_root(cache_root)
    manifest = _load_manifest(root, name)
    plan = _compute_prune_plan(manifest, owner, keep)
    for entry in plan["delete_entries"]:
        _resolve_registered_dir(
            root, entry["cache_dir"], require_exists=False, manifest_name=name
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_versions": _tool_versions(),
        "mode": "prune",
        "cache_root": _public_path(root),
        "owner_id": owner,
        "keep_bytes": keep,
        "applied": False,
        "delete_dirs": plan["delete_dirs"],
        "delete_entries": plan["delete_entries"],
        "kept_entries": plan["kept_entries"],
        "kept": plan["kept"],
        "freed_bytes": plan["planned_freed_bytes"],
        "planned_freed_bytes": plan["planned_freed_bytes"],
        "kept_bytes": plan["kept_bytes"],
        "total_owner_bytes": plan["total_owner_bytes"],
    }


def apply_prune(
    cache_root: str | os.PathLike[str],
    owner_id: str,
    keep_bytes: int,
    *,
    confirm: bool = False,
    manifest_name: str = OWNERSHIP_FILENAME,
) -> dict[str, Any]:
    """Dry-run unless confirm=True; delete only registered target-owner directories."""
    if type(confirm) is not bool:
        raise BudgetError("confirm must be a boolean")
    name = _validate_manifest_name(manifest_name)
    owner = _validate_owner_slug(owner_id)
    keep = _strict_byte_count(keep_bytes, "keep_bytes", maximum=MAX_KEEP_BYTES)
    root = _checked_root(cache_root)
    initial_plan = plan_prune(root, owner, keep, manifest_name=name)
    if not confirm:
        return {
            **initial_plan,
            "applied": False,
            "freed_bytes": 0,
            "planned_freed_bytes": initial_plan["freed_bytes"],
            "deleted": [],
        }

    # Re-read the manifest and re-derive the plan after the public dry-run call.
    manifest = _load_manifest(root, name)
    fresh_plan = _compute_prune_plan(manifest, owner, keep)
    selected = fresh_plan["delete_entries"]
    targets: list[tuple[dict[str, Any], Path]] = []
    for entry in selected:
        target = _safe_target_under_root(root, entry["cache_dir"])
        _validate_tree_no_links(target)
        targets.append((entry, target))

    deleted: list[dict[str, Any]] = []
    freed_bytes = 0
    for entry, target in targets:
        # Re-check root, path containment, and tree links immediately before delete.
        current_root = _checked_root(root)
        revalidated = _safe_target_under_root(current_root, entry["cache_dir"])
        if revalidated != target or revalidated == current_root:
            raise OwnershipManifestError(
                "cache directory changed before confirmed deletion"
            )
        _validate_tree_no_links(revalidated)
        try:
            shutil.rmtree(revalidated)
        except OSError as exc:
            raise OwnershipManifestError(
                "failed to remove a registered cache directory"
            ) from exc
        if os.path.lexists(revalidated):
            raise OwnershipManifestError(
                "registered cache directory remains after deletion"
            )
        deleted.append(entry)
        freed_bytes += int(entry["bytes"])

    if deleted:
        deleted_keys = {
            (entry["owner_id"], entry["cache_dir"]) for entry in deleted
        }
        remaining_entries = [
            dict(entry)
            for entry in manifest["entries"]
            if (entry["owner_id"], entry["cache_dir"]) not in deleted_keys
        ]
        updated = _validate_manifest_document(
            {"schema_version": OWNERSHIP_SCHEMA_VERSION, "entries": remaining_entries},
            manifest_name=name,
        )
        _write_manifest(root, name, updated)

    return {
        "schema_version": SCHEMA_VERSION,
        "tool_versions": _tool_versions(),
        "mode": "prune",
        "cache_root": _public_path(root),
        "owner_id": owner,
        "keep_bytes": keep,
        "applied": True,
        "delete_dirs": fresh_plan["delete_dirs"],
        "delete_entries": selected,
        "deleted": deleted,
        "kept_entries": fresh_plan["kept_entries"],
        "kept": fresh_plan["kept"],
        "freed_bytes": freed_bytes,
        "planned_freed_bytes": fresh_plan["planned_freed_bytes"],
        "kept_bytes": fresh_plan["kept_bytes"],
        "total_owner_bytes": fresh_plan["total_owner_bytes"],
    }


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise BudgetError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
        prog="python -B -m avs.budget",
        description="Deterministic AVS budget estimation and cache ownership pruning.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--estimate", action="store_true")
    mode.add_argument("--check", metavar="PATH")
    mode.add_argument("--prune", metavar="CACHE_ROOT")
    parser.add_argument("--width")
    parser.add_argument("--height")
    parser.add_argument("--fps")
    parser.add_argument("--frames")
    parser.add_argument("--audio-seconds", dest="audio_seconds")
    parser.add_argument("--jobs")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--margin")
    parser.add_argument("--required")
    parser.add_argument("--available-bytes", dest="available_bytes")
    parser.add_argument("--memory-available-bytes", dest="memory_available_bytes")
    parser.add_argument("--owner")
    parser.add_argument("--keep-bytes", dest="keep_bytes")
    parser.add_argument("--apply", action="store_true")
    return parser


def _parse_cli_int(raw: str | None, name: str) -> int | None:
    if type(raw) is not str:
        return None
    text = raw.strip()
    if not text or len(text) > _MAX_CLI_NUMBER_CHARS:
        raise BudgetError(f"{name} must be an integer within supported bounds")
    if text[0] not in "+-0123456789" or any(
        ch not in "+-0123456789" for ch in text
    ):
        raise BudgetError(f"{name} must be an integer within supported bounds")
    try:
        return int(text, 10)
    except (ValueError, OverflowError) as exc:
        raise BudgetError(f"{name} must be an integer within supported bounds") from exc


def _parse_cli_float(raw: str | None, name: str) -> int | float | None:
    if type(raw) is not str:
        return None
    text = raw.strip()
    if not text or len(text) > _MAX_CLI_NUMBER_CHARS:
        raise BudgetError(f"{name} must be a finite number within supported bounds")
    try:
        if any(ch in text for ch in ".eE"):
            value = float(text)
        else:
            value = int(text, 10)
    except (ValueError, OverflowError) as exc:
        raise BudgetError(f"{name} must be a finite number within supported bounds") from exc
    if type(value) is float and not math.isfinite(value):
        raise BudgetError(f"{name} must be finite")
    return value


def _error_document(code: str, message: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "tool_versions": _tool_versions(),
        "ok": False,
        "error": {"code": code, "message": message},
    }


def _emit(document: dict[str, Any]) -> None:
    print(json.dumps(document, ensure_ascii=False, allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        if args.estimate:
            if args.width is None or args.height is None or args.fps is None or args.frames is None:
                raise BudgetError(
                    "--estimate requires --width, --height, --fps and --frames"
                )
            width = _parse_cli_int(args.width, "width")
            height = _parse_cli_int(args.height, "height")
            fps = _parse_cli_int(args.fps, "fps")
            frames = _parse_cli_int(args.frames, "frames")
            audio = _parse_cli_float(args.audio_seconds, "audio_seconds")
            jobs = _parse_cli_int(args.jobs, "jobs")
            margin = _parse_cli_float(args.margin, "margin_ratio")
            document = estimate_budget(
                width,
                height,
                fps,
                frames,
                audio_seconds=60 if audio is None else audio,
                jobs=1 if jobs is None else jobs,
                cache_enabled=not args.no_cache,
                margin_ratio=DEFAULT_MARGIN_RATIO if margin is None else margin,
            )
            _emit(document)
            return 0

        if args.check is not None:
            margin = _parse_cli_float(args.margin, "margin_ratio")
            available = _parse_cli_int(args.available_bytes, "available_bytes")
            if args.required is not None:
                composite_requested = (
                    any(
                        value is not None
                        for value in (
                            args.width,
                            args.height,
                            args.fps,
                            args.frames,
                            args.audio_seconds,
                            args.jobs,
                            args.memory_available_bytes,
                        )
                    )
                    or args.no_cache
                )
                if composite_requested:
                    raise BudgetError(
                        "--required cannot be combined with composite budget options"
                    )
                required = _parse_cli_int(args.required, "required_bytes")
                document = check_disk_budget(
                    args.check,
                    required,
                    margin_ratio=DEFAULT_MARGIN_RATIO if margin is None else margin,
                    available_bytes=available,
                )
                _emit(document)
                return 0 if document["ok"] else 2

            composite_requested = (
                any(
                    value is not None
                    for value in (
                        args.width,
                        args.height,
                        args.fps,
                        args.frames,
                        args.audio_seconds,
                        args.jobs,
                        args.available_bytes,
                        args.memory_available_bytes,
                    )
                )
                or args.no_cache
            )
            if not composite_requested:
                raise BudgetError(
                    "--check requires --required BYTES or composite budget options"
                )
            width = _parse_cli_int(args.width, "width")
            height = _parse_cli_int(args.height, "height")
            fps = _parse_cli_int(args.fps, "fps")
            frames = _parse_cli_int(args.frames, "frames")
            audio = _parse_cli_float(args.audio_seconds, "audio_seconds")
            jobs = _parse_cli_int(args.jobs, "jobs")
            memory = _parse_cli_int(
                args.memory_available_bytes, "memory_available_bytes"
            )
            document = check_start_budget(
                args.check,
                width=1920 if width is None else width,
                height=1080 if height is None else height,
                fps=24 if fps is None else fps,
                frames=1 if frames is None else frames,
                audio_seconds=60 if audio is None else audio,
                jobs=1 if jobs is None else jobs,
                cache_enabled=not args.no_cache,
                margin_ratio=DEFAULT_MARGIN_RATIO if margin is None else margin,
                available_bytes=available,
                memory_available_bytes=memory,
            )
            _emit(document)
            return 0 if document["ok"] else 2

        if args.prune is not None:
            if args.owner is None or args.keep_bytes is None:
                raise BudgetError("--prune requires --owner and --keep-bytes")
            keep = _parse_cli_int(args.keep_bytes, "keep_bytes")
            document = apply_prune(
                args.prune,
                args.owner,
                keep,
                confirm=bool(args.apply),
            )
            _emit(document)
            return 0

        raise BudgetError("choose one of --estimate, --check or --prune")
    except FileNotFoundError:
        _emit(_error_document("not_found", "requested path does not exist"))
        return 1
    except OwnershipManifestError as exc:
        _emit(_error_document("manifest_error", str(exc)))
        return 1
    except (BudgetError, ValueError, OverflowError) as exc:
        message = str(exc) if isinstance(exc, ValueError) and str(exc) else "invalid request"
        _emit(_error_document("invalid_budget_request", message))
        return 1
    except OSError as exc:
        _emit(_error_document("io_error", f"operation failed: {type(exc).__name__}"))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
