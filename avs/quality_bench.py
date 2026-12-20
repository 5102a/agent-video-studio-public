"""Deterministic synthetic quality benchmarks for AVS (OKR01-S8).

The benchmark is intentionally separate from creative review and formal MV
production.  It measures only reproducible technical checks on synthetic
projects: media integrity (AVS build + inspect_take), technical thresholds,
and repeated cold-run determinism.

Manifest (`avs.quality_bench_manifest.v1`) is strict JSON, at most 1 MiB:

    {
      "schema_version": "avs.quality_bench_manifest.v1",
      "tasks": [{
        "id": "smoke-mv",
        "genre": "music-video",
        "style_id": "synthwave-neon",
        "width": 160, "height": 90, "fps": 24,
        "frames": 12,                 // or "duration_s": 0.5
        "seed": 1101,
        "synthetic_materials": [{"description": "...", "sha256": "..."}],
        "license": "synthetic",       // or "authorized"
        "provenance": "synthetic",    // or "authorized"
        "checks": {
          "technical": {
            "minimum_frames": 12, "maximum_frames": 12,
            "require_video_stream": true, "require_audio": true,
            "require_captions": true, "maximum_review_findings": 0
          },
          "eval": ["aesthetic", "av_sync"]
        }
      }]
    }

Supported technical thresholds live in `TECHNICAL_CHECKS`; unknown fields,
duplicate keys, non-finite numbers, absolute/home-relative/private paths and invalid
licensing are rejected.  `checks.eval` declares five-dimension evaluation
dimensions for later human/blind review; they are reported as unchecked and
never inferred from this deterministic run.

Each repeat uses its own fresh project, output and cache directories beneath
the requested fresh `--out` root.  No existing directory is overwritten.
Reports and receipts use portable relative paths only.

CLI:
    python -B -m avs.quality_bench --smoke --out FRESH_DIR
        [--repeats 3] [--jobs 1]
    python -B -m avs.quality_bench --manifest FILE --out FRESH_DIR
        [--repeats 3] [--jobs 1]

Exit codes:
    0  every task passed all technical checks and repeated verdicts/hashes match
    1  input, environment or runtime error
    2  a technical threshold failed or repeated verdicts/hashes differed
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import platform
import re
import shutil
import statistics
import struct
import subprocess
import sys
import time
import wave
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import inspect_take, jobs
from .cache import file_hash
from .eval_schema import DIMENSIONS as EVAL_DIMENSIONS
from .receipt import is_safe_relative_path, loads_strict_json

MANIFEST_SCHEMA_VERSION = "avs.quality_bench_manifest.v1"
REPORT_SCHEMA_VERSION = "avs.quality_bench_report.v1"
ROUND_RECEIPT_SCHEMA_VERSION = "avs.quality_bench_round.v1"
IMPLEMENTATION_VERSION = "1.0.0"
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_TASKS = 16
MAX_FRAMES = 12000
MAX_DURATION_S = 120.0
MIN_DIMENSION = 16
MAX_DIMENSION = 4096
MIN_FPS = 1
MAX_FPS = 120
MAX_SEED = 2**32 - 1
MAX_SYNTHETIC_MATERIALS = 8
MIN_REPEATS = 3
MAX_REPEATS = 20
MAX_JOBS = 4
MAX_OUTPUT_BYTES = 1024 * 1024 * 1024
MAX_ELAPSED_THRESHOLD_S = 3600.0

GENRES = frozenset(
    {"music-video", "explainer", "presentation", "product", "short-drama"}
)
AUTH_TYPES = frozenset({"synthetic", "authorized"})
SYNTHETIC_STYLE_IDS = frozenset({"synthetic-placeholder"})
MODEL_RECEIPT = {
    "harness": "codex",
    "model": "deepseek-v4.1-flash",
    "effort": "high",
    "role": "task implementation and baseline execution receipt",
    "benchmark_invokes_model": False,
}

UNCHECKED_GLOBAL = (
    "creative review: pending (no human or blind creative evaluation)",
    "style fidelity: synthetic color-block projects do not realize catalog art styles",
    "aesthetic, narrative and subjective av_sync quality are not scored",
    "formal MV visual/render with private footage",
    "long-horizon 30m/1h benchmark",
    "real-time playback and listening",
    "cross-machine determinism (hashes verified on this host/toolchain only)",
)

TECHNICAL_CHECKS: dict[str, tuple[str, int | float | None, int | float | None]] = {
    "minimum_frames": ("int", 1, MAX_FRAMES),
    "maximum_frames": ("int", 1, MAX_FRAMES),
    "minimum_bytes": ("int", 1, MAX_OUTPUT_BYTES),
    "maximum_bytes": ("int", 1, MAX_OUTPUT_BYTES),
    "require_video_stream": ("bool", None, None),
    "require_audio": ("bool", None, None),
    "require_captions": ("bool", None, None),
    "maximum_black_findings": ("int", 0, 128),
    "maximum_freeze_findings": ("int", 0, 128),
    "maximum_silence_findings": ("int", 0, 128),
    "maximum_review_findings": ("int", 0, 128),
    "maximum_elapsed_s": ("number", 0.001, MAX_ELAPSED_THRESHOLD_S),
}

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_ABS_RE = re.compile(r"(?i)(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
_UNC_RE = re.compile(r"\\\\[^\\\s]+\\")
_URI_RE = re.compile(r"(?i)\b(?:file|https?|ftp)://")
_TRAVERSAL_RE = re.compile(r"(?:^|[\\/])\.\.(?:[\\/]|$)")
_PRIVATE_RE = re.compile(
    r"(?i)\b(?:private|confidential|secret|proprietary|acp)\b|outputs[\\/]music-videos"
)
_POSIX_ABS_RE = re.compile(
    r"(?<![A-Za-z0-9._-])/(?:[A-Za-z0-9._~-]+/)+[A-Za-z0-9._~-]+"
)
_WIN_PATH_TEXT_RE = re.compile(r"(?i)(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|]*")
_UNC_PATH_TEXT_RE = re.compile(r"\\\\[^\\\s]+\\[^\s\"'<>|]*")
_URI_TEXT_RE = re.compile(r"(?i)\b(?:file|https?|ftp)://[^\s\"'<>|]+")
_POSIX_PATH_TEXT_RE = re.compile(
    r"(?<![\w:])/(?:Users|home|tmp|mnt|var|private|Volumes|root)/[^\s\"'<>|]*"
)

PALETTES: tuple[tuple[str, ...], ...] = (
    ("#1e6fd9", "#f2b134", "#22a06b", "#d94f70", "#7d5fff", "#f7f3e8"),
    ("#0f766e", "#f97316", "#2563eb", "#e11d48", "#65a30d", "#fef3c7"),
    ("#5b21b6", "#0891b2", "#ea580c", "#16a34a", "#db2777", "#f8fafc"),
)
TONES: tuple[tuple[int, int], ...] = ((200, 300), (300, 400), (400, 600), (200, 600))
_TONE_BLOCK_SAMPLES = 480

_CATALOG_STYLES: frozenset[str] | None = None


class ManifestError(ValueError):
    """Raised when a quality-bench manifest violates the strict contract."""


def _fields(
    obj: Any, required: set[str], optional: set[str], where: str
) -> None:
    if type(obj) is not dict:
        raise ManifestError(f"{where}: expected an object")
    keys = set(obj)
    missing = sorted(required - keys)
    unknown = sorted(keys - (required | optional))
    if missing:
        raise ManifestError(f"{where}: missing required fields {missing}")
    if unknown:
        raise ManifestError(f"{where}: unknown fields {unknown}")


def _catalog_styles() -> frozenset[str]:
    global _CATALOG_STYLES
    if _CATALOG_STYLES is None:
        path = Path(__file__).with_name("art") / "catalog.json"
        try:
            raw = path.read_text(encoding="utf-8")
            items = json.loads(raw)
        except (OSError, ValueError) as exc:
            raise ManifestError("style catalog is unavailable") from exc
        if type(items) is not list:
            raise ManifestError("style catalog is invalid")
        styles = set()
        for item in items:
            if type(item) is dict and type(item.get("id")) is str:
                styles.add(item["id"])
        if not styles:
            raise ManifestError("style catalog is empty")
        _CATALOG_STYLES = frozenset(styles)
    return _CATALOG_STYLES


def _safe_description(text: Any, where: str) -> str:
    if (
        type(text) is not str
        or not 1 <= len(text) <= 256
        or not text.isprintable()
        or text != text.strip()
    ):
        raise ManifestError(f"{where}: expected printable text of 1..256 characters")
    if "\\" in text:
        raise ManifestError(f"{where}: backslashes and private paths are not allowed")
    if (
        text.startswith(("/", "~"))
        or "~/" in text
        or _DRIVE_ABS_RE.search(text)
        or _UNC_RE.search(text)
        or _URI_RE.search(text)
        or _POSIX_ABS_RE.search(text)
        or _TRAVERSAL_RE.search(text)
        or _PRIVATE_RE.search(text)
    ):
        raise ManifestError(
            f"{where}: absolute, home-relative, URI, traversal or private-material text is not allowed"
        )
    return text


def _strict_int(value: Any, minimum: int, maximum: int, where: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ManifestError(f"{where}: expected integer in {minimum}..{maximum}")
    return value


def _strict_number(value: Any, minimum: float, maximum: float, where: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(float(value)):
        raise ManifestError(f"{where}: expected finite number in {minimum}..{maximum}")
    number = float(value)
    if not minimum <= number <= maximum:
        raise ManifestError(f"{where}: expected number in {minimum}..{maximum}")
    return number


def _validate_technical(technical: Any, where: str) -> dict[str, Any]:
    if type(technical) is not dict or not 1 <= len(technical) <= len(TECHNICAL_CHECKS):
        raise ManifestError(f"{where}: expected 1..{len(TECHNICAL_CHECKS)} technical checks")
    unknown = sorted(set(technical) - set(TECHNICAL_CHECKS))
    if unknown:
        raise ManifestError(f"{where}: unknown checks {unknown}")
    out: dict[str, Any] = {}
    for key, value in technical.items():
        kind, minimum, maximum = TECHNICAL_CHECKS[key]
        if kind == "bool":
            if type(value) is not bool:
                raise ManifestError(f"{where}.{key}: expected boolean")
            out[key] = value
        elif kind == "int":
            out[key] = _strict_int(value, int(minimum), int(maximum), f"{where}.{key}")
        else:
            out[key] = _strict_number(
                value, float(minimum), float(maximum), f"{where}.{key}"
            )
    for low, high in (("minimum_frames", "maximum_frames"), ("minimum_bytes", "maximum_bytes")):
        if low in out and high in out and out[low] > out[high]:
            raise ManifestError(f"{where}: {low} must not exceed {high}")
    return out


def _validate_task(task: Any, index: int, known_styles: frozenset[str]) -> None:
    where = f"tasks[{index}]"
    required = {
        "id",
        "genre",
        "style_id",
        "width",
        "height",
        "fps",
        "seed",
        "synthetic_materials",
        "license",
        "provenance",
        "checks",
    }
    _fields(task, required, {"frames", "duration_s"}, where)
    task_id = task["id"]
    if type(task_id) is not str or not _ID_RE.fullmatch(task_id):
        raise ManifestError(f"{where}.id: expected 1..64 safe identifier characters")
    if type(task["genre"]) is not str or task["genre"] not in GENRES:
        raise ManifestError(f"{where}.genre: expected one of {sorted(GENRES)}")
    style_id = task["style_id"]
    if type(style_id) is not str or style_id not in known_styles | SYNTHETIC_STYLE_IDS:
        raise ManifestError(f"{where}.style_id: unknown catalog or synthetic style ID")
    for dim in ("width", "height"):
        value = _strict_int(task[dim], MIN_DIMENSION, MAX_DIMENSION, f"{where}.{dim}")
        if value % 2:
            raise ManifestError(f"{where}.{dim}: must be even for yuv420p")
    fps = _strict_int(task["fps"], MIN_FPS, MAX_FPS, f"{where}.fps")
    _strict_int(task["seed"], 0, MAX_SEED, f"{where}.seed")
    has_frames = "frames" in task
    has_duration = "duration_s" in task
    if has_frames == has_duration:
        raise ManifestError(f"{where}: specify exactly one of frames or duration_s")
    if has_frames:
        frames = _strict_int(task["frames"], 1, MAX_FRAMES, f"{where}.frames")
    else:
        duration = _strict_number(
            task["duration_s"], 0.01, MAX_DURATION_S, f"{where}.duration_s"
        )
        frames = round(duration * fps)
        if not 1 <= frames <= MAX_FRAMES:
            raise ManifestError(f"{where}.duration_s: resolves outside 1..{MAX_FRAMES} frames")
    if Fraction(frames, fps) > Fraction(int(MAX_DURATION_S), 1):
        raise ManifestError(f"{where}: resolved duration exceeds {MAX_DURATION_S:g} seconds")

    materials = task["synthetic_materials"]
    if type(materials) is not list or not 1 <= len(materials) <= MAX_SYNTHETIC_MATERIALS:
        raise ManifestError(
            f"{where}.synthetic_materials: expected list of 1..{MAX_SYNTHETIC_MATERIALS}"
        )
    for item_index, item in enumerate(materials):
        item_where = f"{where}.synthetic_materials[{item_index}]"
        _fields(item, {"description"}, {"sha256"}, item_where)
        _safe_description(item["description"], f"{item_where}.description")
        if "sha256" in item:
            sha = item["sha256"]
            if type(sha) is not str or not _SHA256_RE.fullmatch(sha):
                raise ManifestError(f"{item_where}.sha256: expected 64 lowercase hex digits")
    for field in ("license", "provenance"):
        value = task[field]
        if type(value) is not str or value not in AUTH_TYPES:
            raise ManifestError(
                f"{where}.{field}: expected explicit synthetic or authorized"
            )

    checks = task["checks"]
    _fields(checks, {"technical"}, {"eval"}, f"{where}.checks")
    _validate_technical(checks["technical"], f"{where}.checks.technical")
    if "eval" in checks:
        dims = checks["eval"]
        if type(dims) is not list or len(dims) > len(EVAL_DIMENSIONS):
            raise ManifestError(f"{where}.checks.eval: expected a dimension list")
        if any(type(dim) is not str or dim not in EVAL_DIMENSIONS for dim in dims):
            raise ManifestError(
                f"{where}.checks.eval: unknown dimension (allowed {list(EVAL_DIMENSIONS)})"
            )
        if len(set(dims)) != len(dims):
            raise ManifestError(f"{where}.checks.eval: duplicate dimension")


def validate_manifest(doc: Any) -> dict[str, Any]:
    """Strictly validate a benchmark manifest and return an independent copy."""
    _fields(doc, {"schema_version", "tasks"}, set(), "manifest")
    if doc["schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise ManifestError(f"schema_version: expected {MANIFEST_SCHEMA_VERSION!r}")
    tasks = doc["tasks"]
    if type(tasks) is not list or not 1 <= len(tasks) <= MAX_TASKS:
        raise ManifestError(f"tasks: expected list of 1..{MAX_TASKS}")
    known_styles = _catalog_styles()
    seen: set[str] = set()
    for index, task in enumerate(tasks):
        _validate_task(task, index, known_styles)
        if task["id"] in seen:
            raise ManifestError(f"tasks[{index}].id: duplicate task id {task['id']!r}")
        seen.add(task["id"])
    return copy.deepcopy(doc)


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Read and strictly validate a manifest without echoing local paths."""
    file_path = Path(path)
    try:
        with file_path.open("rb") as stream:
            data = stream.read(MAX_MANIFEST_BYTES + 1)
    except OSError as exc:
        raise ManifestError("manifest file cannot be read") from exc
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestError(f"manifest exceeds {MAX_MANIFEST_BYTES} bytes")
    try:
        doc = loads_strict_json(data, max_bytes=MAX_MANIFEST_BYTES)
    except (ValueError, TypeError) as exc:
        raise ManifestError(f"manifest JSON is invalid: {exc}") from exc
    return validate_manifest(doc)


