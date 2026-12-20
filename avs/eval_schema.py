"""Independent five-dimension evaluation receipt contract (`avs.eval_receipt.v1`).

The receipt is intentionally separate from the generation-side
`inspect_take` / `editorial` / `quality` contracts.  It is a strict,
standard-library-only data contract:

- five fixed dimensions, in fixed order:
  aesthetic, narrative, spatiotemporal_consistency, av_sync, technical_hard;
- per-dimension score (int 0..4 or null), confidence (0..1 or null when
  unmeasured), non-empty evidence references, method, and reason;
- explicit hard-gate details with a derived aggregate status;
- explicit unchecked items, an independent-review flag, and a verdict that
  cannot hide a failed or unmeasured hard gate behind high average scores.

All JSON entry points reject duplicate keys, NaN/Infinity, invalid UTF-8,
oversized input, and path-like strings that could leak local filesystem
locations.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "avs.eval_receipt.v1"
RUBRIC_VERSION = "avs.eval_rubric.v1"

DIMENSIONS: tuple[str, ...] = (
    "aesthetic",
    "narrative",
    "spatiotemporal_consistency",
    "av_sync",
    "technical_hard",
)
REQUIRED_DIMENSIONS = DIMENSIONS

METHODS: frozenset[str] = frozenset({"auto", "human", "hybrid"})
MODES: frozenset[str] = frozenset({"blind", "paired", "human"})
VERDICTS: frozenset[str] = frozenset({"pass", "replace", "hold"})
GATE_STATUSES: frozenset[str] = frozenset({"pass", "fail", "unmeasured"})

# Required gate IDs make "required" explicit and prevent a receipt from
# passing by omitting every gate.
REQUIRED_GATES: tuple[tuple[str, str], ...] = (
    ("technical.render_integrity", "technical_hard"),
    ("technical.media_decode", "technical_hard"),
    ("av_sync.blocking_alignment", "av_sync"),
    ("spatiotemporal.temporal_continuity", "spatiotemporal_consistency"),
    ("spatiotemporal.spatial_continuity", "spatiotemporal_consistency"),
)
REQUIRED_GATE_IDS: frozenset[str] = frozenset(gate_id for gate_id, _ in REQUIRED_GATES)
REQUIRED_GATE_DIMENSIONS: dict[str, str] = dict(REQUIRED_GATES)

TOP_FIELDS: frozenset[str] = frozenset(
    {
        "schema_version",
        "blind_id",
        "fingerprint",
        "media_sha256",
        "evaluator_id",
        "is_independent",
        "mode",
        "dimensions",
        "hard_gates",
        "unchecked",
        "verdict",
        "confidence",
        "created_at",
        "rubric_version",
    }
)
DIMENSION_FIELDS: frozenset[str] = frozenset(
    {"score", "confidence", "evidence_refs", "method", "reason"}
)
EVIDENCE_FIELDS: frozenset[str] = frozenset({"frame_range", "time_range", "sha256"})
EVIDENCE_OPTIONAL_FIELDS: frozenset[str] = frozenset({"note"})
HARD_GATE_FIELDS: frozenset[str] = frozenset({"status", "items"})
GATE_ITEM_FIELDS: frozenset[str] = frozenset(
    {"id", "dimension", "status", "blocking", "detail"}
)

MAX_JSON_BYTES = 1024 * 1024
SEVERE_SPATIOTEMPORAL_SCORE = 1
SEVERE_AV_SYNC_SCORE = 1
SEVERE_TECHNICAL_HARD_SCORE = 1
SEVERE_DIMENSION_SCORES: dict[str, int] = {
    "spatiotemporal_consistency": SEVERE_SPATIOTEMPORAL_SCORE,
    "av_sync": SEVERE_AV_SYNC_SCORE,
    "technical_hard": SEVERE_TECHNICAL_HARD_SCORE,
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_GATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_RUBRIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_ABS_WIN_RE = re.compile(r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/]")
_DRIVE_RELATIVE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Z]:[A-Za-z0-9._~$-]"
)
_UNC_RE = re.compile(r"\\\\[^\\\s]+\\")
_POSIX_ABS_RE = re.compile(
    r"(?<![A-Za-z0-9._-])/(?=[A-Za-z0-9._~-])"
)
_URI_RE = re.compile(r"(?i)\b(?:file|https?|ftp)://")
_TILDE_RE = re.compile(r"(?<![A-Za-z0-9])~(?:[A-Za-z0-9._-]*[\\/]|$)")
_GENERATOR_MARKER_RE = re.compile(
    r"(?i)\b(?:generator(?:_id|_name)?|model(?:_id|_name)?|component_id|"
    r"candidate_sources?|original_media_path|request_path|source_path)\b\s*[:=]"
)
_GENERATED_BY_RE = re.compile(r"(?i)\bgenerated\s+by\b")


class EvalSchemaError(ValueError):
    """Raised when a strict JSON source or schema operation cannot proceed."""


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise EvalSchemaError(f"duplicate key: {key!r}")
        obj[key] = value
    return obj


def _reject_constant(token: str) -> Any:
    raise EvalSchemaError(f"non-finite JSON constant: {token}")


def _strict_parse_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise EvalSchemaError(f"non-finite JSON number: {token}")
    return value


def loads_eval_json(raw: str | bytes | bytearray, *, max_bytes: int | None = MAX_JSON_BYTES) -> Any:
    """Strictly parse JSON, rejecting duplicate keys, non-finite numbers and invalid UTF-8."""
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes <= 0):
        raise ValueError("max_bytes must be a positive integer")
    if isinstance(raw, (bytes, bytearray)):
        if max_bytes is not None and len(raw) > max_bytes:
            raise EvalSchemaError(f"JSON input exceeds {max_bytes} bytes")
        try:
            text = bytes(raw).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise EvalSchemaError(f"invalid UTF-8 JSON input: {exc}") from exc
    elif isinstance(raw, str):
        if max_bytes is not None and len(raw.encode("utf-8")) > max_bytes:
            raise EvalSchemaError(f"JSON input exceeds {max_bytes} bytes")
        text = raw.removeprefix("\ufeff")
    else:
        raise TypeError("JSON input must be str or bytes")
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
            parse_float=_strict_parse_float,
        )
    except EvalSchemaError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        raise EvalSchemaError(f"invalid JSON: {exc}") from exc


def load_eval_receipt(
    path: str | Path,
    *,
    validate: bool = True,
    forbidden_terms: Iterable[str] = (),
) -> dict[str, Any]:
    """Read a receipt with strict JSON parsing, optionally validating it."""
    file_path = Path(path)
    if file_path.is_symlink():
        raise EvalSchemaError("receipt path must not be a symlink")
    with file_path.open("rb") as stream:
        data = stream.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        raise EvalSchemaError(f"JSON file exceeds {MAX_JSON_BYTES} bytes")
    doc = loads_eval_json(data, max_bytes=MAX_JSON_BYTES)
    if type(doc) is not dict:
        raise EvalSchemaError("receipt must be a JSON object")
    if validate:
        result = validate_eval_schema(doc, forbidden_terms=forbidden_terms)
        if not result["ok"]:
            raise EvalSchemaError("invalid receipt: " + "; ".join(result["errors"]))
    return doc


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_timestamp(value: datetime) -> str:
    """Format a timezone-aware datetime as UTC ISO-8601 with milliseconds."""
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_timestamp(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp with an explicit timezone; return None if invalid."""
    if type(value) is not str or not value or ("T" not in value and " " not in value):
        return None
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _is_nonempty_text(value: Any) -> bool:
    return type(value) is str and bool(value.strip()) and "\x00" not in value


