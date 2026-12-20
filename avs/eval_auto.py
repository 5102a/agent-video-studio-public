"""Deterministic evidence adapter for `avs.eval_receipt.v1` (KR1.2).

This module converts already-produced local evidence into a five-dimension
evaluation receipt.  It never calls a model, renders media, executes project
scripts, or uses the network.  All inputs are read as strict JSON (or passed
as JSON-compatible Python values), and the final document is validated with
`avs.eval_schema.validate_eval_schema`.

Public API
----------
``build_receipt(inspect_report, ...) -> dict``
    Build and validate an ``avs.eval_receipt.v1`` document.

``dumps_receipt(receipt) -> str``
    Deterministic, sorted JSON serialization without NaN/Infinity.

``main(argv=None) -> int``
    CLI entry point: ``python -B -m avs.eval_auto``.

Strict caller-supplied JSON formats
-----------------------------------
``cuts`` (path, JSON object, or direct list of seconds)::

    {"version": 1, "cut_times": [1.0, 2.0]}

    - ``version`` must be integer ``1``.
    - ``cut_times`` must be a non-empty, strictly increasing list of finite
      numbers greater than 0 and (when video duration is known) below the
      video duration.

``subtitles`` (path, JSON object, or direct list of cue objects)::

    {"version": 1, "subtitles": [
      {"start": 0.0, "end": 1.5, "text": "..."}
    ]}

    - ``version`` must be integer ``1``; cue keys are exact.
    - Cues must be sorted, non-overlapping, in-bounds, and have non-empty text.
    - Cue text is validated but never copied into the receipt.

``semantic_review`` (path or JSON object), flat evidence format::

    {
      "version": 1,
      "media_sha256": "<64 lowercase hex matching inspect report sha256>",
      "independent": true,
      "score": 3,
      "confidence": 0.8,
      "evidence_refs": [{"time_range": [0, 2], "note": "..."}],
      "reason": "...",
      "reviewer_id": "optional identifier"
    }

    A full valid ``avs.eval_receipt.v1`` document is also accepted.  Its
    narrative dimension and ``is_independent`` flag are used; its media
    digest must match the inspect report.  All generated dimensions remain
    ``method="auto"``.

Hard-gate and evidence rules
----------------------------
- Any blocking technical finding, failed required gate, failed extra gate,
  unmeasured dimension, non-empty unchecked item, or non-independent review
  prevents a ``pass`` verdict.  Averaging scores never overrides a hard gate.
- ``narrative`` is unmeasured unless external semantic evidence is supplied.
- ``aesthetic`` has at most score 3 and confidence at most 0.15 because it is
  only a layout/timing proxy.
- ``av_sync`` is unmeasured without a measured rhythm beat grid, except that
  an explicit audio/video duration mismatch still fails the alignment gate.
- ``is_independent`` defaults to false.  It becomes true only from an explicit
  independent flag in caller-supplied semantic evidence/receipt.
- The default ``created_at`` is a fixed sentinel timestamp so repeated calls
  on identical inputs are byte-identical; callers may pass an explicit
  timezone-aware timestamp when wall-clock provenance is required.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import eval_schema
from .eval_schema import EvalSchemaError

DEFAULT_CREATED_AT = "1970-01-01T00:00:00.000Z"
DEFAULT_EVALUATOR_ID = "avs_eval_auto_v1"
DEFAULT_DURATION_TOLERANCE_S = 1 / 40
DEFAULT_BEAT_TOLERANCE_S = 0.08
VIDEO_DURATION_TOLERANCE_S = 1 / 1000
DEFAULT_ASPECT_TOLERANCE = 0.01

DEFAULT_THRESHOLDS: dict[str, float] = {
    "low_motion_mad": 0.5,
    "flash_step_mad": 32.0,
    "flash_return_mad": 8.0,
    "loop_ssim_drop": 0.08,
    "safe_margin": 0.05,
    "min_text_seconds": 1.0,
    "tolerance_lu": 1.0,
    "max_dbtp": -1.0,
}

_THRESHOLD_KEYS = frozenset(DEFAULT_THRESHOLDS)
_FINDING_KINDS = frozenset({"black", "freeze", "silence"})
_MOTION_FINDING_KINDS = frozenset(
    {
        "unmotivated_hold",
        "still_mobile_object",
        "constant_action",
        "every_opportunity",
        "similar_onset",
        "similar_pose_sequence",
    }
)
_EVIDENCE_KEYS = frozenset({"frame_range", "time_range", "sha256", "note"})
_EVIDENCE_ANCHORS = frozenset({"frame_range", "time_range", "sha256"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PLAN_RE = re.compile(r"^avs-v1:([0-9a-f]{64})$")
_URI_PREFIX_RE = re.compile(r"(?i)^[a-z][a-z0-9+.-]*://")
_EMBEDDED_WIN_RE = re.compile(r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/]")
_EMBEDDED_DRIVE_REL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Z]:[A-Za-z0-9._~$-]"
)
_EMBEDDED_POSIX_RE = re.compile(r"(?<![A-Za-z0-9._-])/(?=[A-Za-z0-9._~-])")
_EMBEDDED_URI_RE = re.compile(r"(?i)\b(?:file|https?|ftp)://")
_EMBEDDED_TILDE_RE = re.compile(r"(?<![A-Za-z0-9])~(?:[A-Za-z0-9._-]*[\\/]|$)")
_EMBEDDED_TRAVERSAL_RE = re.compile(r"(?:^|[\s:;,(])\.\.(?:/|\\|$)")
_EXTRA_GATE_DIMENSIONS = {
    "technical": "technical_hard",
    "aesthetic": "aesthetic",
    "narrative": "narrative",
    "spatiotemporal": "spatiotemporal_consistency",
    "av_sync": "av_sync",
}


class EvalAutoError(ValueError):
    """Raised when evidence is malformed, stale, inconsistent, or unsafe."""


def _is_finite_number(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _require_finite(
    value: Any,
    label: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if not _is_finite_number(value):
        raise EvalAutoError(f"{label} must be a finite number")
    number = float(value)
    if strictly_positive and number <= 0:
        raise EvalAutoError(f"{label} must be greater than zero")
    if minimum is not None and number < minimum:
        raise EvalAutoError(f"{label} must be at least {minimum}")
    if maximum is not None and number > maximum:
        raise EvalAutoError(f"{label} must be at most {maximum}")
    return number


def _require_int(
    value: Any,
    label: str,
    *,
    minimum: int | None = None,
) -> int:
    if type(value) is not int:
        raise EvalAutoError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise EvalAutoError(f"{label} must be at least {minimum}")
    return value


def _require_text(value: Any, label: str) -> str:
    if type(value) is not str or not value.strip() or "\x00" in value:
        raise EvalAutoError(f"{label} must be a non-empty string")
    return value


def _require_sha256(value: Any, label: str) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise EvalAutoError(f"{label} must be 64 lowercase hex characters")
    return value


def _reject_path_like_text(value: str, label: str) -> str:
    """Reject path-like text before adapter prefixes can hide a traversal."""
    if "\\" in value:
        raise EvalAutoError(f"{label} must not contain backslash paths")
    if _EMBEDDED_WIN_RE.search(value) or _EMBEDDED_DRIVE_REL_RE.search(value):
        raise EvalAutoError(f"{label} must not contain drive paths")
    if _EMBEDDED_URI_RE.search(value):
        raise EvalAutoError(f"{label} must not contain a URI")
    if _EMBEDDED_TILDE_RE.search(value):
        raise EvalAutoError(f"{label} must not contain a home-relative path")
    if _EMBEDDED_POSIX_RE.search(value) or value.startswith("/"):
        raise EvalAutoError(f"{label} must not contain absolute POSIX paths")
    if _EMBEDDED_TRAVERSAL_RE.search(value):
        raise EvalAutoError(f"{label} must not contain path traversal")
    if "/" in value and any(
        part in {"", ".", ".."} for part in value.split("/")
    ):
        raise EvalAutoError(f"{label} must not contain illegal path segments")
    return value


def _close(a: float, b: float, tolerance: float = 1e-9) -> bool:
    return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=tolerance)


def _parse_aspect(value: Any, label: str) -> float:
    if _is_finite_number(value):
        aspect = _require_finite(value, label, strictly_positive=True)
        return aspect
    if type(value) is str:
        text = value.strip()
        if ":" in text:
            left, right = text.split(":", 1)
        elif "/" in text:
            left, right = text.split("/", 1)
        else:
            try:
                numeric = float(text)
            except ValueError as exc:
                raise EvalAutoError(
                    f"{label} must look like W:H, W/H, or a positive number"
                ) from exc
            return _require_finite(numeric, label, strictly_positive=True)
        try:
            numerator = float(left.strip())
            denominator = float(right.strip())
        except ValueError as exc:
            raise EvalAutoError(
                f"{label} must use numeric width and height terms"
            ) from exc
        numerator = _require_finite(numerator, f"{label} width", strictly_positive=True)
        denominator = _require_finite(
            denominator, f"{label} height", strictly_positive=True
        )
        return numerator / denominator
    raise EvalAutoError(f"{label} must look like W:H, W/H, or a positive number")


def _normalise_json_value(value: Any, label: str, depth: int = 0) -> Any:
    if depth > 64:
        raise EvalAutoError(f"{label} exceeds maximum nesting depth")
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise EvalAutoError(f"{label} contains a non-finite number")
        return value
    if type(value) is list:
        return [
            _normalise_json_value(item, f"{label}[{index}]", depth + 1)
            for index, item in enumerate(value)
        ]
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise EvalAutoError(f"{label} keys must be strings")
            result[key] = _normalise_json_value(item, f"{label}.{key}", depth + 1)
        return result
    raise EvalAutoError(f"{label} contains a non-JSON value")


def _canonical_json_bytes(value: Any, label: str) -> tuple[Any, str]:
    normalised = _normalise_json_value(value, label)
    try:
        text = json.dumps(
            normalised,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise EvalAutoError(f"{label} cannot be serialized as strict JSON: {exc}") from exc
    data = text.encode("utf-8")
    if len(data) > eval_schema.MAX_JSON_BYTES:
        raise EvalAutoError(f"{label} exceeds {eval_schema.MAX_JSON_BYTES} bytes")
    try:
        parsed = eval_schema.loads_eval_json(data, max_bytes=eval_schema.MAX_JSON_BYTES)
    except EvalSchemaError as exc:
        raise EvalAutoError(f"{label} is not strict JSON: {exc}") from exc
    return parsed, hashlib.sha256(data).hexdigest()


def _load_json(
    source: str | os.PathLike[str] | Mapping[str, Any] | bytes | bytearray | Sequence[Any],
    label: str,
) -> tuple[Any, str]:
    """Load a local JSON file or normalise an in-memory JSON value.

    Returns ``(document, sha256_of_source_bytes_or_canonical_json)``.
    """
    if isinstance(source, (bytes, bytearray)):
        data = bytes(source)
        if len(data) > eval_schema.MAX_JSON_BYTES:
            raise EvalAutoError(f"{label} exceeds {eval_schema.MAX_JSON_BYTES} bytes")
        try:
            parsed = eval_schema.loads_eval_json(data, max_bytes=eval_schema.MAX_JSON_BYTES)
        except EvalSchemaError as exc:
            raise EvalAutoError(f"{label}: {exc}") from exc
        return parsed, hashlib.sha256(data).hexdigest()

    if isinstance(source, str) and source.lstrip().startswith(("{", "[")):
        data = source.encode("utf-8")
        if len(data) > eval_schema.MAX_JSON_BYTES:
            raise EvalAutoError(f"{label} exceeds {eval_schema.MAX_JSON_BYTES} bytes")
        try:
            parsed = eval_schema.loads_eval_json(data, max_bytes=eval_schema.MAX_JSON_BYTES)
        except EvalSchemaError as exc:
            raise EvalAutoError(f"{label}: {exc}") from exc
        return parsed, hashlib.sha256(data).hexdigest()

    if isinstance(source, (str, os.PathLike)):
        raw_path = os.fspath(source)
        if not raw_path:
            raise EvalAutoError(f"{label} path must not be empty")
        if _URI_PREFIX_RE.match(raw_path):
            raise EvalAutoError(f"{label} must be a local path, not a URI")
        path = Path(raw_path)
        try:
            if path.is_symlink():
                raise EvalAutoError(f"{label} must not be a symlink")
            if not path.is_file():
                raise EvalAutoError(f"{label} must be a regular local file")
            with path.open("rb") as stream:
                data = stream.read(eval_schema.MAX_JSON_BYTES + 1)
        except EvalAutoError:
            raise
        except OSError as exc:
            raise EvalAutoError(f"{label} cannot be read: {exc}") from exc
        if len(data) > eval_schema.MAX_JSON_BYTES:
            raise EvalAutoError(f"{label} exceeds {eval_schema.MAX_JSON_BYTES} bytes")
        try:
            parsed = eval_schema.loads_eval_json(data, max_bytes=eval_schema.MAX_JSON_BYTES)
        except EvalSchemaError as exc:
            raise EvalAutoError(f"{label}: {exc}") from exc
        return parsed, hashlib.sha256(data).hexdigest()

    return _canonical_json_bytes(source, label)


def _validate_thresholds(
    report_thresholds: Any,
    overrides: Mapping[str, Any] | None,
) -> dict[str, float]:
    if report_thresholds is None:
        report_values: dict[str, float] = {}
    elif isinstance(report_thresholds, Mapping):
        report_values = {}
        for key, value in report_thresholds.items():
            if key not in _THRESHOLD_KEYS:
                raise EvalAutoError(f"inspect report threshold {key!r} is not recognised")
            report_values[key] = _validate_threshold_value(key, value)
    else:
        raise EvalAutoError("inspect report thresholds must be an object")

    merged = dict(DEFAULT_THRESHOLDS)
    merged.update(report_values)
    if overrides is not None:
        if not isinstance(overrides, Mapping):
            raise EvalAutoError("thresholds must be an object")
        for key, value in overrides.items():
            if key not in _THRESHOLD_KEYS:
                raise EvalAutoError(f"threshold override {key!r} is not recognised")
            merged[key] = _validate_threshold_value(key, value)

    base_step = merged["flash_step_mad"]
    base_return = merged["flash_return_mad"]
    if (
        abs(base_step - report_values.get("flash_step_mad", DEFAULT_THRESHOLDS["flash_step_mad"]))
        > 1e-12
        or abs(
            base_return
            - report_values.get("flash_return_mad", DEFAULT_THRESHOLDS["flash_return_mad"])
        )
        > 1e-12
    ):
        raise EvalAutoError(
            "flash thresholds cannot be overridden because the aggregated inspect "
            "report does not contain frame-step history"
        )
    return merged


def _validate_threshold_value(key: str, value: Any) -> float:
    number = _require_finite(value, f"threshold {key}")
    if key in {
        "low_motion_mad",
        "flash_step_mad",
        "flash_return_mad",
        "loop_ssim_drop",
        "min_text_seconds",
        "tolerance_lu",
    } and number < 0:
        raise EvalAutoError(f"threshold {key} must not be negative")
    if key == "safe_margin" and not 0 <= number <= 1:
        raise EvalAutoError("threshold safe_margin must be between 0 and 1")
    return number


def _parse_findings(
    raw: Any,
    label: str,
    video_duration: float | None,
) -> list[dict[str, Any]]:
    if type(raw) is not list:
        raise EvalAutoError(f"{label} must be a list")
    findings: list[dict[str, Any]] = []
    allowed = {"kind", "start", "end", "shots"}
    for index, item in enumerate(raw):
        where = f"{label}[{index}]"
        if not isinstance(item, Mapping):
            raise EvalAutoError(f"{where} must be an object")
        unknown = sorted(set(item) - allowed)
        if unknown:
            raise EvalAutoError(f"{where} has unknown fields {unknown}")
        kind = item.get("kind")
        if kind not in _FINDING_KINDS:
            raise EvalAutoError(f"{where}.kind must be black, freeze, or silence")
        start = _require_finite(item.get("start"), f"{where}.start")
        end = _require_finite(item.get("end"), f"{where}.end")
        if start < 0 or end <= start:
            raise EvalAutoError(f"{where} requires 0 <= start < end")
        if video_duration is not None and end > video_duration + 1e-3:
            raise EvalAutoError(f"{where}.end exceeds video duration")
        shots = item.get("shots", [])
        if type(shots) is not list or any(
            type(shot) is not str or not shot.strip() for shot in shots
        ):
            raise EvalAutoError(f"{where}.shots must be a list of strings")
        findings.append(
            {
                "kind": kind,
                "start": start,
                "end": end,
                "shots": list(shots),
            }
        )
    return findings


def _parse_motion_rows(
    raw: Any,
    frames: int | None,
    thresholds: Mapping[str, float],
) -> list[dict[str, Any]]:
    if type(raw) is not list:
        raise EvalAutoError("inspect report motion must be a list")
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        where = f"inspect motion[{index}]"
        if not isinstance(item, Mapping):
            raise EvalAutoError(f"{where} must be an object")
        start = _require_int(item.get("start"), f"{where}.start", minimum=0)
        end = _require_int(item.get("end"), f"{where}.end", minimum=1)
        if end <= start:
            raise EvalAutoError(f"{where} requires start < end")
        if frames is not None and end > frames:
            raise EvalAutoError(f"{where}.end exceeds video frame count")

        mean_mad = item.get("mean_mad")
        if mean_mad is not None:
            mean_mad = _require_finite(mean_mad, f"{where}.mean_mad", minimum=0)
        peak_mad = item.get("peak_mad")
        if peak_mad is not None:
            peak_mad = _require_finite(peak_mad, f"{where}.peak_mad", minimum=0)
        low_flag = item.get("low_motion")
        if low_flag is not None and type(low_flag) is not bool:
            raise EvalAutoError(f"{where}.low_motion must be a boolean or null")

        raw_flashes = item.get("flashes", [])
        if type(raw_flashes) is not list:
            raise EvalAutoError(f"{where}.flashes must be a list")
        flashes: list[int] = []
        for flash_index, flash in enumerate(raw_flashes):
            flash_where = f"{where}.flashes[{flash_index}]"
            if not isinstance(flash, Mapping):
                raise EvalAutoError(f"{flash_where} must be an object")
            frame = _require_int(flash.get("frame"), f"{flash_where}.frame", minimum=0)
            if not start <= frame < end:
                raise EvalAutoError(f"{flash_where}.frame is outside its shot")
            values: dict[str, float] = {}
            for key in ("into", "out", "return"):
                if key in flash:
                    values[key] = _require_finite(
                        flash[key], f"{flash_where}.{key}", minimum=0
                    )
            if len(values) == 3:
                threshold_hit = (
                    min(values["into"], values["out"]) >= thresholds["flash_step_mad"]
                    and values["return"] <= thresholds["flash_return_mad"]
                )
                if not threshold_hit:
                    raise EvalAutoError(
                        f"{flash_where} does not satisfy the configured flash thresholds"
                    )
            flashes.append(frame)
        rows.append(
            {
                "start": start,
                "end": end,
                "mean_mad": mean_mad,
                "peak_mad": peak_mad,
                "flashes": flashes,
            }
        )
    return rows


def _parse_loop(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise EvalAutoError("inspect report loop must be an object or null")
    drop = _require_finite(raw.get("drop"), "loop.drop")
    for key in ("last_step_ssim", "first_step_ssim", "seam_ssim"):
        if key in raw and raw[key] is not None:
            _require_finite(raw[key], f"loop.{key}")
    if "flagged" in raw and raw["flagged"] is not None and type(raw["flagged"]) is not bool:
        raise EvalAutoError("loop.flagged must be a boolean or null")
    return {"drop": drop}


def _parse_audio(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise EvalAutoError("inspect report audio must be an object or null")
    audio: dict[str, Any] = {}
    for key in ("integrated_lufs", "target_lufs", "true_peak_dbtp"):
        value = raw.get(key)
        audio[key] = None if value is None else _require_finite(value, f"audio.{key}")
    for key in ("off_target", "high_peak"):
        value = raw.get(key)
        if value is not None and type(value) is not bool:
            raise EvalAutoError(f"audio.{key} must be a boolean or null")
        audio[key] = value
    return audio


def _parse_motion_review(
    raw: Any,
    media_sha256: str,
    *,
    authority: str | None = None,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise EvalAutoError("motion review report must be an object")
    findings_raw = raw.get("findings")
    if type(findings_raw) is not list:
        raise EvalAutoError("motion review findings must be a list")
    unmeasured_raw = raw.get("unmeasured")
    if type(unmeasured_raw) is not list:
        raise EvalAutoError("motion review unmeasured must be a list")

    identity = raw.get("identity")
    if identity is not None:
        if not isinstance(identity, Mapping):
            raise EvalAutoError("motion review identity must be an object")
        movie_hash = identity.get("movie")
        if movie_hash is not None:
            movie_hash = _require_sha256(movie_hash, "motion review identity.movie")
            if movie_hash != media_sha256:
                raise EvalAutoError("motion review movie digest does not match inspect report")

    counts: dict[str, int] = {}
    for index, finding in enumerate(findings_raw):
        where = f"motion review findings[{index}]"
        if not isinstance(finding, Mapping):
            raise EvalAutoError(f"{where} must be an object")
        kind = finding.get("kind")
        if kind not in _MOTION_FINDING_KINDS:
            raise EvalAutoError(f"{where}.kind is not recognised")
        counts[kind] = counts.get(kind, 0) + 1
        if "shot" in finding:
            _require_int(finding["shot"], f"{where}.shot", minimum=1)
        if "shots" in finding:
            shots = finding["shots"]
            if type(shots) is not list or not shots:
                raise EvalAutoError(f"{where}.shots must be a non-empty list")
            for shot_index, shot in enumerate(shots):
                _require_int(shot, f"{where}.shots[{shot_index}]", minimum=1)
        if "window_s" in finding:
            _require_finite(finding["window_s"], f"{where}.window_s", minimum=0)

    unmeasured: list[tuple[int, str]] = []
    for index, item in enumerate(unmeasured_raw):
        where = f"motion review unmeasured[{index}]"
        if type(item) is not list or len(item) != 2:
            raise EvalAutoError(f"{where} must be a two-item list")
        shot = item[0]
        if type(shot) is str:
            if not shot.isascii() or not shot.isdecimal():
                raise EvalAutoError(f"{where}[0] must be a positive shot number")
            shot_number = int(shot)
        else:
            shot_number = _require_int(shot, f"{where}[0]", minimum=1)
        if shot_number < 1:
            raise EvalAutoError(f"{where}[0] must be a positive shot number")
        subject = _require_text(item[1], f"{where}[1]")
        unmeasured.append((shot_number, subject))

    usage_raw = raw.get("usage")
    usage_nonempty = False
    if usage_raw is not None:
        if not isinstance(usage_raw, Mapping):
            raise EvalAutoError("motion review usage must be an object")
        usage_nonempty = bool(usage_raw)

    return {
        "counts": counts,
        "findings_count": sum(counts.values()),
        "unmeasured_count": len(unmeasured),
        "usage_nonempty": usage_nonempty,
        "authority": authority,
    }


def _copy_evidence_refs(raw: Any, label: str) -> list[dict[str, Any]]:
    if type(raw) is not list or not 1 <= len(raw) <= 128:
        raise EvalAutoError(f"{label} must contain 1 to 128 evidence references")
    refs: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        where = f"{label}[{index}]"
        if not isinstance(item, Mapping):
            raise EvalAutoError(f"{where} must be an object")
        unknown = sorted(set(item) - _EVIDENCE_KEYS)
        if unknown:
            raise EvalAutoError(f"{where} has unknown keys {unknown}")
        if not set(item) & _EVIDENCE_ANCHORS:
            raise EvalAutoError(f"{where} needs frame_range, time_range, or sha256")
        ref: dict[str, Any] = {}
        if "frame_range" in item:
            ref["frame_range"] = _validate_range(
                item["frame_range"], f"{where}.frame_range", integer=True
            )
        if "time_range" in item:
            ref["time_range"] = _validate_range(
                item["time_range"], f"{where}.time_range", integer=False
            )
        if "sha256" in item:
            ref["sha256"] = _require_sha256(item["sha256"], f"{where}.sha256")
        if "note" in item:
            note = _require_text(item["note"], f"{where}.note")
            ref["note"] = _reject_path_like_text(note, f"{where}.note")
        refs.append(ref)
    return refs


def _validate_range(value: Any, label: str, *, integer: bool) -> list[Any]:
    if type(value) is list and len(value) == 2:
        start, end = value
    elif isinstance(value, Mapping) and set(value) == {"start", "end"}:
        start, end = value["start"], value["end"]
    else:
        raise EvalAutoError(f"{label} must be [start, end] or an object with start and end")
    if integer:
        start = _require_int(start, f"{label}.start", minimum=0)
        end = _require_int(end, f"{label}.end", minimum=1)
    else:
        start = _require_finite(start, f"{label}.start", minimum=0)
        end = _require_finite(end, f"{label}.end")
    if end <= start:
        raise EvalAutoError(f"{label} requires start < end")
    return [start, end]


def _append_evidence_refs(
    refs: list[dict[str, Any]],
    extra: Iterable[dict[str, Any]],
    *,
    limit: int = 128,
) -> None:
    seen = {json.dumps(item, sort_keys=True, ensure_ascii=False) for item in refs}
    for item in extra:
        if len(refs) >= limit:
            break
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            refs.append(item)
            seen.add(key)


def _parse_cuts(
    source: Any,
    video_duration: float | None,
) -> tuple[list[float] | None, str | None]:
    if source is None:
        return None, None
    if isinstance(source, (str, os.PathLike, bytes, bytearray, Mapping)):
        doc, digest = _load_json(source, "cut schedule")
        if not isinstance(doc, Mapping):
            raise EvalAutoError("cut schedule JSON must be an object")
        if set(doc) != {"version", "cut_times"}:
            raise EvalAutoError("cut schedule JSON must contain only version and cut_times")
        if type(doc["version"]) is not int or doc["version"] != 1:
            raise EvalAutoError("cut schedule version must be integer 1")
        raw_times = doc["cut_times"]
    elif type(source) is list:
        raw_times = source
        _, digest = _canonical_json_bytes({"version": 1, "cut_times": raw_times}, "cut schedule")
    else:
        raise EvalAutoError("cuts must be a JSON path, object, or list of numbers")
    if type(raw_times) is not list or not raw_times:
        raise EvalAutoError("cut_times must be a non-empty list")
    if len(raw_times) > 4096:
        raise EvalAutoError("cut_times exceeds 4096 entries")
    times: list[float] = []
    previous: float | None = None
    for index, raw_time in enumerate(raw_times):
        value = _require_finite(raw_time, f"cut_times[{index}]", strictly_positive=True)
        if video_duration is not None and value >= video_duration:
            raise EvalAutoError(f"cut_times[{index}] must be below video duration")
        if previous is not None and value <= previous:
            raise EvalAutoError("cut_times must be strictly increasing and unique")
        times.append(value)
        previous = value
    return times, digest


def _parse_subtitles(
    source: Any,
    video_duration: float | None,
) -> tuple[list[tuple[float, float]] | None, str | None]:
    if source is None:
        return None, None
    if isinstance(source, (str, os.PathLike, bytes, bytearray, Mapping)):
        doc, digest = _load_json(source, "subtitle schedule")
        if not isinstance(doc, Mapping):
            raise EvalAutoError("subtitle schedule JSON must be an object")
        if set(doc) != {"version", "subtitles"}:
            raise EvalAutoError(
                "subtitle schedule JSON must contain only version and subtitles"
            )
        if type(doc["version"]) is not int or doc["version"] != 1:
            raise EvalAutoError("subtitle schedule version must be integer 1")
        raw_cues = doc["subtitles"]
    elif type(source) is list:
        raw_cues = source
        _, digest = _canonical_json_bytes(
            {"version": 1, "subtitles": raw_cues}, "subtitle schedule"
        )
    else:
        raise EvalAutoError("subtitles must be a JSON path, object, or list of cue objects")
    if type(raw_cues) is not list:
        raise EvalAutoError("subtitles must be a list")
    if len(raw_cues) > 4096:
        raise EvalAutoError("subtitles exceeds 4096 entries")
    cues: list[tuple[float, float]] = []
    previous_end: float | None = None
    for index, cue in enumerate(raw_cues):
        where = f"subtitles[{index}]"
        if not isinstance(cue, Mapping):
            raise EvalAutoError(f"{where} must be an object")
        if set(cue) != {"start", "end", "text"}:
            raise EvalAutoError(f"{where} must contain exactly start, end, and text")
        start = _require_finite(cue["start"], f"{where}.start", minimum=0)
        end = _require_finite(cue["end"], f"{where}.end")
        if end <= start:
            raise EvalAutoError(f"{where} requires start < end")
        if video_duration is not None and end > video_duration + 1e-6:
            raise EvalAutoError(f"{where}.end exceeds video duration")
        _require_text(cue["text"], f"{where}.text")
        if previous_end is not None and start < previous_end - 1e-9:
            raise EvalAutoError("subtitles must be sorted and non-overlapping")
        cues.append((start, end))
        previous_end = end
    return cues, digest


def _parse_semantic_review(
    source: Any,
    media_sha256: str,
) -> dict[str, Any] | None:
    if source is None:
        return None
    doc, digest = _load_json(source, "semantic review")
    if not isinstance(doc, Mapping):
        raise EvalAutoError("semantic review JSON must be an object")

    if "schema_version" in doc:
        validation = eval_schema.validate_eval_schema(doc)
        if not validation["ok"]:
            raise EvalAutoError(
                "semantic review receipt is not valid: " + "; ".join(validation["errors"])
            )
        if doc["media_sha256"] != media_sha256:
            raise EvalAutoError("semantic review receipt media digest does not match inspect report")
        narrative = doc["dimensions"]["narrative"]
        independent = doc["is_independent"] is True
        if narrative["score"] is None or narrative["confidence"] is None:
            return {
                "measured": False,
                "independent": independent,
                "digest": digest,
                "digest_note": (
                    "independent review receipt digest"
                    if independent
                    else "external review receipt digest"
                ),
            }
        refs = _copy_evidence_refs(
            narrative["evidence_refs"], "semantic review narrative evidence_refs"
        )
        return {
            "measured": True,
            "independent": independent,
            "score": narrative["score"],
            "confidence": float(narrative["confidence"]),
            "evidence_refs": refs,
            "reason": narrative["reason"],
            "digest": digest,
            "digest_note": (
                "independent review receipt digest"
                if independent
                else "external review receipt digest"
            ),
        }

    allowed = {
        "version",
        "media_sha256",
        "independent",
        "score",
        "confidence",
        "evidence_refs",
        "reason",
        "reviewer_id",
    }
    required = allowed - {"reviewer_id"}
    missing = sorted(required - set(doc))
    unknown = sorted(set(doc) - allowed)
    if missing:
        raise EvalAutoError(f"semantic review is missing fields {missing}")
    if unknown:
        raise EvalAutoError(f"semantic review has unknown fields {unknown}")
    if type(doc["version"]) is not int or doc["version"] != 1:
        raise EvalAutoError("semantic review version must be integer 1")
    declared_sha = _require_sha256(doc["media_sha256"], "semantic review media_sha256")
    if declared_sha != media_sha256:
        raise EvalAutoError("semantic review media digest does not match inspect report")
    if type(doc["independent"]) is not bool:
        raise EvalAutoError("semantic review independent must be a boolean")
    score = _require_int(doc["score"], "semantic review score", minimum=0)
    if score > 4:
        raise EvalAutoError("semantic review score must be between 0 and 4")
    confidence = _require_finite(
        doc["confidence"], "semantic review confidence", minimum=0, maximum=1
    )
    refs = _copy_evidence_refs(doc["evidence_refs"], "semantic review evidence_refs")
    reason = _reject_path_like_text(
        _require_text(doc["reason"], "semantic review reason"),
        "semantic review reason",
    )
    if "reviewer_id" in doc:
        _reject_path_like_text(
            _require_text(doc["reviewer_id"], "semantic review reviewer_id"),
            "semantic review reviewer_id",
        )
    return {
        "measured": True,
        "independent": doc["independent"],
        "score": score,
        "confidence": confidence,
        "evidence_refs": refs,
        "reason": reason,
        "digest": digest,
        "digest_note": "external semantic evidence digest",
    }


def _parse_rhythm(source: Any) -> tuple[dict[str, Any] | None, str | None]:
    if source is None:
        return None, None
    doc, digest = _load_json(source, "rhythm report")
    if not isinstance(doc, Mapping):
        raise EvalAutoError("rhythm report must be a JSON object")
    duration = _require_finite(
        doc.get("duration_s"), "rhythm.duration_s", strictly_positive=True
    )
    raw_beats = doc.get("beats_s")
    if type(raw_beats) is not list:
        raise EvalAutoError("rhythm.beats_s must be a list")
    beats: list[float] = []
    previous: float | None = None
    for index, raw_beat in enumerate(raw_beats):
        beat = _require_finite(raw_beat, f"rhythm.beats_s[{index}]", minimum=0)
        if beat > duration + 1e-6:
            raise EvalAutoError(f"rhythm.beats_s[{index}] exceeds audio duration")
        if previous is not None and beat <= previous:
            raise EvalAutoError("rhythm.beats_s must be strictly increasing")
        beats.append(beat)
        previous = beat
    bpm_raw = doc.get("bpm")
    bpm = None if bpm_raw is None else _require_finite(
        bpm_raw, "rhythm.bpm", strictly_positive=True
    )
    if beats and bpm is None:
        raise EvalAutoError("rhythm report has beats but no measured BPM")
    confidence = _require_finite(
        doc.get("confidence"), "rhythm.confidence", minimum=0, maximum=1
    )
    warnings = doc.get("warnings", [])
    if type(warnings) is not list or any(type(item) is not str for item in warnings):
        raise EvalAutoError("rhythm.warnings must be a list of strings")
    return {
        "duration_s": duration,
        "beats_s": beats,
        "bpm": bpm,
        "confidence": confidence,
        "warnings": list(warnings),
    }, digest


def _summarize_text_boxes(
    raw_text: Any,
    *,
    frames: int | None,
    fps: float | None,
    width: int | None,
    height: int | None,
    thresholds: Mapping[str, float],
    threshold_overrides: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if raw_text is None:
        raw_text = []
    if type(raw_text) is not list:
        raise EvalAutoError("inspect report text must be a list")
    dimensions_present = width is not None and height is not None
    if (
        not dimensions_present
        and threshold_overrides is not None
        and any(key in threshold_overrides for key in ("safe_margin", "min_text_seconds"))
    ):
        raise EvalAutoError(
            "cannot apply text thresholds because inspect frame dimensions are missing"
        )

    total = 0
    overflow_boxes = 0
    unsafe_boxes = 0
    short_boxes = 0
    safe_boxes = 0
    refs: list[dict[str, Any]] = []

    for index, record in enumerate(raw_text):
        where = f"inspect text[{index}]"
        if not isinstance(record, Mapping):
            raise EvalAutoError(f"{where} must be an object")
        kind = record.get("kind")
        if type(kind) is not str:
            raise EvalAutoError(f"{where}.kind must be a string")
        if kind != "box":
            continue

        x = _require_finite(record.get("x"), f"{where}.x")
        y = _require_finite(record.get("y"), f"{where}.y")
        box_width = _require_finite(record.get("width"), f"{where}.width")
        box_height = _require_finite(record.get("height"), f"{where}.height")
        if box_width <= 0 or box_height <= 0:
            raise EvalAutoError(f"{where} requires positive width and height")

        start = record.get("start")
        end = record.get("end")
        if start is not None or end is not None:
            start = _require_int(start, f"{where}.start", minimum=0)
            end = _require_int(end, f"{where}.end", minimum=1)
            if end <= start:
                raise EvalAutoError(f"{where} requires start < end")
            if frames is not None and end > frames:
                raise EvalAutoError(f"{where}.end exceeds video frame count")

        seconds_raw = record.get("seconds")
        seconds: float | None = None
        if seconds_raw is not None:
            seconds = _require_finite(seconds_raw, f"{where}.seconds", minimum=0)
        elif start is not None and end is not None and fps is not None:
            seconds = (end - start) / fps

        raw_flags = record.get("flags", [])
        if type(raw_flags) is not list or any(type(flag) is not str for flag in raw_flags):
            raise EvalAutoError(f"{where}.flags must be a list of strings")

        if dimensions_present:
            assert width is not None
            assert height is not None
            overflow = (
                x < 0
                or y < 0
                or x + box_width > width
                or y + box_height > height
            )
            gap_x = min(x, width - (x + box_width))
            gap_y = min(y, height - (y + box_height))
            unsafe = (
                gap_x < width * thresholds["safe_margin"]
                or gap_y < height * thresholds["safe_margin"]
            )
            if seconds is None:
                short = "short" in raw_flags
            else:
                short = seconds < thresholds["min_text_seconds"]
        else:
            overflow = any(
                flag.startswith("overflow_") or flag == "overflow" for flag in raw_flags
            )
            unsafe = any(
                flag.startswith("unsafe_") or flag == "unsafe" for flag in raw_flags
            )
            short = "short" in raw_flags

        total += 1
        if overflow:
            overflow_boxes += 1
        if unsafe:
            unsafe_boxes += 1
        if short:
            short_boxes += 1
        if not overflow and not unsafe:
            safe_boxes += 1
        if start is not None and end is not None and start < end and len(refs) < 64:
            refs.append(
                {
                    "frame_range": [start, min(end, frames)] if frames is not None else [start, end],
                    "note": "text box geometry record",
                }
            )

    return {
        "total": total,
        "safe": safe_boxes,
        "overflow": overflow_boxes,
        "unsafe": unsafe_boxes,
        "short": short_boxes,
        "refs": refs,
    }


def _derive_blind_id(media_sha256: str, fingerprint: str) -> str:
    material = f"{media_sha256}:{fingerprint}".encode()
    return "auto_" + hashlib.sha256(material).hexdigest()[:16]


def _nearest_beat_distances(cuts: Sequence[float], beats: Sequence[float]) -> list[float]:
    distances: list[float] = []
    for cut in cuts:
        index = bisect.bisect_left(beats, cut)
        candidates: list[float] = []
        if index < len(beats):
            candidates.append(abs(beats[index] - cut))
        if index > 0:
            candidates.append(abs(beats[index - 1] - cut))
        distances.append(min(candidates))
    return distances


def _extra_gate_dimension(gate_id: str) -> str:
    prefix = gate_id.split(".", 1)[0]
    dimension = _EXTRA_GATE_DIMENSIONS.get(prefix)
    if dimension is None:
        raise EvalAutoError(f"cannot derive dimension for extra gate {gate_id!r}")
    return dimension


def build_receipt(
    inspect_report: str | os.PathLike[str] | Mapping[str, Any] | bytes,
    *,
    quality_report: str | os.PathLike[str] | Mapping[str, Any] | bytes | None = None,
    motion_report: str | os.PathLike[str] | Mapping[str, Any] | bytes | None = None,
    rhythm_report: str | os.PathLike[str] | Mapping[str, Any] | bytes | None = None,
    cuts: str | os.PathLike[str] | Mapping[str, Any] | Sequence[float] | None = None,
    subtitles: (
        str | os.PathLike[str] | Mapping[str, Any] | Sequence[Mapping[str, Any]] | None
    ) = None,
    semantic_review: str | os.PathLike[str] | Mapping[str, Any] | bytes | None = None,
    fps: float | None = None,
    frames: int | None = None,
    duration_s: float | None = None,
    expected_width: int | None = None,
    expected_height: int | None = None,
    expected_aspect: (
        float | str | tuple[float | int, float | int] | None
    ) = None,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
    audio_duration_s: float | None = None,
    blind_id: str | None = None,
    fingerprint: str | None = None,
    media_sha256: str | None = None,
    evaluator_id: str = DEFAULT_EVALUATOR_ID,
    independent: bool | None = None,
    mode: str = "blind",
    created_at: str = DEFAULT_CREATED_AT,
    thresholds: Mapping[str, float] | None = None,
    duration_tolerance_s: float = DEFAULT_DURATION_TOLERANCE_S,
    beat_tolerance_s: float = DEFAULT_BEAT_TOLERANCE_S,
    forbidden_terms: Iterable[str] = (),
) -> dict[str, Any]:
    """Build and strictly validate an ``avs.eval_receipt.v1`` document."""
    if independent is not None and type(independent) is not bool:
        raise EvalAutoError("independent must be a boolean or null")
    if mode not in eval_schema.MODES:
        raise EvalAutoError(f"mode must be one of {sorted(eval_schema.MODES)}")
    if eval_schema.parse_timestamp(created_at) is None:
        raise EvalAutoError("created_at must be a timezone-aware ISO-8601 timestamp")
    evaluator_id = _require_text(evaluator_id, "evaluator_id")
    duration_tolerance_s = _require_finite(
        duration_tolerance_s, "duration_tolerance_s", minimum=0
    )
    beat_tolerance_s = _require_finite(beat_tolerance_s, "beat_tolerance_s", minimum=0)
    if fps is not None:
        fps = _require_finite(fps, "fps", strictly_positive=True)
    if frames is not None:
        frames = _require_int(frames, "frames", minimum=1)
    if duration_s is not None:
        duration_s = _require_finite(duration_s, "duration_s", strictly_positive=True)
    if expected_width is not None:
        expected_width = _require_int(expected_width, "expected_width", minimum=1)
    if expected_height is not None:
        expected_height = _require_int(expected_height, "expected_height", minimum=1)
    expected_aspect_value: float | None = None
    if expected_aspect is not None:
        if isinstance(expected_aspect, (tuple, list)):
            if len(expected_aspect) != 2:
                raise EvalAutoError(
                    "expected_aspect sequence must contain width and height"
                )
            aspect_width = _require_finite(
                expected_aspect[0],
                "expected_aspect width",
                strictly_positive=True,
            )
            aspect_height = _require_finite(
                expected_aspect[1],
                "expected_aspect height",
                strictly_positive=True,
            )
            expected_aspect_value = aspect_width / aspect_height
        else:
            expected_aspect_value = _parse_aspect(
                expected_aspect, "expected_aspect"
            )
    aspect_tolerance = _require_finite(
        aspect_tolerance, "aspect_tolerance", minimum=0
    )
    if audio_duration_s is not None:
        audio_duration_s = _require_finite(
            audio_duration_s, "audio_duration_s", strictly_positive=True
        )
    if fingerprint is not None:
        fingerprint = _require_sha256(fingerprint, "fingerprint")

    if isinstance(forbidden_terms, str):
        forbidden_tuple: tuple[str, ...] = (forbidden_terms,)
    else:
        forbidden_tuple = tuple(forbidden_terms)

    inspect_doc, inspect_digest = _load_json(inspect_report, "inspect report")
    if not isinstance(inspect_doc, Mapping):
        raise EvalAutoError("inspect report must be a JSON object")
    report_sha = _require_sha256(inspect_doc.get("sha256"), "inspect report sha256")
    if media_sha256 is not None:
        media_sha256 = _require_sha256(media_sha256, "media_sha256")
        if media_sha256 != report_sha:
            raise EvalAutoError("media_sha256 does not match inspect report sha256")
    else:
        media_sha256 = report_sha

    review = inspect_doc.get("review")
    if not isinstance(review, Mapping):
        raise EvalAutoError("inspect report review must be an object")

    meta: dict[str, Any] = {}
    if "frames" in review:
        meta["frames"] = _require_int(review["frames"], "inspect review.frames", minimum=1)
    if "fps" in review:
        meta["fps"] = _require_finite(
            review["fps"], "inspect review.fps", strictly_positive=True
        )
    if "width" in review:
        meta["width"] = _require_int(review["width"], "inspect review.width", minimum=1)
    if "height" in review:
        meta["height"] = _require_int(review["height"], "inspect review.height", minimum=1)
    meta_frames = meta.get("frames")
    meta_fps = meta.get("fps")
    meta_width = meta.get("width")
    meta_height = meta.get("height")
    core_meta = None not in (meta_frames, meta_fps, meta_width, meta_height)
    video_duration = (
        float(meta_frames) / float(meta_fps)
        if meta_frames is not None and meta_fps is not None
        else None
    )

    if fingerprint is None:
        plan = review.get("plan")
        if type(plan) is str:
            match = _PLAN_RE.fullmatch(plan)
        else:
            match = None
        fingerprint = match.group(1) if match is not None else media_sha256

    thresholds_map = _validate_thresholds(inspect_doc.get("thresholds"), thresholds)

    # Preserve every original unchecked item in exact order before merging adapter gaps.
    raw_unchecked = inspect_doc.get("unchecked")
    if raw_unchecked is None:
        unchecked: list[str] = []
        unchecked_missing = True
    elif type(raw_unchecked) is not list:
        raise EvalAutoError("inspect report unchecked must be a list")
    else:
        unchecked = []
        unchecked_missing = False
        seen_unchecked: set[str] = set()
        for index, item in enumerate(raw_unchecked):
            text = _require_text(item, f"inspect unchecked[{index}]")
            text = _reject_path_like_text(text, f"inspect unchecked[{index}]")
            if text in seen_unchecked:
                raise EvalAutoError(f"inspect unchecked[{index}] is a duplicate")
            seen_unchecked.add(text)
            unchecked.append(text)

    original_unchecked_cf = [item.casefold() for item in unchecked]

    def add_unchecked(item: str) -> None:
        if item not in unchecked:
            unchecked.append(item)

    def has_original_phrase(*phrases: str) -> bool:
        return any(
            all(phrase in existing for phrase in phrases)
            for existing in original_unchecked_cf
        )

    if unchecked_missing:
        add_unchecked("auto: inspect unchecked list missing")

    creative_review = inspect_doc.get("creative_review")
    if creative_review is None:
        add_unchecked("auto: creative review status missing")
    elif type(creative_review) is not str or not creative_review.strip():
        raise EvalAutoError("inspect report creative_review must be a non-empty string")
    elif creative_review == "pending":
        add_unchecked("auto: creative review pending")
    elif creative_review != "complete":
        add_unchecked("auto: creative review not complete")

    # Quality findings from inspect review and optional quality report.
    video_duration_for_findings = video_duration
    inspect_findings: list[dict[str, Any]] | None
    if "findings" in review:
        inspect_findings = _parse_findings(
            review["findings"], "inspect review findings", video_duration_for_findings
        )
    else:
        inspect_findings = None

    quality_findings: list[dict[str, Any]] = []
    quality_digest: str | None = None
    if quality_report is not None:
        quality_doc, quality_digest = _load_json(quality_report, "quality report")
        if not isinstance(quality_doc, Mapping):
            raise EvalAutoError("quality report must be a JSON object")
        if "sha256" in quality_doc:
            q_sha = _require_sha256(quality_doc["sha256"], "quality report sha256")
            if q_sha != media_sha256:
                raise EvalAutoError("quality report sha256 does not match inspect report")
        for key in ("frames", "width", "height"):
            if key in quality_doc and meta.get(key) is not None and quality_doc[key] != meta[key]:
                raise EvalAutoError(f"quality report {key} disagrees with inspect report")
        if "fps" in quality_doc and meta_fps is not None:
            q_fps = _require_finite(
                quality_doc["fps"], "quality report fps", strictly_positive=True
            )
            if not _close(q_fps, meta_fps, 1e-6):
                raise EvalAutoError("quality report fps disagrees with inspect report")
        if (
            "plan" in quality_doc
            and review.get("plan") is not None
            and quality_doc["plan"] != review.get("plan")
        ):
            raise EvalAutoError("quality report plan disagrees with inspect report")
        if (
            "assets" in quality_doc
            and review.get("assets") is not None
            and quality_doc["assets"] != review.get("assets")
        ):
            raise EvalAutoError("quality report assets disagree with inspect report")
        if "findings" not in quality_doc:
            raise EvalAutoError("quality report findings field is missing")
        quality_findings = _parse_findings(
            quality_doc["findings"], "quality report findings", video_duration_for_findings
        )

    findings_available = inspect_findings is not None or quality_report is not None
    all_findings: list[dict[str, Any]] = []
    seen_findings: set[tuple[str, float, float]] = set()
    for finding in (inspect_findings or []) + quality_findings:
        key = (finding["kind"], float(finding["start"]), float(finding["end"]))
        if key not in seen_findings:
            seen_findings.add(key)
            all_findings.append(finding)
    finding_counts = {kind: 0 for kind in _FINDING_KINDS}
    for finding in all_findings:
        finding_counts[finding["kind"]] += 1

    # Inspect motion and loop evidence.
    motion_present = "motion" in inspect_doc
    if motion_present:
        motion_rows = _parse_motion_rows(
            inspect_doc["motion"], meta_frames, thresholds_map
        )
    else:
        motion_rows = []
        add_unchecked("auto: flash measurement evidence missing")
    flash_count = sum(len(row["flashes"]) for row in motion_rows)
    flash_measured = motion_present and bool(motion_rows)
    loop = _parse_loop(inspect_doc.get("loop"))
    loop_flagged = loop is not None and loop["drop"] > thresholds_map["loop_ssim_drop"]

    # Audio metadata.
    audio = _parse_audio(inspect_doc.get("audio"))
    true_peak_missing = False
    integrated_missing = False
    target_missing = False
    off_target = False
    if audio is None:
        if not has_original_phrase("audio", "no track"):
            add_unchecked("auto: audio track absent")
    else:
        if audio["integrated_lufs"] is None:
            integrated_missing = True
            if not has_original_phrase("loudness", "below"):
                add_unchecked("auto: integrated loudness measurement missing")
        if audio["true_peak_dbtp"] is None and audio["high_peak"] is None:
            true_peak_missing = True
            if not has_original_phrase("true peak"):
                add_unchecked("auto: true peak measurement missing")
        if audio["target_lufs"] is None:
            target_missing = True
            if not has_original_phrase("no target"):
                add_unchecked("auto: loudness target missing")
        if (
            audio["integrated_lufs"] is not None
            and audio["target_lufs"] is not None
        ):
            off_target = (
                abs(audio["integrated_lufs"] - audio["target_lufs"])
                > thresholds_map["tolerance_lu"]
            )
        elif audio["off_target"] is not None:
            off_target = bool(audio["off_target"])

    # Technical hard gates and dimension.
    extra_gates: dict[str, tuple[str, str]] = {}
    tech_blocks: list[str] = []
    if findings_available:
        for kind in ("black", "freeze", "silence"):
            count = finding_counts[kind]
            if count:
                tech_blocks.append(f"{kind} finding count {count}")
                extra_gates[f"technical.{kind}"] = ("fail", f"{kind} findings {count}")
            else:
                extra_gates[f"technical.{kind}"] = ("pass", f"no {kind} findings reported")
    else:
        for kind in ("black", "freeze", "silence"):
            extra_gates[f"technical.{kind}"] = (
                "unmeasured",
                "quality findings are unavailable",
            )

    if flash_measured:
        if flash_count:
            tech_blocks.append(f"flash frames {flash_count}")
            extra_gates["technical.flash"] = ("fail", f"flash frames detected {flash_count}")
        else:
            extra_gates["technical.flash"] = ("pass", "no flash frames detected")
    else:
        extra_gates["technical.flash"] = (
            "unmeasured",
            "motion flash evidence is unavailable",
        )

    if meta_frames is None:
        extra_gates["technical.frame_count"] = ("unmeasured", "frame count metadata missing")
    elif frames is not None and frames != meta_frames:
        tech_blocks.append("frame count mismatch")
        extra_gates["technical.frame_count"] = (
            "fail",
            f"expected {frames} frames but inspect reports {meta_frames}",
        )
    else:
        extra_gates["technical.frame_count"] = (
            "pass",
            f"inspect reports {meta_frames} frames",
        )

    if meta_width is None or meta_height is None:
        extra_gates["technical.resolution"] = ("unmeasured", "resolution metadata missing")
    else:
        resolution_bad = (
            expected_width is not None and expected_width != meta_width
        ) or (expected_height is not None and expected_height != meta_height)
        actual_aspect = meta_width / meta_height
        if (
            expected_aspect_value is not None
            and abs(actual_aspect - expected_aspect_value)
            > aspect_tolerance + 1e-12
        ):
            resolution_bad = True
        if resolution_bad:
            tech_blocks.append("resolution mismatch")
            extra_gates["technical.resolution"] = (
                "fail",
                (
                    f"expected resolution or aspect disagrees with inspect report "
                    f"({meta_width}x{meta_height})"
                    if expected_aspect_value is not None
                    else "expected resolution disagrees with inspect report"
                ),
            )
        else:
            extra_gates["technical.resolution"] = (
                "pass",
                (
                    f"inspect reports {meta_width} by {meta_height} pixels "
                    f"at aspect {actual_aspect:.4f}"
                ),
            )

    if meta_frames is None or meta_fps is None or video_duration is None:
        extra_gates["technical.frame_timing"] = ("unmeasured", "frame timing metadata missing")
    else:
        timing_problems: list[str] = []
        if fps is not None and not _close(fps, meta_fps, 1e-6):
            timing_problems.append("expected frame rate disagrees with inspect report")
        if duration_s is not None and abs(duration_s - video_duration) > VIDEO_DURATION_TOLERANCE_S:
            timing_problems.append("expected duration disagrees with frame count and frame rate")
        if timing_problems:
            tech_blocks.extend(timing_problems)
            extra_gates["technical.frame_timing"] = ("fail", "; ".join(timing_problems))
        else:
            extra_gates["technical.frame_timing"] = (
                "pass",
                f"inspect reports {meta_fps:.6g} fps over {video_duration:.6g} seconds",
            )

    if audio is None:
        extra_gates["technical.audio_peak"] = (
            "unmeasured",
            "no audio track reported",
        )
    elif audio["true_peak_dbtp"] is None and audio["high_peak"] is None:
        extra_gates["technical.audio_peak"] = (
            "unmeasured",
            "true peak measurement is missing",
        )
    else:
        peak_exceeded = audio["high_peak"] is True or (
            audio["true_peak_dbtp"] is not None
            and audio["true_peak_dbtp"] > thresholds_map["max_dbtp"]
        )
        if peak_exceeded:
            tech_blocks.append("true peak exceeds limit")
            extra_gates["technical.audio_peak"] = (
                "fail",
                f"true peak exceeds {thresholds_map['max_dbtp']:.3f} dBTP",
            )
        else:
            extra_gates["technical.audio_peak"] = (
                "pass",
                f"true peak is within {thresholds_map['max_dbtp']:.3f} dBTP",
            )

    technical_ready = core_meta and findings_available and flash_measured
    if tech_blocks:
        technical_score: int | None = 0
        technical_confidence: float | None = 0.95
        technical_reason = "blocking technical conditions: " + "; ".join(tech_blocks)
        render_status = "fail"
        render_detail = "blocking technical condition detected"
    elif not technical_ready:
        technical_score = None
        technical_confidence = None
        missing_parts: list[str] = []
        if not core_meta:
            missing_parts.append("positive decode metadata")
        if not findings_available:
            missing_parts.append("quality findings")
        if not flash_measured:
            missing_parts.append("motion flash measurements")
        technical_reason = "technical evidence incomplete: " + ", ".join(missing_parts)
        add_unchecked("auto: technical evidence incomplete")
        render_status = "unmeasured"
        render_detail = "technical findings or decode metadata are incomplete"
    else:
        technical_score = 4
        technical_confidence = 0.95
        notes: list[str] = ["decode metadata and quality findings pass"]
        if off_target:
            technical_score = 2
            technical_confidence = 0.8
            notes.append("integrated loudness is outside target tolerance")
        if true_peak_missing:
            technical_score = min(technical_score, 3)
            technical_confidence = min(technical_confidence, 0.7)
            notes.append("true peak is unmeasured")
        if integrated_missing:
            notes.append("integrated loudness is unmeasured")
        if target_missing:
            notes.append("loudness target is missing")
        technical_reason = "; ".join(notes)
        render_status = "pass"
        render_detail = "technical findings and metadata checks passed"

    technical_refs: list[dict[str, Any]] = [
        {"sha256": inspect_digest, "note": "inspect take report digest"}
    ]
    if quality_digest is not None:
        technical_refs.append({"sha256": quality_digest, "note": "quality findings report digest"})
    finding_refs: list[dict[str, Any]] = []
    for finding in all_findings:
        if len(finding_refs) >= 32:
            break
        finding_refs.append(
            {
                "time_range": [finding["start"], finding["end"]],
                "note": f"quality finding: {finding['kind']}",
            }
        )
    _append_evidence_refs(technical_refs, finding_refs)
    if audio is not None and video_duration is not None:
        _append_evidence_refs(
            technical_refs,
            [
                {
                    "time_range": [0.0, video_duration],
                    "note": "audio loudness measurement interval",
                }
            ],
        )
    technical_dimension = {
        "score": technical_score,
        "confidence": technical_confidence,
        "evidence_refs": technical_refs,
        "method": "auto",
        "reason": technical_reason,
    }

    # Motion review and spatiotemporal consistency.
    motion_review_digest: str | None = None
    motion_review: dict[str, Any] | None = None
    if motion_report is not None:
        raw_motion_review, motion_review_digest = _load_json(
            motion_report, "motion review report"
        )
        motion_review = _parse_motion_review(raw_motion_review, media_sha256)
        if motion_review["unmeasured_count"]:
            add_unchecked(
                f"auto: motion review unmeasured items {motion_review['unmeasured_count']}"
            )

    measured_motion_rows = [row for row in motion_rows if row["mean_mad"] is not None]
    low_motion_count = sum(
        1
        for row in measured_motion_rows
        if row["mean_mad"] < thresholds_map["low_motion_mad"]
    )
    review_has_evidence = (
        motion_review is not None
        and (motion_review["usage_nonempty"] or motion_review["findings_count"] > 0)
    )
    spatiotemporal_evidence = (
        bool(measured_motion_rows)
        or loop is not None
        or flash_count > 0
        or review_has_evidence
    )
    constant_action_count = (
        motion_review["counts"].get("constant_action", 0) if motion_review else 0
    )
    still_object_count = (
        motion_review["counts"].get("still_mobile_object", 0) if motion_review else 0
    )
    advisory_count = 0
    if motion_review is not None:
        for kind in (
            "unmotivated_hold",
            "every_opportunity",
            "similar_onset",
            "similar_pose_sequence",
        ):
            advisory_count += motion_review["counts"].get(kind, 0)

    temporal_failures: list[str] = []
    spatial_failures: list[str] = []
    if flash_count:
        temporal_failures.append(f"flash frames {flash_count}")
    if loop_flagged:
        temporal_failures.append("loop seam SSIM drop exceeds threshold")
    if constant_action_count:
        temporal_failures.append(f"constant action conflicts {constant_action_count}")
    if still_object_count:
        spatial_failures.append(f"still mobile object conflicts {still_object_count}")

    if not spatiotemporal_evidence:
        spatiotemporal_score: int | None = None
        spatiotemporal_confidence: float | None = None
        temporal_status = "unmeasured"
        spatial_status = "unmeasured"
        temporal_detail = "temporal continuity evidence is incomplete"
        spatial_detail = "spatial continuity evidence is incomplete"
        spatiotemporal_reason = (
            "no measurable shot motion, loop seam, or motion review evidence"
        )
        add_unchecked("auto: spatiotemporal evidence missing")
    elif temporal_failures or spatial_failures:
        spatiotemporal_score = 0
        spatiotemporal_confidence = 0.9
        failure_parts = temporal_failures + spatial_failures
        spatiotemporal_reason = "spatiotemporal blocking conflict: " + "; ".join(
            failure_parts
        )
        temporal_status = "fail" if temporal_failures else "pass"
        spatial_status = "fail" if spatial_failures else "pass"
        temporal_detail = (
            "temporal continuity conflict detected"
            if temporal_failures
            else "no temporal continuity conflict detected"
        )
        spatial_detail = (
            "spatial continuity conflict detected"
            if spatial_failures
            else "no spatial continuity conflict detected"
        )
    else:
        deductions = 0
        if measured_motion_rows and low_motion_count == len(measured_motion_rows):
            deductions += 2
        elif low_motion_count:
            deductions += 1
        deductions += min(2, advisory_count)
        spatiotemporal_score = max(2, 4 - deductions)
        if not measured_motion_rows and motion_review is None:
            spatiotemporal_score = min(spatiotemporal_score, 3)
        spatiotemporal_confidence = 0.85
        if low_motion_count:
            spatiotemporal_confidence = min(spatiotemporal_confidence, 0.75)
        if motion_review is not None and motion_review["unmeasured_count"]:
            spatiotemporal_confidence = min(spatiotemporal_confidence, 0.5)
        loop_text = (
            f"loop seam drop {loop['drop']:.4f}"
            if loop is not None
            else "loop seam not supplied"
        )
        review_text = (
            f"motion review findings {motion_review['findings_count']}, "
            f"unmeasured {motion_review['unmeasured_count']}"
            if motion_review is not None
            else "no motion review report supplied"
        )
        spatiotemporal_reason = (
            f"measured {len(measured_motion_rows)} shot motion rows, "
            f"{low_motion_count} below motion threshold; {loop_text}; {review_text}"
        )
        temporal_status = "pass"
        spatial_status = "pass"
        temporal_detail = "no flash, seam drop, or constant action conflict"
        spatial_detail = "no still mobile object conflict reported"

    if loop is not None:
        extra_gates["spatiotemporal.loop_seam"] = (
            "fail" if loop_flagged else "pass",
            (
                f"loop seam SSIM drop {loop['drop']:.4f} against "
                f"{thresholds_map['loop_ssim_drop']:.4f}"
            ),
        )
    if motion_review is not None:
        if constant_action_count or still_object_count:
            extra_gates["spatiotemporal.motion_review"] = (
                "fail",
                (
                    f"motion review severe conflicts "
                    f"{constant_action_count + still_object_count}"
                ),
            )
        elif motion_review["unmeasured_count"]:
            extra_gates["spatiotemporal.motion_review"] = (
                "unmeasured",
                f"motion review unmeasured items {motion_review['unmeasured_count']}",
            )
        else:
            extra_gates["spatiotemporal.motion_review"] = (
                "pass",
                "motion review conflicts 0 and unmeasured 0",
            )

    spatiotemporal_refs: list[dict[str, Any]] = [
        {"sha256": inspect_digest, "note": "inspect take report digest"}
    ]
    motion_refs: list[dict[str, Any]] = []
    for row in measured_motion_rows:
        if len(motion_refs) >= 64:
            break
        if row["start"] < row["end"]:
            motion_refs.append(
                {
                    "frame_range": [row["start"], row["end"]],
                    "note": "shot motion MAD measurement",
                }
            )
    _append_evidence_refs(spatiotemporal_refs, motion_refs)
    if loop is not None:
        _append_evidence_refs(
            spatiotemporal_refs,
            [{"sha256": inspect_digest, "note": "loop seam SSIM measurement"}],
        )
    if motion_review_digest is not None:
        _append_evidence_refs(
            spatiotemporal_refs,
            [{"sha256": motion_review_digest, "note": "motion review report digest"}],
        )
    if not spatiotemporal_evidence:
        spatiotemporal_refs = [
            {
                "sha256": inspect_digest,
                "note": "inspect report digest; spatiotemporal evidence unavailable",
            }
        ]
    spatiotemporal_dimension = {
        "score": spatiotemporal_score,
        "confidence": spatiotemporal_confidence,
        "evidence_refs": spatiotemporal_refs,
        "method": "auto",
        "reason": spatiotemporal_reason,
    }

    # Aesthetic proxy: text box geometry or subtitle timing only.
    box_summary = _summarize_text_boxes(
        inspect_doc.get("text"),
        frames=meta_frames,
        fps=meta_fps,
        width=meta_width,
        height=meta_height,
        thresholds=thresholds_map,
        threshold_overrides=thresholds,
    )
    subtitle_cues, subtitle_digest = _parse_subtitles(subtitles, video_duration)
    box_total = box_summary["total"]
    safe_ratio = box_summary["safe"] / box_total if box_total else 0.0

    aesthetic_refs: list[dict[str, Any]] = [
        {"sha256": inspect_digest, "note": "inspect take report digest"}
    ]
    if box_total:
        _append_evidence_refs(aesthetic_refs, box_summary["refs"])
        overflow_count = box_summary["overflow"]
        unsafe_count = box_summary["unsafe"]
        short_boxes = box_summary["short"]
        geometry_fail = overflow_count > 0 or safe_ratio < 0.5
        if overflow_count > 0 or safe_ratio < 0.5:
            aesthetic_score = 1
            geometry_detail = (
                f"{overflow_count} overflow and {unsafe_count} unsafe among "
                f"{box_total} text boxes"
            )
            extra_gates["aesthetic.text_geometry"] = ("fail", geometry_detail)
        else:
            extra_gates["aesthetic.text_geometry"] = (
                "pass",
                (
                    f"{overflow_count} overflow and {unsafe_count} unsafe among "
                    f"{box_total} text boxes"
                ),
            )
            if safe_ratio >= 1.0 and short_boxes == 0:
                aesthetic_score = 3
            else:
                aesthetic_score = 2
        aesthetic_confidence: float | None = 0.15
        aesthetic_reason = (
            f"low-confidence text geometry proxy: {box_total} boxes, "
            f"{box_summary['safe']} within safe margin, {overflow_count} overflow, "
            f"{short_boxes} shorter than minimum duration"
        )
        del geometry_fail
    elif subtitle_cues:
        short_cues = sum(
            1
            for start, end in subtitle_cues
            if end - start < thresholds_map["min_text_seconds"]
        )
        aesthetic_score = 3 if short_cues == 0 else 2
        aesthetic_confidence = 0.1
        aesthetic_reason = (
            f"low-confidence subtitle timing proxy: {len(subtitle_cues)} cues, "
            f"{short_cues} shorter than minimum duration; visual glyph geometry unavailable"
        )
        subtitle_refs: list[dict[str, Any]] = []
        if subtitle_digest is not None:
            subtitle_refs.append(
                {"sha256": subtitle_digest, "note": "subtitle schedule digest"}
            )
        cue_refs = [
            {"time_range": [start, end], "note": "subtitle timing record"}
            for start, end in subtitle_cues[:64]
        ]
        _append_evidence_refs(aesthetic_refs, subtitle_refs + cue_refs)
    else:
        aesthetic_score = None
        aesthetic_confidence = None
        aesthetic_reason = (
            "no text box geometry or subtitle timing proxy is available"
        )
        aesthetic_refs = [
            {
                "sha256": inspect_digest,
                "note": "inspect report digest; aesthetic proxy unavailable",
            }
        ]
        add_unchecked("auto: aesthetic proxy evidence missing")
    aesthetic_dimension = {
        "score": aesthetic_score,
        "confidence": aesthetic_confidence,
        "evidence_refs": aesthetic_refs,
        "method": "auto",
        "reason": aesthetic_reason,
    }

    # Av sync from duration comparison plus optional cut/beat alignment.
    rhythm, rhythm_digest = _parse_rhythm(rhythm_report)
    cut_times, cuts_digest = _parse_cuts(cuts, video_duration)
    rhythm_duration = rhythm["duration_s"] if rhythm is not None else None
    if (
        audio_duration_s is not None
        and rhythm_duration is not None
        and abs(audio_duration_s - rhythm_duration) > duration_tolerance_s
    ):
        raise EvalAutoError("audio_duration_s conflicts with rhythm report duration")
    audio_duration = rhythm_duration if rhythm_duration is not None else audio_duration_s

    rhythm_grid = (
        rhythm is not None and bool(rhythm["beats_s"]) and rhythm["bpm"] is not None
    )
    duration_error: float | None = None
    duration_exceeds = False
    if audio_duration is not None and video_duration is not None:
        duration_error = abs(audio_duration - video_duration)
        duration_exceeds = duration_error > duration_tolerance_s

    cut_max_error: float | None = None
    cut_alignment_exceeds = False
    cut_alignment_measured = False
    if cut_times is not None:
        if rhythm_grid and rhythm is not None:
            distances = _nearest_beat_distances(cut_times, rhythm["beats_s"])
            cut_max_error = max(distances)
            cut_alignment_exceeds = cut_max_error > beat_tolerance_s
            cut_alignment_measured = True
            extra_gates["av_sync.cut_beat_alignment"] = (
                "fail" if cut_alignment_exceeds else "pass",
                (
                    f"maximum cut to nearest beat distance {cut_max_error:.4f}s "
                    f"against {beat_tolerance_s:.4f}s"
                ),
            )
        else:
            extra_gates["av_sync.cut_beat_alignment"] = (
                "unmeasured",
                "cut alignment requires a measured rhythm beat grid",
            )

    if rhythm is None:
        add_unchecked("auto: rhythm evidence missing")
    elif not rhythm_grid:
        add_unchecked("auto: rhythm beat grid missing")
    if cut_times is not None and not rhythm_grid:
        add_unchecked("auto: cut beat alignment unmeasured")

    av_sync_failure = duration_exceeds or cut_alignment_exceeds
    if av_sync_failure:
        av_sync_score: int | None = 0
        av_sync_confidence: float | None = 0.95
        alignment_detail_parts: list[str] = []
        if duration_exceeds and audio_duration is not None and video_duration is not None:
            alignment_detail_parts.append(
                f"audio duration {audio_duration:.3f}s differs from video "
                f"{video_duration:.3f}s by {abs(audio_duration - video_duration):.3f}s"
            )
        if cut_alignment_exceeds and cut_max_error is not None:
            alignment_detail_parts.append(
                f"maximum cut beat distance {cut_max_error:.4f}s exceeds "
                f"{beat_tolerance_s:.4f}s"
            )
        av_sync_reason = "blocking alignment failure: " + "; ".join(
            alignment_detail_parts
        )
        av_sync_gate = ("fail", "audio duration or cut beat alignment exceeds tolerance")
    elif rhythm_grid and video_duration is not None and rhythm is not None:
        assert audio_duration is not None
        duration_half = duration_error is not None and duration_error <= duration_tolerance_s / 2
        if cut_alignment_measured and cut_max_error is not None:
            av_sync_score = (
                4
                if cut_max_error <= beat_tolerance_s / 2 and duration_half
                else 3
            )
            av_sync_confidence = 0.85
            av_sync_reason = (
                f"audio duration {audio_duration:.3f}s and video duration "
                f"{video_duration:.3f}s are within {duration_tolerance_s:.3f}s; "
                f"{len(cut_times)} cuts align to rhythm at {rhythm['bpm']:.3f} BPM "
                f"with maximum error {cut_max_error:.4f}s"
            )
            av_sync_gate = ("pass", "audio duration and cut beat alignment are within tolerance")
        else:
            av_sync_score = (
                4
                if rhythm["confidence"] >= 0.8 and duration_half
                else 3
            )
            av_sync_confidence = 0.75
            av_sync_reason = (
                f"audio duration {audio_duration:.3f}s and video duration "
                f"{video_duration:.3f}s are within {duration_tolerance_s:.3f}s; "
                f"rhythm grid at {rhythm['bpm']:.3f} BPM with confidence "
                f"{rhythm['confidence']:.3f}; no cut schedule supplied"
            )
            av_sync_gate = ("pass", "audio duration and rhythm grid are within tolerance")
    else:
        av_sync_score = None
        av_sync_confidence = None
        av_sync_gate = ("unmeasured", "rhythm timing evidence is incomplete")
        if video_duration is None:
            av_sync_reason = "video duration is unavailable"
            add_unchecked("auto: video duration evidence missing")
        else:
            av_sync_reason = (
                "a rhythm beat grid is required to measure audio video synchronization"
            )

    av_sync_refs: list[dict[str, Any]] = [
        {"sha256": inspect_digest, "note": "inspect take report digest"}
    ]
    if rhythm_digest is not None:
        av_sync_refs.append({"sha256": rhythm_digest, "note": "rhythm report digest"})
    if cuts_digest is not None:
        av_sync_refs.append({"sha256": cuts_digest, "note": "cut schedule digest"})
    if video_duration is not None:
        _append_evidence_refs(
            av_sync_refs,
            [
                {
                    "time_range": [0.0, video_duration],
                    "note": "audio video duration comparison interval",
                }
            ],
        )
    av_sync_dimension = {
        "score": av_sync_score,
        "confidence": av_sync_confidence,
        "evidence_refs": av_sync_refs,
        "method": "auto",
        "reason": av_sync_reason,
    }

    # Narrative requires external semantic evidence; it is never invented.
    semantic = _parse_semantic_review(semantic_review, media_sha256)
    if semantic is None:
        narrative_score: int | None = None
        narrative_confidence: float | None = None
        narrative_refs: list[dict[str, Any]] = [
            {
                "sha256": inspect_digest,
                "note": "inspect report digest; narrative semantic evidence unavailable",
            }
        ]
        narrative_reason = "narrative semantic evidence was not supplied"
        narrative_method = "auto"
        external_independent = False
        add_unchecked("auto: narrative semantic evidence missing")
    elif not semantic["measured"]:
        narrative_score = None
        narrative_confidence = None
        narrative_refs = [
            {"sha256": semantic["digest"], "note": semantic["digest_note"]}
        ]
        narrative_reason = "external review narrative dimension is unmeasured"
        narrative_method = "auto"
        external_independent = bool(semantic["independent"])
        add_unchecked("auto: narrative semantic evidence unmeasured")
    else:
        narrative_score = int(semantic["score"])
        narrative_confidence = float(semantic["confidence"])
        narrative_refs = list(semantic["evidence_refs"])
        if len(narrative_refs) < 128:
            _append_evidence_refs(
                narrative_refs,
                [{"sha256": semantic["digest"], "note": semantic["digest_note"]}],
            )
        narrative_reason = "external narrative evidence: " + semantic["reason"]
        narrative_method = "auto"
        external_independent = bool(semantic["independent"])
        if narrative_score <= 1:
            extra_gates["narrative.semantic_floor"] = (
                "fail",
                "external narrative score is at or below the severe threshold",
            )
        else:
            extra_gates["narrative.semantic_floor"] = (
                "pass",
                f"external narrative score {narrative_score}",
            )

    if independent is True and not external_independent:
        raise EvalAutoError(
            "independent=True requires caller-supplied independent narrative evidence"
        )
    is_independent = (
        bool(external_independent) if independent is None else bool(independent)
    )
    if not external_independent:
        is_independent = False

    narrative_dimension = {
        "score": narrative_score,
        "confidence": narrative_confidence,
        "evidence_refs": narrative_refs,
        "method": narrative_method,
        "reason": narrative_reason,
    }

    dimensions = {
        "aesthetic": aesthetic_dimension,
        "narrative": narrative_dimension,
        "spatiotemporal_consistency": spatiotemporal_dimension,
        "av_sync": av_sync_dimension,
        "technical_hard": technical_dimension,
    }

    required_statuses: dict[str, tuple[str, str]] = {
        "technical.render_integrity": (render_status, render_detail),
        "technical.media_decode": (
            ("pass", "positive frame count, frame rate, and dimensions reported")
            if core_meta
            else ("unmeasured", "decode metadata is incomplete")
        ),
        "av_sync.blocking_alignment": av_sync_gate,
        "spatiotemporal.temporal_continuity": (temporal_status, temporal_detail),
        "spatiotemporal.spatial_continuity": (spatial_status, spatial_detail),
    }

    gate_items: list[dict[str, Any]] = []
    for gate_id, gate_dimension in eval_schema.REQUIRED_GATES:
        status, detail = required_statuses[gate_id]
        gate_items.append(
            {
                "id": gate_id,
                "dimension": gate_dimension,
                "status": status,
                "blocking": True,
                "detail": detail,
            }
        )
    for gate_id in sorted(extra_gates):
        status, detail = extra_gates[gate_id]
        gate_items.append(
            {
                "id": gate_id,
                "dimension": _extra_gate_dimension(gate_id),
                "status": status,
                "blocking": True,
                "detail": detail,
            }
        )
    hard_gates = {"status": "unmeasured", "items": gate_items}

    measured_confidences = [
        float(row["confidence"])
        for row in dimensions.values()
        if row["score"] is not None and row["confidence"] is not None
    ]
    overall_confidence = (
        round(min(measured_confidences), 4)
        if len(measured_confidences) == len(eval_schema.DIMENSIONS)
        else None
    )
    if blind_id is None:
        blind_id = _derive_blind_id(media_sha256, fingerprint)
    elif type(blind_id) is not str:
        raise EvalAutoError("blind_id must be a string")

    try:
        receipt = eval_schema.make_eval_receipt(
            blind_id=blind_id,
            fingerprint=fingerprint,
            media_sha256=media_sha256,
            evaluator_id=evaluator_id,
            dimensions=dimensions,
            hard_gates=hard_gates,
            unchecked=unchecked,
            verdict=None,
            confidence=overall_confidence,
            mode=mode,
            is_independent=is_independent,
            created_at=created_at,
        )
    except (EvalSchemaError, ValueError) as exc:
        raise EvalAutoError(f"generated receipt failed schema validation: {exc}") from exc

    if forbidden_tuple:
        validation = eval_schema.validate_eval_schema(
            receipt, forbidden_terms=forbidden_tuple
        )
        if not validation["ok"]:
            raise EvalAutoError(
                "generated receipt failed forbidden-term validation: "
                + "; ".join(validation["errors"])
            )
    return receipt


def dumps_receipt(receipt: Mapping[str, Any]) -> str:
    """Serialize a receipt deterministically without NaN or Infinity."""
    return json.dumps(
        receipt,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    )


def _parse_threshold_arg(raw: str) -> tuple[str, float]:
    if "=" not in raw:
        raise EvalAutoError("threshold override must use key=value")
    key, raw_value = raw.split("=", 1)
    key = key.strip()
    if key not in _THRESHOLD_KEYS:
        raise EvalAutoError(f"threshold override {key!r} is not recognised")
    try:
        value = float(raw_value)
    except ValueError as exc:
        raise EvalAutoError(f"threshold {key} value is not a number") from exc
    return key, _require_finite(value, f"threshold {key}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -B -m avs.eval_auto",
        description=(
            "Build an avs.eval_receipt.v1 from local deterministic evidence "
            "without network, model, or render calls."
        ),
    )
    parser.add_argument("inspect_report", help="local inspect_take report.json")
    parser.add_argument("--quality-report", help="optional quality.review JSON")
    parser.add_argument("--motion-report", help="optional motion_review JSON")
    parser.add_argument("--rhythm-report", help="optional rhythm.json")
    parser.add_argument("--cuts", help="optional strict cut schedule JSON")
    parser.add_argument("--subtitles", help="optional strict subtitle schedule JSON")
    parser.add_argument(
        "--semantic-review",
        help="optional narrative semantic evidence or independent eval receipt JSON",
    )
    parser.add_argument("--fps", type=float)
    parser.add_argument("--frames", type=int)
    parser.add_argument("--duration", type=float, dest="duration_s")
    parser.add_argument("--expected-width", type=int)
    parser.add_argument("--expected-height", type=int)
    parser.add_argument(
        "--expected-aspect",
        help="expected display aspect ratio, for example 16:9 or 1.7778",
    )
    parser.add_argument(
        "--aspect-tolerance",
        type=float,
        default=DEFAULT_ASPECT_TOLERANCE,
    )
    parser.add_argument("--audio-duration", type=float, dest="audio_duration_s")
    parser.add_argument("--blind-id")
    parser.add_argument("--fingerprint")
    parser.add_argument("--media-sha256")
    parser.add_argument("--evaluator-id", default=DEFAULT_EVALUATOR_ID)
    parser.add_argument(
        "--independent",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="require or suppress independence; true requires independent evidence",
    )
    parser.add_argument("--mode", default="blind")
    parser.add_argument("--created-at", default=DEFAULT_CREATED_AT)
    parser.add_argument(
        "--threshold",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="override a threshold value",
    )
    parser.add_argument(
        "--duration-tolerance",
        type=float,
        default=DEFAULT_DURATION_TOLERANCE_S,
    )
    parser.add_argument("--beat-tolerance", type=float, default=DEFAULT_BEAT_TOLERANCE_S)
    parser.add_argument("--forbidden-term", action="append", default=[])
    parser.add_argument("--output", help="create this new JSON file; never overwrites")
    args = parser.parse_args(argv)

    try:
        threshold_overrides: dict[str, float] = {}
        for raw in args.threshold:
            key, value = _parse_threshold_arg(raw)
            if key in threshold_overrides:
                raise EvalAutoError(f"threshold {key} was provided more than once")
            threshold_overrides[key] = value

        receipt = build_receipt(
            args.inspect_report,
            quality_report=args.quality_report,
            motion_report=args.motion_report,
            rhythm_report=args.rhythm_report,
            cuts=args.cuts,
            subtitles=args.subtitles,
            semantic_review=args.semantic_review,
            fps=args.fps,
            frames=args.frames,
            duration_s=args.duration_s,
            expected_width=args.expected_width,
            expected_height=args.expected_height,
            expected_aspect=args.expected_aspect,
            aspect_tolerance=args.aspect_tolerance,
            audio_duration_s=args.audio_duration_s,
            blind_id=args.blind_id,
            fingerprint=args.fingerprint,
            media_sha256=args.media_sha256,
            evaluator_id=args.evaluator_id,
            independent=args.independent,
            mode=args.mode,
            created_at=args.created_at,
            thresholds=threshold_overrides or None,
            duration_tolerance_s=args.duration_tolerance,
            beat_tolerance_s=args.beat_tolerance,
            forbidden_terms=args.forbidden_term,
        )
        payload = dumps_receipt(receipt) + "\n"
        if args.output:
            output_path = Path(args.output)
            if output_path.is_symlink():
                raise EvalAutoError("output must not be a symlink")
            try:
                with output_path.open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write(payload)
            except FileExistsError as exc:
                raise EvalAutoError("output already exists and will not be overwritten") from exc
            except OSError as exc:
                raise EvalAutoError(f"output cannot be written: {exc}") from exc
        else:
            sys.stdout.write(payload)
        return 0
    except (EvalAutoError, EvalSchemaError, OSError, TypeError, ValueError) as exc:
        error = json.dumps(
            {"ok": False, "errors": [str(exc)]},
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
        )
        print(error, file=sys.stderr)
        return 1


__all__ = [
    "DEFAULT_ASPECT_TOLERANCE",
    "DEFAULT_BEAT_TOLERANCE_S",
    "DEFAULT_CREATED_AT",
    "DEFAULT_DURATION_TOLERANCE_S",
    "DEFAULT_EVALUATOR_ID",
    "DEFAULT_THRESHOLDS",
    "EvalAutoError",
    "build_receipt",
    "dumps_receipt",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