def smoke_manifest() -> dict[str, Any]:
    """Return the built-in deterministic smoke manifest (3 genres, 2 formats)."""
    common = {
        "require_video_stream": True,
        "require_audio": True,
        "require_captions": True,
        "minimum_bytes": 1,
        "maximum_bytes": 4 * 1024 * 1024,
        "maximum_black_findings": 0,
        "maximum_freeze_findings": 0,
        "maximum_silence_findings": 0,
        "maximum_review_findings": 0,
    }
    tasks = [
        {
            "id": "smoke-mv-synthwave",
            "genre": "music-video",
            "style_id": "synthwave-neon",
            "width": 160,
            "height": 96,
            "fps": 24,
            "frames": 12,
            "seed": 1101,
            "synthetic_materials": [
                {"description": "synthetic solid-color shots"},
                {"description": "synthetic sine-tone stereo PCM WAV"},
            ],
            "license": "synthetic",
            "provenance": "synthetic",
            "checks": {
                "technical": {
                    **common,
                    "minimum_frames": 12,
                    "maximum_frames": 12,
                },
                "eval": ["aesthetic", "av_sync"],
            },
        },
        {
            "id": "smoke-explainer-blueprint",
            "genre": "explainer",
            "style_id": "blueprint",
            "width": 192,
            "height": 108,
            "fps": 30,
            "duration_s": 0.5,
            "seed": 2202,
            "synthetic_materials": [
                {"description": "synthetic solid-color shots"},
                {"description": "synthetic sine-tone stereo PCM WAV"},
            ],
            "license": "synthetic",
            "provenance": "synthetic",
            "checks": {
                "technical": {
                    **common,
                    "minimum_frames": 15,
                    "maximum_frames": 15,
                },
                "eval": ["aesthetic", "narrative", "technical_hard"],
            },
        },
        {
            "id": "smoke-presentation-keynote",
            "genre": "presentation",
            "style_id": "dark-keynote",
            "width": 160,
            "height": 96,
            "fps": 24,
            "frames": 12,
            "seed": 3303,
            "synthetic_materials": [
                {"description": "synthetic solid-color shots"},
                {"description": "synthetic sine-tone stereo PCM WAV"},
            ],
            "license": "synthetic",
            "provenance": "synthetic",
            "checks": {
                "technical": {
                    **common,
                    "minimum_frames": 12,
                    "maximum_frames": 12,
                },
                "eval": ["aesthetic", "spatiotemporal_consistency"],
            },
        },
    ]
    return validate_manifest(
        {"schema_version": MANIFEST_SCHEMA_VERSION, "tasks": tasks}
    )