def _is_finite_number(value: Any) -> bool:
    if type(value) is int:
        return True
    if type(value) is float:
        return math.isfinite(value)
    return False


def _is_sha256(value: Any) -> bool:
    return type(value) is str and _SHA256_RE.fullmatch(value) is not None


def _iter_strings(value: Any, where: str = "$") -> Iterable[tuple[str, str]]:
    if type(value) is str:
        yield where, value
    elif type(value) is list:
        for index, item in enumerate(value):
            yield from _iter_strings(item, f"{where}[{index}]")
    elif type(value) is dict:
        for key, item in value.items():
            if type(key) is str:
                yield f"{where}.{key}", key
            yield from _iter_strings(item, f"{where}.{key}")


def _iter_nonfinite_numbers(value: Any, where: str = "$") -> Iterable[str]:
    if type(value) is float and not math.isfinite(value):
        yield where
    elif type(value) is list:
        for index, item in enumerate(value):
            yield from _iter_nonfinite_numbers(item, f"{where}[{index}]")
    elif type(value) is dict:
        for key, item in value.items():
            yield from _iter_nonfinite_numbers(item, f"{where}.{key}")


def _append_unique(errors: list[str], message: str) -> None:
    if message not in errors:
        errors.append(message)


def _path_leak_reason(text: str) -> str | None:
    if "\x00" in text:
        return "NUL character"
    if _UNC_RE.search(text):
        return "UNC path"
    if _ABS_WIN_RE.search(text):
        return "absolute Windows path"
    if _DRIVE_RELATIVE_RE.search(text):
        return "drive-relative Windows path"
    if _URI_RE.search(text):
        return "URI path"
    if _TILDE_RE.search(text):
        return "home-relative path"
    if "\\" in text:
        return "backslash local path"
    if "/" in text:
        parts = text.split("/")
        if any(part == ".." for part in parts):
            return "path traversal"
    if _POSIX_ABS_RE.search(text) or text.startswith("/"):
        return "absolute POSIX path"
    if "/" in text:
        parts = text.split("/")
        if any(part in ("", ".") for part in parts):
            return "illegal path segment"
    if _GENERATOR_MARKER_RE.search(text):
        return "generator/model identifier marker"
    if _GENERATED_BY_RE.search(text):
        return "generator attribution"
    return None


def _forbidden_hits(text: str, forbidden_terms: Iterable[str]) -> list[str]:
    lowered = text.casefold()
    hits: list[str] = []
    for raw_term in forbidden_terms:
        if not _is_nonempty_text(raw_term):
            continue
        term = raw_term.strip().casefold()
        if len(term) >= 6:
            if term in lowered:
                hits.append(raw_term.strip())
        elif re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", lowered):
            hits.append(raw_term.strip())
    return hits


def _scan_leaks(
    doc: Any,
    errors: list[str],
    *,
    forbidden_terms: Iterable[str] = (),
) -> None:
    terms = [term for term in forbidden_terms if _is_nonempty_text(term)]
    for where, text in _iter_strings(doc):
        reason = _path_leak_reason(text)
        if reason is not None:
            errors.append(f"{where}: {reason} is not allowed")
        for hit in _forbidden_hits(text, terms):
            errors.append(f"{where}: contains forbidden term {hit!r}")


def _validate_nested_unknown_keys(doc: Any, errors: list[str]) -> None:
    """Recursively reject unknown keys in every known nested schema object."""
    if type(doc) is not dict:
        return
    dimensions = doc.get("dimensions")
    if type(dimensions) is dict:
        for name, row in dimensions.items():
            if type(row) is not dict:
                continue
            row_where = f"dimensions.{name}"
            row_unknown = sorted(
                key for key in row if type(key) is str and key not in DIMENSION_FIELDS
            )
            if row_unknown:
                _append_unique(errors, f"{row_where}: unknown fields {row_unknown}")
            refs = row.get("evidence_refs")
            if type(refs) is list:
                for index, ref in enumerate(refs):
                    if type(ref) is not dict:
                        continue
                    ref_where = f"{row_where}.evidence_refs[{index}]"
                    ref_unknown = sorted(
                        key
                        for key in ref
                        if type(key) is str
                        and key not in (EVIDENCE_FIELDS | EVIDENCE_OPTIONAL_FIELDS)
                    )
                    if ref_unknown:
                        _append_unique(
                            errors, f"{ref_where}: unknown keys {ref_unknown}"
                        )
                    for range_key in ("frame_range", "time_range"):
                        range_value = ref.get(range_key)
                        if type(range_value) is dict:
                            range_unknown = sorted(
                                key
                                for key in range_value
                                if type(key) is str and key not in {"start", "end"}
                            )
                            if range_unknown:
                                _append_unique(
                                    errors,
                                    f"{ref_where}.{range_key}: unknown fields {range_unknown}",
                                )
    hard_gates = doc.get("hard_gates")
    if type(hard_gates) is dict:
        hg_unknown = sorted(
            key
            for key in hard_gates
            if type(key) is str and key not in HARD_GATE_FIELDS
        )
        if hg_unknown:
            _append_unique(errors, f"hard_gates: unknown fields {hg_unknown}")
        items = hard_gates.get("items")
        if type(items) is list:
            for index, item in enumerate(items):
                if type(item) is not dict:
                    continue
                item_where = f"hard_gates.items[{index}]"
                item_unknown = sorted(
                    key
                    for key in item
                    if type(key) is str and key not in GATE_ITEM_FIELDS
                )
                if item_unknown:
                    _append_unique(errors, f"{item_where}: unknown fields {item_unknown}")