def _resolved_task_geometry(task: dict[str, Any]) -> tuple[int, int, float]:
    fps = task["fps"]
    if "frames" in task:
        frames = task["frames"]
    else:
        frames = round(task["duration_s"] * fps)
    return frames, fps, round(frames / fps, 6)


def _shot_lengths(frames: int, fps: int, genre: str) -> list[int]:
    """Keep each static-hold segment below the 2 s freeze detector threshold."""
    max_frames_per_shot = max(1, int(fps * 0.75))
    count = max(1, math.ceil(frames / max_frames_per_shot))
    if genre in ("music-video", "short-drama") and frames >= 4:
        count = max(count, 2)
    count = min(128, count, frames)
    base, remainder = divmod(frames, count)
    return [base + (1 if i < remainder else 0) for i in range(count)]


def _tone_block(frequency_left: int, frequency_right: int) -> bytes:
    values: list[int] = []
    for i in range(_TONE_BLOCK_SAMPLES):
        phase = math.tau * i / 48000
        values.append(round(8000 * math.sin(phase * frequency_left)))
        values.append(round(8000 * math.sin(phase * frequency_right)))
    return struct.pack(f"<{len(values)}h", *values)


def _write_synthetic_tone(path: Path, frames: int, fps: int, seed: int) -> None:
    samples = math.ceil(Fraction(frames * 48000, fps))
    left, right = TONES[seed % len(TONES)]
    block = _tone_block(left, right)
    whole, leftover = divmod(samples, _TONE_BLOCK_SAMPLES)
    frames_bytes = block * whole + block[: leftover * 4]
    with path.open("xb") as raw, wave.open(raw, "wb") as sound:
        sound.setnchannels(2)
        sound.setsampwidth(2)
        sound.setframerate(48000)
        sound.writeframes(frames_bytes)