def required_gate_items(status: str = "pass", *, detail: str | None = None) -> list[dict[str, Any]]:
    """Return a fresh list of the required hard-gate item records."""
    if status not in GATE_STATUSES:
        raise ValueError(f"invalid gate status: {status!r}")
    items: list[dict[str, Any]] = []
    for gate_id, dimension in REQUIRED_GATES:
        items.append(
            {
                "id": gate_id,
                "dimension": dimension,
                "status": status,
                "blocking": True,
                "detail": detail or f"{gate_id} {status}",
            }
        )
    return items


def default_hard_gates(status: str = "pass", *, detail: str | None = None) -> dict[str, Any]:
    """Return a valid hard-gates object with all required gates populated."""
    if status not in GATE_STATUSES:
        raise ValueError(f"invalid gate status: {status!r}")
    return {"status": status, "items": required_gate_items(status, detail=detail)}


def _validate_range(
    value: Any,
    where: str,
    errors: list[str],
    *,
    integer: bool,
) -> None:
    if type(value) is list and len(value) == 2:
        start, end = value
    elif type(value) is dict and set(value) == {"start", "end"}:
        start, end = value["start"], value["end"]
    else:
        errors.append(f"{where}: expected [start, end] or {{start, end}}")
        return
    valid_number = (lambda item: type(item) is int) if integer else _is_finite_number
    if not valid_number(start) or not valid_number(end):
        expected = "integers" if integer else "finite numbers"
        errors.append(f"{where}: start and end must be {expected}")
        return
    if start < 0 or end <= start:
        errors.append(f"{where}: requires 0 <= start < end")


def _validate_evidence_refs(value: Any, where: str, errors: list[str]) -> None:
    if type(value) is not list:
        errors.append(f"{where}: expected a non-empty list")
        return
    if not value:
        errors.append(f"{where}: evidence must not be empty")
        return
    if len(value) > 128:
        errors.append(f"{where}: too many evidence references")
        return
    for index, item in enumerate(value):
        item_where = f"{where}[{index}]"
        if type(item) is not dict:
            errors.append(f"{item_where}: expected an object")
            continue
        keys = set(item)
        unknown = sorted(k for k in keys if k not in EVIDENCE_FIELDS | EVIDENCE_OPTIONAL_FIELDS)
        if unknown:
            errors.append(f"{item_where}: unknown keys {unknown}")
        if not (keys & EVIDENCE_FIELDS):
            errors.append(
                f"{item_where}: must contain frame_range, time_range, or sha256"
            )
        if "frame_range" in item:
            _validate_range(item["frame_range"], f"{item_where}.frame_range", errors, integer=True)
        if "time_range" in item:
            _validate_range(item["time_range"], f"{item_where}.time_range", errors, integer=False)
        if "sha256" in item and not _is_sha256(item["sha256"]):
            errors.append(f"{item_where}.sha256: expected 64 lowercase hex characters")
        if "note" in item and not _is_nonempty_text(item["note"]):
            errors.append(f"{item_where}.note: expected a non-empty string")


def _validate_dimensions(value: Any, errors: list[str]) -> dict[str, dict[str, Any]]:
    parsed: dict[str, dict[str, Any]] = {}
    if type(value) is not dict:
        errors.append("dimensions: expected an object")
        return parsed
    keys = set(value)
    missing = [name for name in DIMENSIONS if name not in keys]
    unknown = sorted(k for k in keys - set(DIMENSIONS) if type(k) is str)
    if missing:
        errors.append(f"dimensions: missing required dimensions {missing}")
    if unknown:
        errors.append(f"dimensions: unknown dimensions {unknown}")
    for name in DIMENSIONS:
        if name not in value:
            continue
        row = value[name]
        where = f"dimensions.{name}"
        if type(row) is not dict:
            errors.append(f"{where}: expected an object")
            continue
        row_keys = set(row)
        row_missing = sorted(DIMENSION_FIELDS - row_keys)
        row_unknown = sorted(k for k in row_keys - DIMENSION_FIELDS if type(k) is str)
        if row_missing:
            errors.append(f"{where}: missing required fields {row_missing}")
        if row_unknown:
            errors.append(f"{where}: unknown fields {row_unknown}")

        score = row.get("score")
        if (
            "score" in row
            and score is not None
            and (type(score) is not int or not 0 <= score <= 4)
        ):
            errors.append(f"{where}.score: expected an integer 0..4 or null")
        confidence = row.get("confidence")
        if "confidence" in row:
            if score is None:
                if confidence is not None:
                    errors.append(f"{where}.confidence: must be null when score is null")
            elif not _is_finite_number(confidence) or not 0 <= confidence <= 1:
                errors.append(f"{where}.confidence: expected a finite number 0..1")
        if "evidence_refs" in row:
            _validate_evidence_refs(row["evidence_refs"], f"{where}.evidence_refs", errors)
        if "method" in row and (
            type(row["method"]) is not str or row["method"] not in METHODS
        ):
            errors.append(f"{where}.method: expected one of {sorted(METHODS)}")
        if "reason" in row and not _is_nonempty_text(row["reason"]):
            errors.append(f"{where}.reason: expected a non-empty string")
        if type(row) is dict:
            parsed[name] = row
    return parsed


def _validate_hard_gates(value: Any, errors: list[str]) -> dict[str, Any] | None:
    if type(value) is not dict:
        errors.append("hard_gates: expected an object")
        return None
    keys = set(value)
    missing = sorted(HARD_GATE_FIELDS - keys)
    unknown = sorted(k for k in keys - HARD_GATE_FIELDS if type(k) is str)
    if missing:
        errors.append(f"hard_gates: missing required fields {missing}")
    if unknown:
        errors.append(f"hard_gates: unknown fields {unknown}")
    status = value.get("status")
    if "status" in value and (type(status) is not str or status not in GATE_STATUSES):
        errors.append(f"hard_gates.status: expected one of {sorted(GATE_STATUSES)}")
    items = value.get("items")
    if "items" not in value:
        return value
    if type(items) is not list or not items:
        errors.append("hard_gates.items: expected a non-empty list")
        return value
    seen: set[str] = set()
    for index, item in enumerate(items):
        where = f"hard_gates.items[{index}]"
        if type(item) is not dict:
            errors.append(f"{where}: expected an object")
            continue
        item_keys = set(item)
        item_missing = sorted(GATE_ITEM_FIELDS - item_keys)
        item_unknown = sorted(k for k in item_keys - GATE_ITEM_FIELDS if type(k) is str)
        if item_missing:
            errors.append(f"{where}: missing required fields {item_missing}")
        if item_unknown:
            errors.append(f"{where}: unknown fields {item_unknown}")
        gate_id = item.get("id")
        if type(gate_id) is not str or not _SAFE_GATE_ID_RE.fullmatch(gate_id):
            errors.append(f"{where}.id: expected a safe non-empty identifier")
        elif gate_id in seen:
            errors.append(f"{where}.id: duplicate gate id {gate_id!r}")
        else:
            seen.add(gate_id)
        if "dimension" in item and (
            type(item["dimension"]) is not str or item["dimension"] not in DIMENSIONS
        ):
            errors.append(f"{where}.dimension: expected one of {list(DIMENSIONS)}")
        if "status" in item and (
            type(item["status"]) is not str or item["status"] not in GATE_STATUSES
        ):
            errors.append(f"{where}.status: expected one of {sorted(GATE_STATUSES)}")
        if "blocking" in item and type(item["blocking"]) is not bool:
            errors.append(f"{where}.blocking: expected a boolean")
        if "detail" in item and not _is_nonempty_text(item["detail"]):
            errors.append(f"{where}.detail: expected a non-empty string")
        if type(gate_id) is str and gate_id in REQUIRED_GATE_DIMENSIONS:
            expected_dim = REQUIRED_GATE_DIMENSIONS[gate_id]
            if item.get("dimension") != expected_dim:
                errors.append(
                    f"{where}.dimension: required gate {gate_id!r} belongs to {expected_dim!r}"
                )
            if item.get("blocking") is not True:
                errors.append(f"{where}.blocking: required gate {gate_id!r} must be blocking")
    missing_gates = sorted(REQUIRED_GATE_IDS - seen)
    if missing_gates:
        errors.append(f"hard_gates.items: missing required gates {missing_gates}")
    return value