def _make_synthetic_project(
    task: dict[str, Any], project_dir: Path
) -> dict[str, Any]:
    frames, fps, duration_s = _resolved_task_geometry(task)
    media_dir = project_dir / "media"
    project_dir.mkdir(parents=True, exist_ok=False)
    media_dir.mkdir(exist_ok=False)
    wav = media_dir / "synthetic_tone.wav"
    _write_synthetic_tone(wav, frames, fps, task["seed"])

    key = hashlib.sha256(
        f"{task['seed']}:{task['genre']}:{task['style_id']}".encode("ascii")
    ).digest()
    palette = PALETTES[key[0] % len(PALETTES)]
    offset = key[1] % len(palette)
    lengths = _shot_lengths(frames, fps, task["genre"])
    shots = []
    for index, count in enumerate(lengths):
        shots.append(
            {
                "id": f"shot{index + 1:02d}",
                "frames": count,
                "color": palette[(offset + index) % len(palette)],
                "caption": f"Synthetic quality benchmark {task['id']} shot {index + 1}",
            }
        )
    doc = {
        "version": 1,
        "width": task["width"],
        "height": task["height"],
        "fps": fps,
        "assets": {"tone": {"kind": "audio", "path": "media/synthetic_tone.wav"}},
        "audio": "tone",
        "shots": shots,
    }
    project = project_dir / "project.json"
    with project.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False))
        stream.write("\n")
    return {
        "project": project,
        "wav": wav,
        "frames": frames,
        "duration_s": duration_s,
        "shots": len(shots),
        "project_sha256": file_hash(project),
        "wav_sha256": file_hash(wav),
    }


def _safe_relative(path: Path, root: Path) -> str:
    relative = path.relative_to(root).as_posix()
    if not is_safe_relative_path(relative):
        raise ValueError("generated evidence path is not portably relative")
    return relative


def _redact_text(value: Any, *roots: Path) -> str:
    text = str(value)
    for root in roots:
        raw = str(root)
        for variant in (raw, raw.replace("\\", "/"), raw.replace("/", "\\")):
            if variant:
                text = text.replace(variant, "<out>")
    text = _WIN_PATH_TEXT_RE.sub("<path>", text)
    text = _UNC_PATH_TEXT_RE.sub("<path>", text)
    text = _URI_TEXT_RE.sub("<path>", text)
    text = _POSIX_PATH_TEXT_RE.sub("<path>", text)
    return text[:1000]


def _scrub_value(value: Any, root: Path) -> Any:
    if type(value) is str:
        return _redact_text(value, root)
    if type(value) is list:
        return [_scrub_value(item, root) for item in value]
    if type(value) is dict:
        return {key: _scrub_value(item, root) for key, item in value.items()}
    return value