def _validate_shape(
    doc: Any,
    *,
    forbidden_terms: Iterable[str] = (),
) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, Any] | None]:
    errors: list[str] = []
    if type(doc) is not dict:
        return ["receipt: expected a JSON object"], {}, None
    for where in _iter_nonfinite_numbers(doc):
        _append_unique(errors, f"{where}: non-finite number is not allowed")
    non_str_keys = [key for key in doc if type(key) is not str]
    if non_str_keys:
        errors.append("receipt: all top-level keys must be strings")
    keys = {key for key in doc if type(key) is str}
    missing = [name for name in TOP_FIELDS if name not in keys]
    unknown = sorted(keys - TOP_FIELDS)
    if missing:
        errors.append(f"receipt: missing required fields {missing}")
    if unknown:
        errors.append(f"receipt: unknown top-level fields {unknown}")
    if "schema_version" in doc and doc["schema_version"] != SCHEMA_VERSION:
        errors.append(f"schema_version: expected {SCHEMA_VERSION!r}")
    if "blind_id" in doc and (
        type(doc["blind_id"]) is not str or not _SAFE_ID_RE.fullmatch(doc["blind_id"])
    ):
        errors.append("blind_id: expected a safe non-empty identifier")
    for field in ("fingerprint", "media_sha256"):
        if field in doc and not _is_sha256(doc[field]):
            errors.append(f"{field}: expected 64 lowercase hex characters")
    if "evaluator_id" in doc and not _is_nonempty_text(doc["evaluator_id"]):
        errors.append("evaluator_id: expected a non-empty string")
    if "is_independent" in doc and type(doc["is_independent"]) is not bool:
        errors.append("is_independent: expected a boolean")
    if "mode" in doc and (type(doc["mode"]) is not str or doc["mode"] not in MODES):
        errors.append(f"mode: expected one of {sorted(MODES)}")
    dimensions = _validate_dimensions(doc.get("dimensions"), errors) if "dimensions" in doc else {}
    hard_gates = _validate_hard_gates(doc.get("hard_gates"), errors) if "hard_gates" in doc else None
    if "unchecked" in doc:
        unchecked = doc["unchecked"]
        if type(unchecked) is not list:
            errors.append("unchecked: expected a list")
        else:
            seen: set[str] = set()
            for index, item in enumerate(unchecked):
                if not _is_nonempty_text(item):
                    errors.append(f"unchecked[{index}]: expected a non-empty string")
                elif item in seen:
                    errors.append(f"unchecked[{index}]: duplicate item")
                else:
                    seen.add(item)
    if "verdict" in doc and (
        type(doc["verdict"]) is not str or doc["verdict"] not in VERDICTS
    ):
        errors.append(f"verdict: expected one of {sorted(VERDICTS)}")
    if (
        "confidence" in doc
        and doc["confidence"] is not None
        and (not _is_finite_number(doc["confidence"]) or not 0 <= doc["confidence"] <= 1)
    ):
        errors.append("confidence: expected a finite number 0..1 or null")
    if "created_at" in doc and parse_timestamp(doc["created_at"]) is None:
        errors.append("created_at: expected a timezone-aware ISO-8601 timestamp")
    if "rubric_version" in doc and (
        type(doc["rubric_version"]) is not str
        or not _SAFE_RUBRIC_RE.fullmatch(doc["rubric_version"])
    ):
        errors.append("rubric_version: expected a safe non-empty identifier")
    _validate_nested_unknown_keys(doc, errors)
    _scan_leaks(doc, errors, forbidden_terms=forbidden_terms)
    return errors, dimensions, hard_gates


def _evaluate_from_parts(
    doc: Any,
    dimensions: dict[str, dict[str, Any]],
    hard_gates: dict[str, Any] | None,
    *,
    shape_errors: list[str],
) -> dict[str, Any]:
    blocking_failures: list[str] = []
    unmeasured: list[str] = []
    reasons: list[str] = []
    scores: dict[str, int | None] = {}
    for name in DIMENSIONS:
        row = dimensions.get(name) if type(dimensions) is dict else None
        score = row.get("score") if type(row) is dict else None
        scores[name] = score if type(score) is int and 0 <= score <= 4 else None
        if type(row) is not dict or row.get("score") is None or row.get("confidence") is None:
            unmeasured.append(f"dimension:{name}")
            reasons.append(f"dimension {name} is unmeasured or lacks confidence")
    for dimension_name, threshold in SEVERE_DIMENSION_SCORES.items():
        dimension_score = scores.get(dimension_name)
        if dimension_score is not None and dimension_score <= threshold:
            blocking_failures.append(f"{dimension_name}:severe_score")
            reasons.append(
                f"{dimension_name} score {dimension_score} is a severe failure"
            )

    gate_items: list[dict[str, Any]] = []
    if type(hard_gates) is dict and type(hard_gates.get("items")) is list:
        gate_items = [item for item in hard_gates["items"] if type(item) is dict]
    present_ids = {
        item.get("id") for item in gate_items if type(item.get("id")) is str
    }
    missing_required = sorted(REQUIRED_GATE_IDS - present_ids)
    if missing_required:
        blocking_failures.extend(f"missing_gate:{gate_id}" for gate_id in missing_required)
        reasons.append(f"missing required hard gates: {missing_required}")

    for item in gate_items:
        gate_id = item.get("id") if type(item.get("id")) is str else "<invalid>"
        gate_status = item.get("status")
        is_required = gate_id in REQUIRED_GATE_IDS
        is_blocking = item.get("blocking") is True
        if gate_status == "fail" and is_blocking:
            blocking_failures.append(f"gate:{gate_id}")
            reasons.append(f"blocking gate {gate_id} failed")
        elif gate_status == "unmeasured" and (is_required or is_blocking):
            unmeasured.append(f"gate:{gate_id}")
            reasons.append(f"required/blocking gate {gate_id} is unmeasured")

    unchecked = doc.get("unchecked") if type(doc) is dict else None
    if type(unchecked) is not list:
        unmeasured.append("unchecked:invalid")
        reasons.append("unchecked list is missing or invalid")
    elif unchecked:
        unmeasured.append("unchecked:nonempty")
        reasons.append(f"{len(unchecked)} unchecked item(s) remain")

    independence_failure = False
    if type(doc) is not dict or doc.get("is_independent") is not True:
        independence_failure = True
        blocking_failures.append("independence:not_independent")
        reasons.append("reviewer is not marked independent")

    if type(doc) is dict and doc.get("verdict") == "pass" and doc.get("confidence") is None:
        unmeasured.append("confidence:null")
        reasons.append("pass verdict requires non-null top-level confidence")

    if shape_errors:
        blocking_failures.append("schema:invalid")
        reasons.extend(shape_errors)

    measured_scores = [score for score in scores.values() if score is not None]
    mean_score = (
        sum(measured_scores) / len(measured_scores) if measured_scores else None
    )

    if blocking_failures:
        status = "fail"
    elif unmeasured:
        status = "unmeasured"
    else:
        status = "pass"

    if status == "fail":
        allowed = ["replace", "hold"]
        if unmeasured or independence_failure or any(
            failure.startswith(("schema:", "missing_gate:"))
            for failure in blocking_failures
        ):
            recommended = "hold"
        else:
            recommended = "replace"
    elif status == "unmeasured":
        allowed = ["hold"]
        recommended = "hold"
    else:
        allowed = ["pass", "replace", "hold"]
        recommended = "pass"

    return {
        "status": status,
        "verdict": recommended,
        "allowed_verdicts": allowed,
        "blocking_failures": blocking_failures,
        "unmeasured": unmeasured,
        "reasons": reasons,
        "dimension_scores": scores,
        "mean_score": mean_score,
        "errors": list(shape_errors),
    }


def evaluate_hard_gates(doc: Any) -> dict[str, Any]:
    """Compute hard-gate status and the allowed/recommended verdict.

    High scores in other dimensions never override a blocking failure, a
    severe spatiotemporal failure, missing evidence, an unmeasured dimension,
    unchecked items, or a non-independent reviewer.
    """
    shape_errors, dimensions, hard_gates = _validate_shape(doc)
    return _evaluate_from_parts(doc, dimensions, hard_gates, shape_errors=shape_errors)


def decide_verdict(doc: Any) -> dict[str, Any]:
    """Return the gate-derived verdict and the evidence used to reach it."""
    evaluation = evaluate_hard_gates(doc)
    return {
        "verdict": evaluation["verdict"],
        "status": evaluation["status"],
        "allowed_verdicts": evaluation["allowed_verdicts"],
        "mean_score": evaluation["mean_score"],
        "reasons": evaluation["reasons"],
        "blocking_failures": evaluation["blocking_failures"],
        "unmeasured": evaluation["unmeasured"],
    }