def _sanitize_inspect_report(
    report_path: Path, root: Path, movie_relative: str
) -> None:
    data = loads_strict_json(report_path.read_bytes(), max_bytes=4 * 1024 * 1024)
    if type(data) is not dict or type(data.get("review")) is not dict:
        raise ValueError("inspect report shape is invalid")
    data["review"]["output"] = movie_relative
    clean = _scrub_value(data, root)
    with report_path.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(clean, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def _sanitize_journal(path: Path, root: Path, movie_relative: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError("build journal is missing or redirected")
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        item = json.loads(raw)
        if type(item) is dict and "output" in item:
            item["output"] = movie_relative
        item = _scrub_value(item, root)
        lines.append(json.dumps(item, ensure_ascii=False, allow_nan=False))
    path.write_text(
        ("\n".join(lines) + "\n") if lines else "", encoding="utf-8", newline="\n"
    )


def _evaluate_technical(
    technical: dict[str, Any], measured: dict[str, Any]
) -> list[str]:
    failures: list[str] = []
    if "minimum_frames" in technical and measured["frames"] < technical["minimum_frames"]:
        failures.append(f"frames {measured['frames']} < minimum {technical['minimum_frames']}")
    if "maximum_frames" in technical and measured["frames"] > technical["maximum_frames"]:
        failures.append(f"frames {measured['frames']} > maximum {technical['maximum_frames']}")
    if "minimum_bytes" in technical and measured["bytes"] < technical["minimum_bytes"]:
        failures.append(f"bytes {measured['bytes']} < minimum {technical['minimum_bytes']}")
    if "maximum_bytes" in technical and measured["bytes"] > technical["maximum_bytes"]:
        failures.append(f"bytes {measured['bytes']} > maximum {technical['maximum_bytes']}")
    if technical.get("require_video_stream") and not measured["has_video"]:
        failures.append("required video stream missing")
    if technical.get("require_audio") and not measured["has_audio"]:
        failures.append("required audio stream missing")
    if technical.get("require_captions") and not measured["has_captions"]:
        failures.append("required caption stream missing")
    for kind in ("black", "freeze", "silence"):
        key = f"maximum_{kind}_findings"
        if key in technical and measured[f"{kind}_findings"] > technical[key]:
            failures.append(
                f"{kind} findings {measured[f'{kind}_findings']} > maximum {technical[key]}"
            )
    if (
        "maximum_review_findings" in technical
        and measured["review_findings"] > technical["maximum_review_findings"]
    ):
        failures.append(
            f"review findings {measured['review_findings']} > maximum "
            f"{technical['maximum_review_findings']}"
        )
    if (
        "maximum_elapsed_s" in technical
        and measured["elapsed_s"] > technical["maximum_elapsed_s"]
    ):
        failures.append(
            f"elapsed {measured['elapsed_s']:.3f}s > maximum "
            f"{technical['maximum_elapsed_s']}"
        )
    return failures


def _round_row(
    *, repeat: int, technical_pass: bool, failures: list[str],
    measured: dict[str, Any] | None, error: str | None = None,
) -> dict[str, Any]:
    return {
        "repeat": repeat,
        "technical_pass": technical_pass,
        "publishable_auto": technical_pass,
        "failures": failures,
        "measured": measured,
        "error": error,
    }


def _run_repeat(
    *, task: dict[str, Any], repeat: int, jobs_count: int, root: Path
) -> dict[str, Any]:
    frames, fps, duration_s = _resolved_task_geometry(task)
    task_dir_name = task["id"]
    repeat_dir = root / "work" / task_dir_name / f"repeat-{repeat}"
    cache_dir = root / "cache" / task_dir_name / f"repeat-{repeat}"
    repeat_dir.mkdir(parents=True, exist_ok=False)
    cache_dir.mkdir(parents=True, exist_ok=False)

    generated = _make_synthetic_project(task, repeat_dir / "project")
    project = generated["project"]
    project_relative = _safe_relative(project, root)
    wav_relative = _safe_relative(generated["wav"], root)
    movie = repeat_dir / "take.mp4"
    movie_relative = _safe_relative(movie, root)
    inspect_dir = repeat_dir / "inspect"
    inspect_relative = _safe_relative(inspect_dir, root)
    receipt_path = repeat_dir / "receipt.json"
    receipt_relative = _safe_relative(receipt_path, root)
    cache_relative = _safe_relative(cache_dir, root)

    started = time.perf_counter()
    build_started = time.perf_counter()
    build_receipt = jobs.build(project, movie, cache=cache_dir, jobs=jobs_count)
    build_s = round(time.perf_counter() - build_started, 6)
    _sanitize_journal(Path(build_receipt["journal"]), root, movie_relative)

    inspect_started = time.perf_counter()
    inspect_report = inspect_take.inspect_take(project, movie, inspect_dir)
    inspect_s = round(time.perf_counter() - inspect_started, 6)
    elapsed_s = round(time.perf_counter() - started, 6)

    digest = file_hash(movie)
    if inspect_report.get("sha256") != digest or build_receipt.get("final", {}).get(
        "sha256"
    ) != digest:
        raise ValueError("output digest differs between build and inspection")
    _sanitize_inspect_report(inspect_dir / "report.json", root, movie_relative)

    review = inspect_report["review"]
    findings = list(review.get("findings", []))
    counts = Counter(item.get("kind") for item in findings)
    codecs = list(build_receipt.get("codecs", []))
    motion = list(inspect_report.get("motion", []))
    audio = inspect_report.get("audio")
    measured: dict[str, Any] = {
        "frames": build_receipt["frames"],
        "fps": build_receipt["fps"],
        "width": build_receipt["width"],
        "height": build_receipt["height"],
        "bytes": movie.stat().st_size,
        "elapsed_s": elapsed_s,
        "build_s": build_s,
        "inspect_s": inspect_s,
        "review_findings": len(findings),
        "black_findings": counts.get("black", 0),
        "freeze_findings": counts.get("freeze", 0),
        "silence_findings": counts.get("silence", 0),
        "has_video": "h264" in codecs,
        "has_audio": "aac" in codecs,
        "has_captions": "mov_text" in codecs,
        "low_motion_shots": sum(1 for row in motion if row.get("low_motion") is True),
        "audio_integrated_lufs": None if not audio else audio.get("integrated_lufs"),
        "audio_true_peak_dbtp": None if not audio else audio.get("true_peak_dbtp"),
    }
    failures = _evaluate_technical(task["checks"]["technical"], measured)
    technical_pass = not failures

    receipt = {
        "schema_version": ROUND_RECEIPT_SCHEMA_VERSION,
        "task": {
            "id": task["id"],
            "genre": task["genre"],
            "style_id": task["style_id"],
            "width": task["width"],
            "height": task["height"],
            "fps": fps,
            "frames": frames,
            "duration_s": duration_s,
            "seed": task["seed"],
        },
        "repeat": repeat,
        "technical_pass": technical_pass,
        "publishable_auto": technical_pass,
        "creative_review": "pending",
        "failures": failures,
        "checks": task["checks"],
        "measured": measured,
        "build": {
            "frames": build_receipt["frames"],
            "fps": build_receipt["fps"],
            "width": build_receipt["width"],
            "height": build_receipt["height"],
            "codecs": codecs,
            "plan": build_receipt["plan"],
            "assets": build_receipt["assets"],
            "seconds": build_receipt["seconds"],
            "warnings": [_redact_text(item, root) for item in build_receipt.get("warnings", [])],
            "shots": build_receipt.get("shots", []),
        },
        "inspect": {
            "report": f"{inspect_relative}/report.json",
            "feed": f"{inspect_relative}/feed.jpg",
            "critique_template": f"{inspect_relative}/critique.template.json",
            "sha256": digest,
            "creative_review": inspect_report.get("creative_review", "pending"),
            "unchecked": inspect_report.get("unchecked", []),
            "loop": inspect_report.get("loop"),
            "text_count": len(inspect_report.get("text", [])),
            "audio": audio,
        },
        "generated_materials": [
            {
                "kind": "synthetic-tone-wav",
                "description": "synthetic sine-tone stereo PCM WAV",
                "path": wav_relative,
                "sha256": generated["wav_sha256"],
            }
        ],
        "project": {
            "path": project_relative,
            "sha256": generated["project_sha256"],
            "shots": generated["shots"],
        },
        "output": {
            "path": movie_relative,
            "sha256": digest,
            "bytes": measured["bytes"],
        },
        "paths": {
            "cache": cache_relative,
            "project": project_relative,
            "output": movie_relative,
            "inspect_report": f"{inspect_relative}/report.json",
            "feed": f"{inspect_relative}/feed.jpg",
            "critique_template": f"{inspect_relative}/critique.template.json",
        },
        "elapsed_s": elapsed_s,
        "error": None,
    }
    with receipt_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")

    return {
        **_round_row(
            repeat=repeat,
            technical_pass=technical_pass,
            failures=failures,
            measured=measured,
        ),
        "output_sha256": digest,
        "output_path": movie_relative,
        "output_bytes": measured["bytes"],
        "project_path": project_relative,
        "project_sha256": generated["project_sha256"],
        "source_audio_path": wav_relative,
        "source_audio_sha256": generated["wav_sha256"],
        "cache_path": cache_relative,
        "receipt_path": receipt_relative,
        "inspect_report_path": f"{inspect_relative}/report.json",
        "feed_path": f"{inspect_relative}/feed.jpg",
        "critique_template_path": f"{inspect_relative}/critique.template.json",
    }


def _run_repeat_safe(
    *, task: dict[str, Any], repeat: int, jobs_count: int, root: Path
) -> tuple[dict[str, Any], str | None]:
    try:
        row = _run_repeat(
            task=task, repeat=repeat, jobs_count=jobs_count, root=root
        )
        return row, None
    except Exception as exc:  # noqa: BLE001 - report runtime failures as exit 1
        message = _redact_text(exc, root)
        row = {
            **_round_row(
                repeat=repeat,
                technical_pass=False,
                failures=["runtime error"],
                measured=None,
                error=message,
            ),
            "output_sha256": None,
            "output_path": None,
            "receipt_path": None,
            "inspect_report_path": None,
            "feed_path": None,
            "critique_template_path": None,
            "project_path": None,
            "cache_path": None,
        }
        return row, f"{task['id']} repeat-{repeat}: {message}"


def _agreement_rate(values: list[Any]) -> float:
    if not values:
        return 0.0
    return max(Counter(values).values()) / len(values)


def _metric_variance(rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    keys = (
        "frames",
        "fps",
        "width",
        "height",
        "bytes",
        "elapsed_s",
        "build_s",
        "inspect_s",
        "review_findings",
        "black_findings",
        "freeze_findings",
        "silence_findings",
        "low_motion_shots",
        "audio_integrated_lufs",
        "audio_true_peak_dbtp",
    )
    out: dict[str, dict[str, float]] = {}
    for key in keys:
        values: list[float] = []
        for row in rows:
            measured = row.get("measured")
            if not isinstance(measured, dict):
                continue
            value = measured.get(key)
            if type(value) in (int, float) and math.isfinite(float(value)):
                values.append(float(value))
        if not values:
            continue
        out[key] = {
            "min": round(min(values), 6),
            "max": round(max(values), 6),
            "mean": round(statistics.fmean(values), 6),
            "variance": round(statistics.pvariance(values), 6),
        }
    return out


def _summarize_task(
    task: dict[str, Any], rows: list[dict[str, Any]]
) -> dict[str, Any]:
    frames, fps, duration_s = _resolved_task_geometry(task)
    verdicts = [bool(row["technical_pass"]) for row in rows]
    hash_tokens = [
        row.get("output_sha256")
        if isinstance(row.get("output_sha256"), str)
        else f"missing:{index}"
        for index, row in enumerate(rows)
    ]
    verdict_rate = round(_agreement_rate(verdicts), 6)
    hash_rate = round(_agreement_rate(hash_tokens), 6)
    first_pass = bool(verdicts and verdicts[0])
    passing_round = next((i + 1 for i, passed in enumerate(verdicts) if passed), "fail")
    actual_hashes = [
        row.get("output_sha256")
        for row in rows
        if isinstance(row.get("output_sha256"), str)
    ]
    if len(actual_hashes) == len(rows) and rows and len(set(actual_hashes)) == 1:
        determinism_match: bool | None = True
    elif len(set(actual_hashes)) > 1:
        determinism_match = False
    else:
        determinism_match = None
    repeat_consistent = bool(
        len(rows) >= MIN_REPEATS
        and verdict_rate == 1.0
        and hash_rate == 1.0
        and determinism_match is True
    )
    all_passed = bool(rows) and all(verdicts)
    final_publishable = bool(all_passed and repeat_consistent)
    common_hash = (
        actual_hashes[0]
        if len(actual_hashes) == len(rows) and rows and len(set(actual_hashes)) == 1
        else None
    )
    errors = [
        f"repeat-{row['repeat']}: {row['error']}" for row in rows if row.get("error")
    ]
    receipts = [
        {"repeat": row["repeat"], "path": row["receipt_path"]}
        for row in rows
        if row.get("receipt_path")
    ]
    evidence = [
        {
            "repeat": row["repeat"],
            "inspect_report": row.get("inspect_report_path"),
            "feed": row.get("feed_path"),
            "critique_template": row.get("critique_template_path"),
            "project": row.get("project_path"),
            "output": row.get("output_path"),
            "cache": row.get("cache_path"),
        }
        for row in rows
        if row.get("inspect_report_path")
    ]
    elapsed_values = [
        row["measured"]["elapsed_s"]
        for row in rows
        if isinstance(row.get("measured"), dict)
        and type(row["measured"].get("elapsed_s")) in (int, float)
    ]
    cleaned_rows = []
    for row in rows:
        cleaned_rows.append(
            {
                "repeat": row["repeat"],
                "technical_pass": row["technical_pass"],
                "publishable_auto": row["publishable_auto"],
                "failures": list(row["failures"]),
                "measured": row.get("measured"),
                "error": row.get("error"),
                "output_sha256": row.get("output_sha256"),
                "output_path": row.get("output_path"),
                "project_path": row.get("project_path"),
                "project_sha256": row.get("project_sha256"),
                "source_audio_path": row.get("source_audio_path"),
                "source_audio_sha256": row.get("source_audio_sha256"),
                "cache_path": row.get("cache_path"),
                "receipt_path": row.get("receipt_path"),
                "inspect_report_path": row.get("inspect_report_path"),
                "feed_path": row.get("feed_path"),
                "critique_template_path": row.get("critique_template_path"),
            }
        )
    return {
        "id": task["id"],
        "genre": task["genre"],
        "style_id": task["style_id"],
        "width": task["width"],
        "height": task["height"],
        "fps": fps,
        "frames": frames,
        "duration_s": duration_s,
        "seed": task["seed"],
        "license": task["license"],
        "provenance": task["provenance"],
        "synthetic_materials": copy.deepcopy(task["synthetic_materials"]),
        "checks": copy.deepcopy(task["checks"]),
        "first_pass": first_pass,
        "rounds_to_pass": passing_round,
        "final_publishable": final_publishable,
        "creative_review": "pending",
        "repeat_verdict_consistent": verdict_rate == 1.0,
        "verdict_consistency_rate": verdict_rate,
        "hash_consistency_rate": hash_rate,
        "repeat_consistent": repeat_consistent,
        "determinism_match": determinism_match,
        "output_sha256": common_hash,
        "output_sha256_per_round": [
            {
                "repeat": row["repeat"],
                "sha256": row.get("output_sha256"),
                "path": row.get("output_path"),
            }
            for row in rows
        ],
        "metric_variance": _metric_variance(rows),
        "receipts": receipts,
        "evidence": evidence,
        "repeats": cleaned_rows,
        "elapsed_s": round(sum(elapsed_values), 6),
        "errors": errors,
        "unchecked": [
            "creative_review: pending",
            *[f"eval:{dim}: unmeasured" for dim in task["checks"].get("eval", [])],
            "style fidelity: synthetic color blocks only",
        ],
    }


def _rate(values: list[bool]) -> float:
    return round(sum(1 for value in values if value) / len(values), 6) if values else 0.0


def _breakdown(
    tasks: list[dict[str, Any]], field: str
) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        grouped.setdefault(task[field], []).append(task)
    out: dict[str, dict[str, Any]] = {}
    for key in sorted(grouped):
        items = grouped[key]
        dm_values = [item["determinism_match"] for item in items]
        if any(value is False for value in dm_values):
            determinism: bool | None = False
        elif all(value is True for value in dm_values):
            determinism = True
        else:
            determinism = None
        out[key] = {
            "tasks": len(items),
            "first_pass_rate": _rate([item["first_pass"] for item in items]),
            "final_publishable_rate": _rate(
                [item["final_publishable"] for item in items]
            ),
            "repeat_consistency_rate": _rate(
                [item["repeat_consistent"] for item in items]
            ),
            "determinism_match": determinism,
        }
    return out


def _unchecked_for_report(tasks: list[dict[str, Any]]) -> list[str]:
    eval_items = sorted(
        {
            f"eval:{dim}: unmeasured"
            for task in tasks
            for dim in task["checks"].get("eval", [])
        }
    )
    return [*UNCHECKED_GLOBAL, *eval_items]


def _redline_flags(tasks: list[dict[str, Any]]) -> list[str]:
    flags: list[str] = []
    for task in tasks:
        task_id = task["id"]
        if len(task["repeats"]) < MIN_REPEATS:
            flags.append(f"insufficient_repeats:{task_id}")
        if task["errors"]:
            flags.append(f"runtime_error:{task_id}")
        if not all(row["technical_pass"] for row in task["repeats"]):
            flags.append(f"technical_benchmark_failed:{task_id}")
        if task["verdict_consistency_rate"] != 1.0:
            flags.append(f"repeat_verdict_mismatch:{task_id}")
        if not task["errors"] and (
            task["hash_consistency_rate"] != 1.0 or task["determinism_match"] is False
        ):
            flags.append(f"repeat_hash_mismatch:{task_id}")
    return flags


def _tool_versions() -> dict[str, str]:
    versions = {
        "avs_quality_bench": IMPLEMENTATION_VERSION,
        "manifest_schema": MANIFEST_SCHEMA_VERSION,
        "python": platform.python_version(),
    }
    for tool in ("ffmpeg", "ffprobe"):
        binary = shutil.which(tool)
        if not binary:
            raise ValueError(f"{tool} not found on PATH")
        proc = subprocess.run(
            [binary, "-version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not proc.stdout:
            raise ValueError(f"{tool} version probe failed")
        versions[tool] = proc.stdout.decode("utf-8", "replace").splitlines()[0].strip()[:240]
    return versions


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _manifest_digest(manifest: dict[str, Any]) -> str:
    data = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", "")
    ).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _write_report_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# AVS synthetic quality benchmark report",
        "",
        f"- Schema: `{report['schema_version']}`",
        f"- Generated: `{report['finished_at']}`",
        f"- Mode: `{report['mode']}` | repeats: `{report['repeats']}` | jobs: `{report['jobs']}`",
        f"- Status: `{report['status']}` | exit_code: `{report['exit_code']}`",
        f"- Tasks: `{report['tasks_total']}` | manifest SHA-256: `{report['manifest_sha256']}`",
        "",
        "## Aggregate metrics",
        "",
        f"- first_pass_rate: `{report['first_pass_rate']}`",
        f"- rounds_to_pass_distribution: `{json.dumps(report['rounds_to_pass_distribution'], sort_keys=True)}`",
        f"- final_publishable_rate: `{report['final_publishable_rate']}`",
        f"- repeat_consistency_rate: `{report['repeat_consistency_rate']}`",
        f"- determinism_match: `{report['determinism_match']}`",
        f"- creative_review: `{report['creative_review']}`",
        f"- elapsed_s: `{report['elapsed_s']}`",
        "",
        "## Tasks",
        "",
        "| task | genre | style | format | frames | first_pass | rounds_to_pass | final_publishable | repeat_consistent | determinism | elapsed_s | output_sha256 |",
        "| --- | --- | --- | --- | ---: | --- | --- | --- | --- | --- | ---: | --- |",
    ]
    for task in report["tasks"]:
        digest = f"`{task['output_sha256']}`" if task["output_sha256"] else "null"
        lines.append(
            "| "
            + " | ".join(
                [
                    task["id"],
                    task["genre"],
                    task["style_id"],
                    f"{task['width']}x{task['height']}@{task['fps']}",
                    str(task["frames"]),
                    str(task["first_pass"]),
                    str(task["rounds_to_pass"]),
                    str(task["final_publishable"]),
                    str(task["repeat_consistent"]),
                    str(task["determinism_match"]),
                    f"{task['elapsed_s']:.3f}",
                    digest,
                ]
            )
            + " |"
        )
    lines += [
        "",
        "## Per-genre breakdown",
        "",
        "| genre | tasks | first_pass_rate | final_publishable_rate | repeat_consistency_rate | determinism_match |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for genre, item in report["per_genre"].items():
        lines.append(
            "| "
            + " | ".join(
                [
                    genre,
                    str(item["tasks"]),
                    str(item["first_pass_rate"]),
                    str(item["final_publishable_rate"]),
                    str(item["repeat_consistency_rate"]),
                    str(item["determinism_match"]),
                ]
            )
            + " |"
        )
    lines += [
        "",
        "## Per-style breakdown",
        "",
        "| style | tasks | first_pass_rate | final_publishable_rate | repeat_consistency_rate | determinism_match |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for style, item in report["per_style"].items():
        lines.append(
            "| "
            + " | ".join(
                [
                    style,
                    str(item["tasks"]),
                    str(item["first_pass_rate"]),
                    str(item["final_publishable_rate"]),
                    str(item["repeat_consistency_rate"]),
                    str(item["determinism_match"]),
                ]
            )
            + " |"
        )
    lines += ["", "## Evidence (relative paths)", ""]
    for task in report["tasks"]:
        for row in task["repeats"]:
            digest = row["output_sha256"] or "null"
            lines.append(
                f"- `{task['id']}` repeat {row['repeat']}: pass=`{row['technical_pass']}`, "
                f"output=`{row['output_path']}`, sha256=`{digest}`, receipt=`{row['receipt_path']}`"
            )
    lines += ["", "## Redline flags", ""]
    if report["redline_flags"]:
        lines += [f"- `{flag}`" for flag in report["redline_flags"]]
    else:
        lines.append("- none")
    lines += ["", "## Unchecked and creative review", ""]
    lines += [f"- {item}" for item in report["unchecked"]]
    lines += ["", "## Tool, model and versions", ""]
    for key, value in report["tool_versions"].items():
        lines.append(f"- `{key}`: `{value}`")
    model = report["model_receipt"]
    lines.append(
        f"- model receipt: `{model['harness']}/{model['model']}/{model['effort']}` "
        f"(benchmark invokes model: `{model['benchmark_invokes_model']}`)"
    )
    if report["errors"]:
        lines += ["", "## Errors", ""] + [f"- {item}" for item in report["errors"]]
    return "\n".join(lines) + "\n"


def run_benchmark(
    *,
    manifest: dict[str, Any] | str | Path | None = None,
    smoke: bool = False,
    out: Path | str,
    repeats: int = 3,
    jobs: int = 1,
) -> dict[str, Any]:
    """Run a fresh quality benchmark and write `report.json` / `report.md`."""
    if manifest is not None and smoke:
        raise ValueError("use either --manifest or --smoke, not both")
    if type(repeats) is not int or not MIN_REPEATS <= repeats <= MAX_REPEATS:
        raise ValueError(f"repeats must be an integer in {MIN_REPEATS}..{MAX_REPEATS}")
    if type(jobs) is not int or not 1 <= jobs <= MAX_JOBS:
        raise ValueError(f"jobs must be an integer in 1..{MAX_JOBS}")

    builtin = manifest is None and smoke
    if manifest is None:
        if not smoke:
            raise ValueError("provide --manifest FILE or --smoke")
        selected = smoke_manifest()
    elif isinstance(manifest, dict):
        selected = validate_manifest(manifest)
    else:
        selected = load_manifest(manifest)

    out_root = Path(out)
    if os.path.lexists(out_root):
        raise FileExistsError("refusing to overwrite an existing output path")

    tools = _tool_versions()
    out_root.mkdir(parents=True, exist_ok=False)
    out_root = out_root.resolve()
    manifest_path = out_root / "manifest.json"
    with manifest_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(selected, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")

    started_at = _utc_now()
    overall_started = time.perf_counter()
    task_reports: list[dict[str, Any]] = []
    runtime_errors: list[str] = []
    work_items = [
        (task, repeat)
        for task in selected["tasks"]
        for repeat in range(1, repeats + 1)
    ]

    def _run_item(
        item: tuple[dict[str, Any], int],
    ) -> tuple[dict[str, Any], int, dict[str, Any], str | None]:
        task, repeat = item
        row, error = _run_repeat_safe(
            task=task, repeat=repeat, jobs_count=jobs, root=out_root
        )
        return task, repeat, row, error

    if jobs > 1 and len(work_items) > 1:
        with ThreadPoolExecutor(max_workers=min(jobs, len(work_items))) as pool:
            outcomes = list(pool.map(_run_item, work_items))
    else:
        outcomes = [_run_item(item) for item in work_items]

    grouped: dict[str, list[dict[str, Any]]] = {}
    for task, repeat, row, error in outcomes:
        grouped.setdefault(task["id"], []).append(row)
        if error:
            runtime_errors.append(error)
    for task in selected["tasks"]:
        rows = sorted(grouped.get(task["id"], []), key=lambda item: item["repeat"])
        task_reports.append(_summarize_task(task, rows))

    elapsed_s = round(time.perf_counter() - overall_started, 6)
    determinism_values = [item["determinism_match"] for item in task_reports]
    if any(value is False for value in determinism_values):
        determinism_match: bool | None = False
    elif determinism_values and all(value is True for value in determinism_values):
        determinism_match = True
    else:
        determinism_match = None

    redlines = _redline_flags(task_reports)
    has_runtime_error = any(task["errors"] for task in task_reports)
    if has_runtime_error:
        exit_code = 1
        status = "error"
    elif all(task["final_publishable"] for task in task_reports):
        exit_code = 0
        status = "ok"
    else:
        exit_code = 2
        status = "needs_review"

    rounds_distribution = Counter(str(task["rounds_to_pass"]) for task in task_reports)
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "started_at": started_at,
        "finished_at": _utc_now(),
        "elapsed_s": elapsed_s,
        "mode": "smoke" if smoke else "manifest",
        "manifest_source": "builtin:smoke" if builtin else "provided",
        "manifest_sha256": _manifest_digest(selected),
        "repeats": repeats,
        "jobs": jobs,
        "tasks_total": len(task_reports),
        "tasks_passed": sum(1 for item in task_reports if item["final_publishable"]),
        "first_pass_rate": _rate([item["first_pass"] for item in task_reports]),
        "rounds_to_pass_distribution": dict(sorted(rounds_distribution.items())),
        "final_publishable_rate": _rate(
            [item["final_publishable"] for item in task_reports]
        ),
        "repeat_consistency_rate": _rate(
            [item["repeat_consistent"] for item in task_reports]
        ),
        "determinism_match": determinism_match,
        "per_genre": _breakdown(task_reports, "genre"),
        "per_style": _breakdown(task_reports, "style_id"),
        "redline_flags": redlines,
        "creative_review": "pending",
        "unchecked": _unchecked_for_report(task_reports),
        "tool_versions": tools,
        "model_receipt": dict(MODEL_RECEIPT),
        "errors": runtime_errors,
        "exit_code": exit_code,
        "status": status,
        "tasks": task_reports,
    }
    clean_report = _scrub_value(report, out_root)
    json_path = out_root / "report.json"
    md_path = out_root / "report.md"
    with json_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(clean_report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    with md_path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(_write_report_markdown(clean_report))
    return clean_report


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--smoke", action="store_true")
    try:
        args = parser.parse_args(argv)
        if args.manifest is None and not args.smoke:
            raise ValueError("provide --manifest FILE or --smoke")
        report = run_benchmark(
            manifest=args.manifest,
            smoke=args.smoke,
            out=args.out,
            repeats=args.repeats,
            jobs=args.jobs,
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"avs.quality_bench failed: {_redact_text(exc)}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "ok": report["exit_code"] == 0,
                "exit_code": report["exit_code"],
                "report": "report.json",
                "tasks_total": report["tasks_total"],
                "first_pass_rate": report["first_pass_rate"],
                "repeat_consistency_rate": report["repeat_consistency_rate"],
                "determinism_match": report["determinism_match"],
            },
            ensure_ascii=False,
        )
    )
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