def validate_eval_schema(
    doc: Any,
    *,
    forbidden_terms: Iterable[str] = (),
) -> dict[str, Any]:
    """Validate an `avs.eval_receipt.v1` document strictly.

    Returns `{"ok": bool, "errors": list[str]}`.  The declared hard-gate
    status must match the computed status, and `verdict` must be one of the
    verdicts allowed by the computed hard gates.
    """
    errors, dimensions, hard_gates = _validate_shape(
        doc, forbidden_terms=forbidden_terms
    )
    evaluation = _evaluate_from_parts(
        doc, dimensions, hard_gates, shape_errors=errors
    )
    if type(doc) is dict:
        if "hard_gates" in doc and type(doc["hard_gates"]) is dict:
            declared_status = doc["hard_gates"].get("status")
            if declared_status != evaluation["status"]:
                errors.append(
                    "hard_gates.status: declared "
                    f"{declared_status!r} does not match computed {evaluation['status']!r}"
                )
        if "hard_gates" in doc and type(doc["hard_gates"]) is dict:
            items = doc["hard_gates"].get("items")
            if type(items) is list:
                for item in items:
                    if type(item) is not dict:
                        continue
                    gate_id = item.get("id")
                    expected_dimension = REQUIRED_GATE_DIMENSIONS.get(gate_id)
                    if (
                        expected_dimension is not None
                        and item.get("status") == "fail"
                        and (
                            item.get("dimension") == expected_dimension
                            and item.get("blocking") is True
                            and doc["hard_gates"].get("status") != "fail"
                        )
                    ):
                        errors.append(
                            f"hard_gates.status: required gate {gate_id!r} failed; "
                            "declared status cannot be pass or unmeasured"
                        )
        if "verdict" in doc:
            verdict = doc.get("verdict")
            if verdict not in evaluation["allowed_verdicts"]:
                errors.append(
                    f"verdict: {verdict!r} is not allowed when hard gates are "
                    f"{evaluation['status']!r} (allowed: {evaluation['allowed_verdicts']})"
                )
        if doc.get("verdict") == "pass" and doc.get("is_independent") is not True:
            errors.append("verdict: pass requires is_independent=true")
        if doc.get("verdict") == "pass" and doc.get("confidence") is None:
            errors.append("confidence: pass requires a non-null confidence")
    return {"ok": not errors, "errors": errors}


def make_eval_receipt(
    *,
    blind_id: str,
    fingerprint: str,
    media_sha256: str,
    evaluator_id: str,
    dimensions: dict[str, dict[str, Any]],
    hard_gates: dict[str, Any] | None = None,
    unchecked: list[str] | None = None,
    verdict: str | None = None,
    confidence: float | None = 0.9,
    mode: str = "blind",
    is_independent: bool = True,
    created_at: str | None = None,
    rubric_version: str = RUBRIC_VERSION,
    schema_version: str = SCHEMA_VERSION,
) -> dict[str, Any]:
    """Build and validate a receipt; derive the verdict when not supplied."""
    doc: dict[str, Any] = {
        "schema_version": schema_version,
        "blind_id": blind_id,
        "fingerprint": fingerprint,
        "media_sha256": media_sha256,
        "evaluator_id": evaluator_id,
        "is_independent": is_independent,
        "mode": mode,
        "dimensions": dimensions,
        "hard_gates": hard_gates if hard_gates is not None else default_hard_gates(),
        "unchecked": [] if unchecked is None else list(unchecked),
        "verdict": "hold" if verdict is None else verdict,
        "confidence": confidence,
        "created_at": format_timestamp(utc_now()) if created_at is None else created_at,
        "rubric_version": rubric_version,
    }
    if verdict is None:
        evaluation = evaluate_hard_gates(doc)
        doc["hard_gates"]["status"] = evaluation["status"]
        doc["verdict"] = evaluation["verdict"]
    result = validate_eval_schema(doc)
    if not result["ok"]:
        raise ValueError("invalid eval receipt: " + "; ".join(result["errors"]))
    return doc


def _write_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -B -m avs.eval_schema",
        description="Strictly validate an avs.eval_receipt.v1 JSON document.",
    )
    parser.add_argument("receipt", type=Path)
    parser.add_argument(
        "--forbidden-term",
        action="append",
        default=[],
        help="Additional forbidden text (for example a generator title or model name).",
    )
    args = parser.parse_args(argv)
    try:
        doc = load_eval_receipt(args.receipt, validate=False)
        validation = validate_eval_schema(doc, forbidden_terms=args.forbidden_term)
        evaluation = evaluate_hard_gates(doc)
        payload = {
            "ok": validation["ok"],
            "errors": validation["errors"],
            "hard_gates": evaluation,
        }
        _write_json(payload)
        return 0 if validation["ok"] else 1
    except (OSError, EvalSchemaError, TypeError, ValueError) as exc:
        _write_json({"ok": False, "errors": [str(exc)]})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
