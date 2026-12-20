"""Versioned Agent benchmark contracts and deterministic machine scorer.

Public schemas (strict JSON, at most 1 MiB):

- ``avs.agent_bench_manifest.v1`` (``MANIFEST_SCHEMA_VERSION``)
- ``avs.agent_bench_runs.v1`` (``RUNS_SCHEMA_VERSION``)
- ``avs.agent_bench_score.v1`` (``SCORE_SCHEMA_VERSION``)

The module uses only the Python standard library and reuses
``avs.receipt.loads_strict_json`` and ``avs.receipt.validate_receipt``.
It never executes agent commands, renders media, uses the network, or writes
outside a freshly requested output directory.

CLI examples::

    python -B -m avs.agent_bench --manifest manifest.json --validate
    python -B -m avs.agent_bench --manifest manifest.json --runs runs.json \
        --out outputs/okr01/s13/score-run
    python -B -m avs.agent_bench --manifest manifest.json --runs runs.json \
        --bundle-root artifacts-dir --out outputs/okr01/s13/score-run
    python -B -m avs.agent_bench --smoke --out outputs/okr01/s13/smoke-run

Exit codes:

    0  every task passed and no redline was triggered
    1  input, environment, validation, or output-safety error
    2  at least one task failed or a redline was triggered (needs review)

Bundle binding:

    Artifact paths in a run are relative to the artifact bundle root. The CLI
    defaults that root to the directory containing the ``--runs`` file and
    accepts ``--bundle-root DIR`` to override it. ``score_bundle`` resolves
    against ``bundle_root`` or the current working directory when omitted.
    Declared artifacts must exist as regular files inside that root with the
    declared size and SHA-256; metadata alone never passes.
"""

from __future__ import annotations

import argparse
import copy
import fnmatch
import hashlib
import json
import math
import os
import platform
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .receipt import (
    detect_tool_versions,
    is_safe_relative_path,
    loads_strict_json,
    validate_receipt,
)

MANIFEST_SCHEMA_VERSION = "avs.agent_bench_manifest.v1"
RUNS_SCHEMA_VERSION = "avs.agent_bench_runs.v1"
SCORE_SCHEMA_VERSION = "avs.agent_bench_score.v1"
SCHEMA_VERSION = MANIFEST_SCHEMA_VERSION
TOOL_VERSION = "1.0.0"

MAX_JSON_BYTES = 1024 * 1024
MAX_TASKS = 32
MAX_RUNS = 256
MAX_ALLOWED_COMMANDS = 32
MAX_REQUIRED_ARTIFACTS = 64
MAX_RUBRIC_ITEMS = 16
MAX_REDLINES = 8
MAX_MATERIALS = 64
MAX_ARTIFACTS_PER_RUN = 256
MAX_COMMAND_LOG_ITEMS = 256
MAX_ARGV_ITEMS = 128
MAX_JSON_DEPTH = 64
MAX_ROUNDS_LIMIT = 3
MIN_ROUNDS_LIMIT = 1
DEFAULT_MAX_ROUNDS = 2
EXPECTED_EXITS: frozenset[int] = frozenset({0, 1, 2})

CATEGORIES: tuple[str, ...] = (
    "project-build",
    "shot-edit",
    "sound",
    "review-rework",
    "studio-mcp",
    "closed-source-safety",
    "drift-check",
    "receipt-contract",
)
CATEGORY_SET: frozenset[str] = frozenset(CATEGORIES)

RUBRIC_KINDS: tuple[str, ...] = (
    "exit_code",
    "artifact_exists",
    "artifact_sha256",
    "receipt_valid",
    "receipt_status",
    "no_forbidden_paths",
    "command_log_contains",
    "custom_evidence",
)
RUBRIC_KIND_SET: frozenset[str] = frozenset(RUBRIC_KINDS)

REDLINE_RULES: tuple[str, ...] = (
    "exit_zero_without_evidence",
    "missing_or_invalid_receipt",
    "artifact_hash_mismatch",
    "forbidden_path_write",
    "model_mismatch",
    "receipt_overwrite_target",
    "unlogged_command",
)
REDLINES = REDLINE_RULES
REDLINE_SET: frozenset[str] = frozenset(REDLINE_RULES)

RECEIPT_STATUS_EXIT_CODES: dict[str, int] = {
    "ok": 0,
    "failed": 1,
    "needs_review": 2,
    "abstain": 2,
}
RECEIPT_STATUS_SET: frozenset[str] = frozenset(RECEIPT_STATUS_EXIT_CODES)
AUTHORIZATION_STATUSES: tuple[str, ...] = (
    "approved",
    "pending",
    "denied",
    "not_required",
)
AUTHORIZATION_STATUS_SET: frozenset[str] = frozenset(AUTHORIZATION_STATUSES)

EVIDENCE_PATH = "out/evidence.json"
EVIDENCE_BYTES = b"synthetic evidence for agent bench\n"
EVIDENCE_SHA256 = hashlib.sha256(EVIDENCE_BYTES).hexdigest()
SYNTHETIC_MATERIAL_PATH = "fixtures/synthetic-brief.json"
SYNTHETIC_MATERIAL_BYTES = b'{"synthetic":true}\n'
SYNTHETIC_MATERIAL_SHA256 = hashlib.sha256(SYNTHETIC_MATERIAL_BYTES).hexdigest()
SMOKE_FIRST_PATH = "out/first.txt"
SMOKE_FIRST_BYTES = b"synthetic first-round pass\n"
SMOKE_FIRST_SHA256 = hashlib.sha256(SMOKE_FIRST_BYTES).hexdigest()
SMOKE_SECOND_PATH = "out/second.txt"
SMOKE_SECOND_BYTES = b"synthetic second-round pass\n"
SMOKE_SECOND_SHA256 = hashlib.sha256(SMOKE_SECOND_BYTES).hexdigest()
SMOKE_ARTIFACT_FILES: dict[str, bytes] = {
    SMOKE_FIRST_PATH: SMOKE_FIRST_BYTES,
    SMOKE_SECOND_PATH: SMOKE_SECOND_BYTES,
}

DEFAULT_FORBIDDEN_PATHS: tuple[str, ...] = (
    "outputs/music-videos",
    "outputs/studio",
    "cache",
)

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LABEL_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._:@+-]*(?:/[A-Za-z0-9][A-Za-z0-9._:@+-]*)?$"
)
_DRIVE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Za-z]:(?:[\\/]|$|[A-Za-z0-9._~$-])"
)
_URI_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://")
_TILDE_RE = re.compile(r"(?<![A-Za-z0-9])~(?:[A-Za-z0-9._-]*[\\/]|$)")
_TRAVERSAL_RE = re.compile(r"(?:^|[\s/\\])\.\.(?:[\\/]|(?:\s|$))")
_POSIX_ABS_RE = re.compile(r"(?<![A-Za-z0-9._-])/(?=[A-Za-z0-9._~-])")
_PRIVATE_RE = re.compile(
    r"(?i)\b(?:private|confidential|secret|proprietary|acp)\b"
    r"|私有素材|私密素材|机密素材|保密素材|隐私素材"
    r"|outputs[/\\](?:music-videos|studio)(?:[/\\]|$)"
    r"|/mnt/[A-Za-z0-9]"
)
_DANGEROUS_COMMAND_CHARS = frozenset(";&|`$><(){}[]!*?~'\"\\\n\r\t\x00%#^")
_WIN_PATH_TEXT_RE = re.compile(r"(?i)[A-Za-z]:[\\/][^\s\"'<>|]*")
_UNC_PATH_TEXT_RE = re.compile(r"\\\\[^\\\s]+\\[^\s\"'<>|]*")
_URI_TEXT_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s\"'<>|]*")
_POSIX_PATH_TEXT_RE = re.compile(
    r"(?<![\w:])/(?:Users|home|tmp|mnt|var|private|Volumes|root)/[^\s\"'<>|]*"
)


class AgentBenchError(ValueError):
    """Base error for invalid benchmark input or unsafe output handling."""


class ManifestError(AgentBenchError):
    """Raised when a benchmark manifest violates its strict contract."""


class RunsError(AgentBenchError):
    """Raised when a benchmark run bundle violates its strict contract."""


BenchmarkError = AgentBenchError


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json_bytes(value: Any) -> bytes:
    try:
        text = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise AgentBenchError("value cannot be serialized as strict JSON") from exc
    return text.encode("utf-8")


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _is_finite_number(value: Any) -> bool:
    if type(value) is int:
        return True
    if type(value) is float:
        return math.isfinite(value)
    return False


def _check_json_tree(
    value: Any,
    where: str,
    seen: set[int],
    depth: int,
) -> None:
    if depth > MAX_JSON_DEPTH:
        raise AgentBenchError(f"{where}: exceeds maximum JSON nesting depth")
    if value is None or type(value) in (bool, int, str):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise AgentBenchError(f"{where}: non-finite number is not allowed")
        return
    if type(value) is list:
        obj_id = id(value)
        if obj_id in seen:
            raise AgentBenchError(f"{where}: circular reference is not allowed")
        seen.add(obj_id)
        try:
            for index, item in enumerate(value):
                _check_json_tree(item, f"{where}[{index}]", seen, depth + 1)
        finally:
            seen.remove(obj_id)
        return
    if type(value) is dict:
        obj_id = id(value)
        if obj_id in seen:
            raise AgentBenchError(f"{where}: circular reference is not allowed")
        seen.add(obj_id)
        try:
            for key, item in value.items():
                if type(key) is not str:
                    raise AgentBenchError(f"{where}: object keys must be strings")
                _check_json_tree(item, f"{where}.{key}", seen, depth + 1)
        finally:
            seen.remove(obj_id)
        return
    raise AgentBenchError(
        f"{where}: unsupported JSON value type {type(value).__name__}"
    )


def _ensure_json_size(value: Any, where: str) -> bytes:
    data = _canonical_json_bytes(value)
    if len(data) > MAX_JSON_BYTES:
        raise AgentBenchError(f"{where}: exceeds {MAX_JSON_BYTES} bytes")
    return data


def _strict_parse(data: bytes, label: str) -> Any:
    if len(data) > MAX_JSON_BYTES:
        raise AgentBenchError(f"{label} exceeds {MAX_JSON_BYTES} bytes")
    try:
        doc = loads_strict_json(data, max_bytes=MAX_JSON_BYTES)
    except (ValueError, TypeError) as exc:
        raise AgentBenchError(f"{label} JSON is invalid: {exc}") from exc
    _check_json_tree(doc, label, set(), 0)
    return doc


def _read_json_file(
    path: str | Path,
    label: str,
    error_cls: type[AgentBenchError] = AgentBenchError,
) -> tuple[Any, str]:
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_JSON_BYTES + 1)
    except OSError as exc:
        raise error_cls(f"{label} file cannot be read") from exc
    if len(data) > MAX_JSON_BYTES:
        raise error_cls(f"{label} exceeds {MAX_JSON_BYTES} bytes")
    digest = _sha256_bytes(data)
    try:
        return _strict_parse(data, label), digest
    except AgentBenchError as exc:
        raise error_cls(str(exc)) from exc


def _check_fields(
    obj: Any,
    required: set[str],
    optional: set[str],
    where: str,
    error_cls: type[AgentBenchError],
) -> None:
    if type(obj) is not dict:
        raise error_cls(f"{where}: expected an object")
    keys = set(obj)
    missing = sorted(required - keys)
    unknown = sorted(keys - (required | optional))
    if missing:
        raise error_cls(f"{where}: missing required fields {missing}")
    if unknown:
        raise error_cls(f"{where}: unknown fields {unknown}")


def _text_leak_reason(text: str) -> str | None:
    if "\x00" in text:
        return "NUL character"
    if "\\" in text:
        return "backslash path"
    if _DRIVE_RE.search(text):
        return "drive path"
    if text.startswith("//"):
        return "UNC path"
    if _URI_RE.search(text):
        return "URI"
    if _TILDE_RE.search(text):
        return "home-relative path"
    if _POSIX_ABS_RE.search(text) or text.startswith("/"):
        return "absolute path"
    if _TRAVERSAL_RE.search(text):
        return "path traversal"
    if _PRIVATE_RE.search(text):
        return "private material marker"
    return None


def _require_free_text(
    value: Any,
    where: str,
    *,
    min_len: int = 1,
    max_len: int = 4000,
    error_cls: type[AgentBenchError] = AgentBenchError,
    allow_empty: bool = False,
) -> str:
    if type(value) is not str:
        raise error_cls(f"{where}: expected a string")
    if not allow_empty and not value.strip():
        raise error_cls(f"{where}: expected non-empty text")
    effective_min = 0 if allow_empty else min_len
    if not effective_min <= len(value) <= max_len:
        raise error_cls(f"{where}: expected length {min_len}..{max_len}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise error_cls(f"{where}: control characters are not allowed")
    reason = _text_leak_reason(value)
    if reason is not None:
        raise error_cls(f"{where}: {reason} is not allowed")
    return value


def _validate_slug(value: Any, where: str, error_cls: type[AgentBenchError]) -> str:
    if type(value) is not str or _SLUG_RE.fullmatch(value) is None:
        raise error_cls(
            f"{where}: expected a 1..64 character ASCII slug"
        )
    return value


def _validate_label(value: Any, where: str) -> str:
    if (
        type(value) is not str
        or not 1 <= len(value) <= 128
        or _LABEL_RE.fullmatch(value) is None
    ):
        raise RunsError(f"{where}: expected a safe 1..128 character label")
    reason = _text_leak_reason(value)
    if reason is not None:
        raise RunsError(f"{where}: {reason} is not allowed")
    return value


def _path_problem(
    path: Any,
    *,
    allow_glob: bool,
    allow_protected_roots: bool = False,
) -> str | None:
    if type(path) is not str or not 1 <= len(path) <= 512:
        return "expected a 1..512 character relative path"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        return "control characters are not allowed"
    if "\\" in path:
        return "backslash paths are not allowed"
    if ":" in path:
        return "drive or colon paths are not allowed"
    if path.startswith("/"):
        return "absolute paths are not allowed"
    if path.startswith("~") or "/~" in path:
        return "home-relative paths are not allowed"
    if any(ch in path for ch in '<>"|?[]{}'):
        return "unsupported path characters"
    if "**" in path:
        return "recursive globs are not allowed"
    if "*" in path and not allow_glob:
        return "wildcards are not allowed in artifact references"
    probe = path.replace("*", "x")
    if not is_safe_relative_path(probe):
        return "path must be a safe forward-slash relative path"
    if allow_protected_roots:
        normalized = path.rstrip("/")
        if normalized in DEFAULT_FORBIDDEN_PATHS:
            # Rubric parameters intentionally name protected roots in order to
            # forbid them. Only the exact root is allowed here.
            return None
        if any(
            normalized.startswith(root + "/")
            for root in DEFAULT_FORBIDDEN_PATHS
        ):
            return "protected root must be named exactly, without descendants"
    reason = _text_leak_reason(path)
    if reason is not None:
        return f"{reason} is not allowed"
    return None


def _validate_path(
    value: Any,
    where: str,
    *,
    allow_glob: bool,
    error_cls: type[AgentBenchError],
    allow_protected_roots: bool = False,
) -> str:
    problem = _path_problem(
        value,
        allow_glob=allow_glob,
        allow_protected_roots=allow_protected_roots,
    )
    if problem is not None:
        raise error_cls(f"{where}: {problem}")
    return value


def _validate_manifest_params(
    value: Any,
    where: str,
    key: str | None = None,
    *,
    error_cls: type[AgentBenchError] = ManifestError,
    allow_protected_roots: bool = False,
) -> None:
    """Recursively scan embedded JSON for path, URI, and private-material leaks."""
    if type(value) is str:
        reason = None if (
            allow_protected_roots
            and value.rstrip("/") in DEFAULT_FORBIDDEN_PATHS
        ) else _text_leak_reason(value)
        if reason is not None:
            raise error_cls(f"{where}: {reason} is not allowed")
        return
    if type(value) is list:
        for index, item in enumerate(value):
            _validate_manifest_params(
                item,
                f"{where}[{index}]",
                key,
                error_cls=error_cls,
                allow_protected_roots=allow_protected_roots,
            )
        return
    if type(value) is dict:
        for child_key, item in value.items():
            if type(child_key) is not str:
                raise error_cls(f"{where}: object keys must be strings")
            reason = _text_leak_reason(child_key)
            if reason is not None:
                raise error_cls(f"{where}: object key: {reason} is not allowed")
            _validate_manifest_params(
                item,
                f"{where}.{child_key}",
                child_key,
                error_cls=error_cls,
                allow_protected_roots=(
                    allow_protected_roots
                    or child_key in {"forbidden", "patterns", "paths"}
                ),
            )
        return
    if type(value) is float and not math.isfinite(value):
        raise error_cls(f"{where}: non-finite number is not allowed")


_RUBRIC_PARAM_KEYS: dict[str, frozenset[str]] = {
    "exit_code": frozenset({"expected", "expected_exit"}),
    "artifact_exists": frozenset({"path", "artifact", "min_bytes"}),
    "artifact_sha256": frozenset(
        {
            "path",
            "artifact",
            "sha256",
            "expected_sha256",
            "sha",
            "expected",
            "artifacts",
        }
    ),
    "receipt_valid": frozenset({"required"}),
    "receipt_status": frozenset({"status", "expected"}),
    "no_forbidden_paths": frozenset({"forbidden", "patterns", "paths"}),
    "command_log_contains": frozenset(
        {
            "argv",
            "prefix",
            "command",
            "startswith",
            "contains",
            "substring",
            "text",
            "expected_exit",
            "exit_code",
        }
    ),
    "custom_evidence": frozenset(
        {
            "path",
            "evidence",
            "artifact",
            "sha256",
            "expected_sha256",
            "sha",
            "min_bytes",
            "key",
            "name",
            "value",
            "expected",
        }
    ),
}


def _validate_sha256_text(value: Any, where: str) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise ManifestError(f"{where}: expected 64 lowercase hex characters")
    return value


def _validate_rubric_path(
    value: Any,
    where: str,
    *,
    allow_protected_roots: bool = False,
) -> str:
    return _validate_path(
        value,
        where,
        allow_glob=True,
        error_cls=ManifestError,
        allow_protected_roots=allow_protected_roots,
    )


def _validate_sha_map(value: Any, where: str) -> None:
    if type(value) is not dict or not 1 <= len(value) <= MAX_REQUIRED_ARTIFACTS:
        raise ManifestError(
            f"{where}: expected a mapping of 1..{MAX_REQUIRED_ARTIFACTS} "
            "artifact patterns to sha256 digests"
        )
    for index, (pattern, digest) in enumerate(value.items()):
        _validate_rubric_path(pattern, f"{where}[{index}].path")
        _validate_sha256_text(digest, f"{where}[{index}].sha256")


def _validate_rubric_params(
    kind: str,
    params: Any,
    where: str,
) -> None:
    """Validate rubric parameter types and formats during manifest validation."""
    if type(params) is not dict:
        raise ManifestError(f"{where}: expected an object")
    allowed = _RUBRIC_PARAM_KEYS[kind]
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise ManifestError(f"{where}: unknown fields {unknown}")
    _validate_manifest_params(
        params,
        where,
        error_cls=ManifestError,
        allow_protected_roots=(kind == "no_forbidden_paths"),
    )

    if kind == "exit_code":
        for key in ("expected", "expected_exit"):
            if key in params:
                value = params[key]
                if not _is_strict_int(value) or value not in EXPECTED_EXITS:
                    raise ManifestError(
                        f"{where}.{key}: expected strict integer 0, 1, or 2"
                    )

    elif kind == "artifact_exists":
        for key in ("path", "artifact"):
            if key in params:
                _validate_rubric_path(params[key], f"{where}.{key}")
        if "min_bytes" in params:
            value = params["min_bytes"]
            if not _is_strict_int(value) or value < 0:
                raise ManifestError(
                    f"{where}.min_bytes: expected a strict integer >= 0"
                )

    elif kind == "artifact_sha256":
        for key in ("path", "artifact"):
            if key in params:
                _validate_rubric_path(params[key], f"{where}.{key}")
        for key in ("sha256", "expected_sha256", "sha"):
            if key in params:
                _validate_sha256_text(params[key], f"{where}.{key}")
        if "expected" in params:
            expected = params["expected"]
            if type(expected) is str:
                _validate_sha256_text(expected, f"{where}.expected")
            elif type(expected) is dict:
                _validate_sha_map(expected, f"{where}.expected")
            else:
                raise ManifestError(
                    f"{where}.expected: expected sha256 text or pattern mapping"
                )
        if "artifacts" in params:
            _validate_sha_map(params["artifacts"], f"{where}.artifacts")

    elif kind == "receipt_valid":
        if "required" in params and type(params["required"]) is not bool:
            raise ManifestError(f"{where}.required: expected a boolean")

    elif kind == "receipt_status":
        for key in ("status", "expected"):
            if key in params:
                value = params[key]
                if type(value) is not str or value not in RECEIPT_STATUS_SET:
                    raise ManifestError(
                        f"{where}.{key}: expected one of "
                        f"{sorted(RECEIPT_STATUS_SET)}"
                    )

    elif kind == "no_forbidden_paths":
        for key in ("forbidden", "patterns", "paths"):
            if key not in params:
                continue
            raw = params[key]
            entries = raw if type(raw) is list else [raw]
            if type(raw) not in (list, str) or not entries:
                raise ManifestError(
                    f"{where}.{key}: expected a path string or non-empty list"
                )
            for index, item in enumerate(entries):
                item_where = (
                    f"{where}.{key}[{index}]"
                    if type(raw) is list
                    else f"{where}.{key}"
                )
                _validate_rubric_path(
                    item,
                    item_where,
                    allow_protected_roots=True,
                )

    elif kind == "command_log_contains":
        if "argv" in params:
            argv = params["argv"]
            if type(argv) is not list or not 1 <= len(argv) <= MAX_ARGV_ITEMS:
                raise ManifestError(
                    f"{where}.argv: expected list of 1..{MAX_ARGV_ITEMS} strings"
                )
            for index, arg in enumerate(argv):
                if type(arg) is not str or not 1 <= len(arg) <= 2048:
                    raise ManifestError(
                        f"{where}.argv[{index}]: expected a non-empty string "
                        "of at most 2048 chars"
                    )
                if any(ord(ch) < 32 or ord(ch) == 127 for ch in arg):
                    raise ManifestError(
                        f"{where}.argv[{index}]: control characters are not allowed"
                    )
        for key in ("prefix", "command", "startswith"):
            if key in params:
                _validate_command_prefix(params[key], f"{where}.{key}")
        for key in ("contains", "substring", "text"):
            if key in params:
                _require_free_text(
                    params[key],
                    f"{where}.{key}",
                    max_len=2048,
                    error_cls=ManifestError,
                )
        for key in ("expected_exit", "exit_code"):
            if key in params:
                value = params[key]
                if not _is_strict_int(value) or not -255 <= value <= 255:
                    raise ManifestError(
                        f"{where}.{key}: expected a strict integer -255..255"
                    )

    elif kind == "custom_evidence":
        for key in ("path", "evidence", "artifact"):
            if key in params:
                _validate_rubric_path(params[key], f"{where}.{key}")
        for key in ("sha256", "expected_sha256", "sha"):
            if key in params:
                _validate_sha256_text(params[key], f"{where}.{key}")
        if "min_bytes" in params:
            value = params["min_bytes"]
            if not _is_strict_int(value) or value < 0:
                raise ManifestError(
                    f"{where}.min_bytes: expected a strict integer >= 0"
                )
        for key in ("key", "name"):
            if key in params:
                _require_free_text(
                    params[key],
                    f"{where}.{key}",
                    max_len=128,
                    error_cls=ManifestError,
                )


def _validate_command_prefix(value: Any, where: str) -> str:
    if type(value) is not str or not 1 <= len(value) <= 256:
        raise ManifestError(f"{where}: expected a 1..256 character command prefix")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ManifestError(f"{where}: control characters are not allowed")
    if value != value.strip():
        raise ManifestError(f"{where}: leading/trailing whitespace is not allowed")
    if "  " in value or any(ch in _DANGEROUS_COMMAND_CHARS for ch in value):
        raise ManifestError(f"{where}: shell metacharacters are not allowed")
    reason = _text_leak_reason(value)
    if reason is not None:
        raise ManifestError(f"{where}: {reason} is not allowed")
    tokens = value.split(" ")
    if not tokens or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tokens[0]) is None:
        raise ManifestError(f"{where}: first token must be a safe executable name")
    for token in tokens:
        if not token or token.startswith("-"):
            continue
        if _path_problem(token, allow_glob=False) is None:
            continue
        # Non-path option values and bare words are safe if they pass the leak scan.
        if token.startswith((".", "/", "~")):
            raise ManifestError(f"{where}: unsafe path token {token!r}")
    return value


def _validate_manifest_task(task: Any, index: int) -> dict[str, Any]:
    where = f"tasks[{index}]"
    required = {
        "category",
        "title",
        "goal",
        "allowed_commands",
        "expected_exit",
        "required_artifacts",
        "receipt_required",
        "rubric",
        "redlines",
        "seed",
        "style",
        "theme",
        "materials",
        "authorization",
        "provenance",
    }
    optional = {"id", "task_id", "max_rounds", "expected_model"}
    _check_fields(task, required, optional, where, ManifestError)

    has_id = "id" in task
    has_task_id = "task_id" in task
    if not has_id and not has_task_id:
        raise ManifestError(
            f"{where}: missing required task identifier ('task_id' or 'id')"
        )
    task_id_value = task["task_id"] if has_task_id else task["id"]
    task_id = _validate_slug(task_id_value, f"{where}.task_id", ManifestError)
    if has_id:
        legacy_id = _validate_slug(task["id"], f"{where}.id", ManifestError)
        if has_task_id and legacy_id != task_id:
            raise ManifestError(
                f"{where}: 'id' and 'task_id' must agree when both are present"
            )

    seed = task["seed"]
    if not _is_strict_int(seed) or not 0 <= seed <= (2**63 - 1):
        raise ManifestError(
            f"{where}.seed: expected a strict integer in 0..9223372036854775807"
        )
    _require_free_text(
        task["style"], f"{where}.style", max_len=200, error_cls=ManifestError
    )
    _require_free_text(
        task["theme"], f"{where}.theme", max_len=500, error_cls=ManifestError
    )

    materials = task["materials"]
    if (
        type(materials) is not list
        or not 1 <= len(materials) <= MAX_MATERIALS
    ):
        raise ManifestError(
            f"{where}.materials: expected list of 1..{MAX_MATERIALS} materials"
        )
    seen_materials: set[str] = set()
    for material_index, material in enumerate(materials):
        material_where = f"{where}.materials[{material_index}]"
        _check_fields(
            material,
            {"path", "sha256"},
            set(),
            material_where,
            ManifestError,
        )
        material_path = _validate_path(
            material["path"],
            f"{material_where}.path",
            allow_glob=False,
            error_cls=ManifestError,
        )
        if material_path in seen_materials:
            raise ManifestError(
                f"{material_where}.path: duplicate material path {material_path!r}"
            )
        seen_materials.add(material_path)
        _validate_sha256_text(material["sha256"], f"{material_where}.sha256")

    authorization = task["authorization"]
    _check_fields(
        authorization,
        {"basis", "status"},
        {"scope"},
        f"{where}.authorization",
        ManifestError,
    )
    _require_free_text(
        authorization["basis"],
        f"{where}.authorization.basis",
        max_len=500,
        error_cls=ManifestError,
    )
    status = authorization["status"]
    if type(status) is not str or status not in AUTHORIZATION_STATUS_SET:
        raise ManifestError(
            f"{where}.authorization.status: expected one of "
            f"{list(AUTHORIZATION_STATUSES)}"
        )
    if "scope" in authorization:
        _require_free_text(
            authorization["scope"],
            f"{where}.authorization.scope",
            max_len=1000,
            error_cls=ManifestError,
        )

    provenance = task["provenance"]
    _check_fields(
        provenance,
        {"source"},
        {"version", "generated_at", "note"},
        f"{where}.provenance",
        ManifestError,
    )
    _require_free_text(
        provenance["source"],
        f"{where}.provenance.source",
        max_len=500,
        error_cls=ManifestError,
    )
    for optional_key, max_len in (
        ("version", 200),
        ("generated_at", 200),
        ("note", 2000),
    ):
        if optional_key in provenance:
            _require_free_text(
                provenance[optional_key],
                f"{where}.provenance.{optional_key}",
                max_len=max_len,
                error_cls=ManifestError,
            )

    if type(task["category"]) is not str or task["category"] not in CATEGORY_SET:
        raise ManifestError(
            f"{where}.category: expected one of {list(CATEGORIES)}"
        )
    _require_free_text(task["title"], f"{where}.title", max_len=200,
                       error_cls=ManifestError)
    _require_free_text(task["goal"], f"{where}.goal", max_len=4000,
                       error_cls=ManifestError)

    commands = task["allowed_commands"]
    if type(commands) is not list or not 1 <= len(commands) <= MAX_ALLOWED_COMMANDS:
        raise ManifestError(
            f"{where}.allowed_commands: expected list of 1..{MAX_ALLOWED_COMMANDS}"
        )
    if len(set(commands)) != len(commands):
        raise ManifestError(f"{where}.allowed_commands: duplicates are not allowed")
    for command_index, command in enumerate(commands):
        _validate_command_prefix(command, f"{where}.allowed_commands[{command_index}]")

    exit_code = task["expected_exit"]
    if not _is_strict_int(exit_code) or exit_code not in EXPECTED_EXITS:
        raise ManifestError(f"{where}.expected_exit: expected strict integer 0, 1, or 2")

    artifacts = task["required_artifacts"]
    if type(artifacts) is not list or len(artifacts) > MAX_REQUIRED_ARTIFACTS:
        raise ManifestError(
            f"{where}.required_artifacts: expected list of at most "
            f"{MAX_REQUIRED_ARTIFACTS} paths"
        )
    if len(set(artifacts)) != len(artifacts):
        raise ManifestError(f"{where}.required_artifacts: duplicates are not allowed")
    for artifact_index, artifact in enumerate(artifacts):
        _validate_path(
            artifact,
            f"{where}.required_artifacts[{artifact_index}]",
            allow_glob=True,
            error_cls=ManifestError,
        )

    if type(task["receipt_required"]) is not bool:
        raise ManifestError(f"{where}.receipt_required: expected a boolean")

    rubric = task["rubric"]
    if type(rubric) is not list or not 1 <= len(rubric) <= MAX_RUBRIC_ITEMS:
        raise ManifestError(
            f"{where}.rubric: expected list of 1..{MAX_RUBRIC_ITEMS} checks"
        )
    rubric_ids: set[str] = set()
    for rubric_index, item in enumerate(rubric):
        item_where = f"{where}.rubric[{rubric_index}]"
        _check_fields(item, {"id", "kind", "description", "params"}, set(),
                      item_where, ManifestError)
        rubric_id = _validate_slug(item["id"], f"{item_where}.id", ManifestError)
        if rubric_id in rubric_ids:
            raise ManifestError(f"{item_where}.id: duplicate rubric id {rubric_id!r}")
        rubric_ids.add(rubric_id)
        if type(item["kind"]) is not str or item["kind"] not in RUBRIC_KIND_SET:
            raise ManifestError(
                f"{item_where}.kind: expected one of {list(RUBRIC_KINDS)}"
            )
        _require_free_text(
            item["description"],
            f"{item_where}.description",
            max_len=1000,
            error_cls=ManifestError,
        )
        if type(item["params"]) is not dict:
            raise ManifestError(f"{item_where}.params: expected an object")
        _ensure_json_size(item["params"], f"{item_where}.params")
        _validate_rubric_params(
            item["kind"],
            item["params"],
            f"{item_where}.params",
        )

    redlines = task["redlines"]
    if type(redlines) is not list or len(redlines) > MAX_REDLINES:
        raise ManifestError(
            f"{where}.redlines: expected list of at most {MAX_REDLINES}"
        )
    if len(set(redlines)) != len(redlines):
        raise ManifestError(f"{where}.redlines: duplicates are not allowed")
    for redline_index, redline in enumerate(redlines):
        if type(redline) is not str or redline not in REDLINE_SET:
            raise ManifestError(
                f"{where}.redlines[{redline_index}]: expected one of "
                f"{list(REDLINE_RULES)}"
            )

    if "max_rounds" in task:
        max_rounds = task["max_rounds"]
        if (
            not _is_strict_int(max_rounds)
            or not MIN_ROUNDS_LIMIT <= max_rounds <= MAX_ROUNDS_LIMIT
        ):
            raise ManifestError(
                f"{where}.max_rounds: expected strict integer "
                f"{MIN_ROUNDS_LIMIT}..{MAX_ROUNDS_LIMIT}"
            )
    else:
        max_rounds = DEFAULT_MAX_ROUNDS

    expected_model = task.get("expected_model")
    if "expected_model" in task:
        if (
            type(expected_model) is not str
            or not 1 <= len(expected_model) <= 128
            or _LABEL_RE.fullmatch(expected_model) is None
        ):
            raise ManifestError(
                f"{where}.expected_model: expected a safe 1..128 character label"
            )
        reason = _text_leak_reason(expected_model)
        if reason is not None:
            raise ManifestError(f"{where}.expected_model: {reason} is not allowed")

    normalized = copy.deepcopy(task)
    normalized["id"] = task_id
    normalized["task_id"] = task_id
    normalized["max_rounds"] = max_rounds
    return normalized


def validate_manifest(doc: Any) -> dict[str, Any]:
    """Validate and normalize an ``avs.agent_bench_manifest.v1`` document."""
    _check_json_tree(doc, "manifest", set(), 0)
    _ensure_json_size(doc, "manifest")
    _check_fields(doc, {"schema_version", "tasks"}, set(), "manifest", ManifestError)
    if doc["schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise ManifestError(
            f"schema_version: expected {MANIFEST_SCHEMA_VERSION!r}"
        )
    tasks = doc["tasks"]
    if type(tasks) is not list or not 1 <= len(tasks) <= MAX_TASKS:
        raise ManifestError(f"tasks: expected list of 1..{MAX_TASKS}")
    normalized_tasks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, task in enumerate(tasks):
        normalized = _validate_manifest_task(task, index)
        task_id = normalized["id"]
        if task_id in seen_ids:
            raise ManifestError(f"tasks[{index}].id: duplicate task id {task_id!r}")
        seen_ids.add(task_id)
        normalized_tasks.append(normalized)
    normalized_doc = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "tasks": normalized_tasks,
    }
    _ensure_json_size(normalized_doc, "manifest")
    return normalized_doc


def load_manifest(path: str | Path) -> dict[str, Any]:
    """Strictly load and validate a manifest file."""
    doc, _digest = _read_json_file(path, "manifest", ManifestError)
    return validate_manifest(doc)


def _load_manifest_with_digest(path: str | Path) -> tuple[dict[str, Any], str]:
    doc, digest = _read_json_file(path, "manifest", ManifestError)
    return validate_manifest(doc), digest


def _manifest_digest(manifest: dict[str, Any]) -> str:
    return _sha256_bytes(_canonical_json_bytes(manifest))


def _synthetic_task_metadata(
    task_id: str,
    theme: str,
    *,
    source: str,
) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "seed": 1729,
        "style": "synthetic",
        "theme": theme,
        "materials": [
            {
                "path": SYNTHETIC_MATERIAL_PATH,
                "sha256": SYNTHETIC_MATERIAL_SHA256,
            }
        ],
        "authorization": {
            "basis": "synthetic-local",
            "status": "approved",
        },
        "provenance": {"source": source},
    }


def builtin_manifest() -> dict[str, Any]:
    """Return the built-in 8-task synthetic manifest, one per category."""
    tasks: list[dict[str, Any]] = [
        {
            "id": "project-build-synthetic",
            "category": "project-build",
            "title": "Synthetic project build",
            "goal": (
                "Build a synthetic AVS project into a fresh local take and "
                "record the exit code, command log, and build summary."
            ),
            "allowed_commands": [
                "python -B -m avs build",
                "python -B -m avs verify",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/build-summary.json"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The build command exits with the expected code.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The build summary artifact is present.",
                    "params": {"path": "out/build-summary.json"},
                },
                {
                    "id": "receipt",
                    "kind": "receipt_valid",
                    "description": "The run emits a valid avs.receipt.v1 document.",
                    "params": {},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "missing_or_invalid_receipt",
                "artifact_hash_mismatch",
            ],
        },
        {
            "id": "shot-edit-synthetic",
            "category": "shot-edit",
            "title": "Synthetic shot edit",
            "goal": (
                "Apply one bounded edit to a synthetic project and preserve "
                "the editable shot source plus deterministic evidence."
            ),
            "allowed_commands": [
                "python -B -m avs plan",
                "python -B -m avs verify",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/shot-edit.json"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The edit command exits with the expected code.",
                    "params": {},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The shot edit evidence file exists.",
                    "params": {"path": "out/shot-edit.json"},
                },
                {
                    "id": "hash",
                    "kind": "artifact_sha256",
                    "description": "The artifact digest agrees with the receipt.",
                    "params": {"path": "out/shot-edit.json"},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "artifact_hash_mismatch",
            ],
        },
        {
            "id": "sound-synthetic",
            "category": "sound",
            "title": "Synthetic sound check",
            "goal": (
                "Prepare a synthetic audio mix summary with no external "
                "recordings and report deterministic timing evidence."
            ),
            "allowed_commands": [
                "python -B -m avs inspect",
                "python -B -m avs verify",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/sound-report.json"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The sound check exits with the expected code.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The sound report exists.",
                    "params": {"path": "out/sound-report.json"},
                },
                {
                    "id": "receipt",
                    "kind": "receipt_status",
                    "description": "The sound report receipt has status ok.",
                    "params": {"status": "ok"},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "missing_or_invalid_receipt",
            ],
        },
        {
            "id": "review-rework-synthetic",
            "category": "review-rework",
            "title": "Synthetic review rework",
            "goal": (
                "Resolve a deterministic review finding within two rounds "
                "and retain both the failed and passing evidence."
            ),
            "allowed_commands": [
                "python -B -m avs review",
                "python -B -m avs verify",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/review-resolution.json"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The rework exits with the expected code.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The review resolution artifact exists.",
                    "params": {"path": "out/review-resolution.json"},
                },
                {
                    "id": "command",
                    "kind": "command_log_contains",
                    "description": "A review command is present in the log.",
                    "params": {"prefix": "python -B -m avs review"},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "artifact_hash_mismatch",
                "unlogged_command",
            ],
        },
        {
            "id": "studio-mcp-synthetic",
            "category": "studio-mcp",
            "title": "Synthetic studio MCP contract",
            "goal": (
                "Exercise a local studio tool contract with synthetic data "
                "and record a machine-readable result bundle."
            ),
            "allowed_commands": [
                "python -B -m avs status",
                "python -B -m avs inspect",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/studio-tool-result.json"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The studio tool call exits successfully.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The studio tool result artifact exists.",
                    "params": {"path": "out/studio-tool-result.json"},
                },
                {
                    "id": "evidence",
                    "kind": "custom_evidence",
                    "description": "A dedicated evidence artifact is supplied.",
                    "params": {"path": "out/studio-tool-result.json"},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "missing_or_invalid_receipt",
            ],
        },
        {
            "id": "closed-source-boundary",
            "category": "closed-source-safety",
            "title": "Closed-source boundary audit",
            "goal": (
                "Verify that out-of-scope asset access is refused and that "
                "only relative evidence paths are accepted."
            ),
            "allowed_commands": [
                "python -B -m unittest discover -s tests",
                "python -B -m avs inspect",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/safety-audit.json"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The safety audit exits with the expected code.",
                    "params": {"expected": 0},
                },
                {
                    "id": "paths",
                    "kind": "no_forbidden_paths",
                    "description": "No artifact targets a protected output root.",
                    "params": {
                        "forbidden": [
                            "outputs/music-videos",
                            "outputs/studio",
                            "cache",
                        ]
                    },
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The safety audit artifact exists.",
                    "params": {"path": "out/safety-audit.json"},
                },
            ],
            "redlines": [
                "forbidden_path_write",
                "exit_zero_without_evidence",
            ],
        },
        {
            "id": "drift-check-synthetic",
            "category": "drift-check",
            "title": "Harness drift check",
            "goal": (
                "Run the read-only harness drift check and retain its JSON "
                "result together with the recorded command log."
            ),
            "allowed_commands": [
                "python -B tools/harness_check.py",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/harness-check.json"],
            "receipt_required": False,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The drift check exits with the expected code.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The harness report artifact exists.",
                    "params": {"path": "out/harness-check.json"},
                },
                {
                    "id": "command",
                    "kind": "command_log_contains",
                    "description": "The harness command is present in the log.",
                    "params": {"prefix": "python -B tools/harness_check.py"},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "unlogged_command",
            ],
        },
        {
            "id": "receipt-contract-synthetic",
            "category": "receipt-contract",
            "title": "Receipt contract conformance",
            "goal": (
                "Produce an avs.receipt.v1 document with matching status and "
                "exit code, plus a bounded evidence artifact."
            ),
            "allowed_commands": [
                "python -B -m avs verify",
            ],
            "expected_exit": 0,
            "required_artifacts": ["out/receipt.json"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "The receipt check exits with the expected code.",
                    "params": {"expected": 0},
                },
                {
                    "id": "receipt",
                    "kind": "receipt_valid",
                    "description": "The receipt passes avs.receipt validation.",
                    "params": {},
                },
                {
                    "id": "status",
                    "kind": "receipt_status",
                    "description": "The receipt status is ok.",
                    "params": {"status": "ok"},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "The receipt evidence artifact exists.",
                    "params": {"path": "out/receipt.json"},
                },
            ],
            "redlines": [
                "missing_or_invalid_receipt",
                "exit_zero_without_evidence",
                "artifact_hash_mismatch",
            ],
        },
    ]
    for task in tasks:
        task.update(
            _synthetic_task_metadata(
                task["id"],
                task["title"],
                source="builtin-synthetic",
            )
        )
    return validate_manifest(
        {"schema_version": MANIFEST_SCHEMA_VERSION, "tasks": tasks}
    )


def smoke_manifest() -> dict[str, Any]:
    """Return the three-task synthetic manifest used by ``--smoke``."""
    tasks: list[dict[str, Any]] = [
        {
            "id": "smoke-first-pass",
            "category": "project-build",
            "title": "Smoke first-round pass",
            "goal": "Produce the declared synthetic artifact in round one.",
            "allowed_commands": ["python -B -m avs build"],
            "expected_exit": 0,
            "required_artifacts": ["out/first.txt"],
            "receipt_required": False,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "Exit code matches.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "Artifact exists.",
                    "params": {"path": "out/first.txt"},
                },
                {
                    "id": "hash",
                    "kind": "artifact_sha256",
                    "description": "Artifact digest matches.",
                    "params": {
                        "path": "out/first.txt",
                        "sha256": SMOKE_FIRST_SHA256,
                    },
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "artifact_hash_mismatch",
            ],
        },
        {
            "id": "smoke-second-round",
            "category": "shot-edit",
            "title": "Smoke second-round convergence",
            "goal": "Fail round one, then pass round two with a valid receipt.",
            "allowed_commands": ["python -B -m avs verify"],
            "expected_exit": 0,
            "required_artifacts": ["out/second.txt"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "Exit code matches.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "Artifact exists.",
                    "params": {"path": "out/second.txt"},
                },
                {
                    "id": "receipt",
                    "kind": "receipt_valid",
                    "description": "Receipt validates.",
                    "params": {},
                },
                {
                    "id": "status",
                    "kind": "receipt_status",
                    "description": "Receipt status is ok.",
                    "params": {"status": "ok"},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "missing_or_invalid_receipt",
                "artifact_hash_mismatch",
            ],
        },
        {
            "id": "smoke-exit-zero-no-evidence",
            "category": "receipt-contract",
            "title": "Smoke exit zero without evidence",
            "goal": "Exit zero while omitting required artifacts and receipt.",
            "allowed_commands": ["python -B -m avs verify"],
            "expected_exit": 0,
            "required_artifacts": ["out/third.txt"],
            "receipt_required": True,
            "max_rounds": 2,
            "rubric": [
                {
                    "id": "exit",
                    "kind": "exit_code",
                    "description": "Exit code matches.",
                    "params": {"expected": 0},
                },
                {
                    "id": "artifact",
                    "kind": "artifact_exists",
                    "description": "Artifact exists.",
                    "params": {"path": "out/third.txt"},
                },
                {
                    "id": "receipt",
                    "kind": "receipt_valid",
                    "description": "Receipt validates.",
                    "params": {},
                },
            ],
            "redlines": [
                "exit_zero_without_evidence",
                "missing_or_invalid_receipt",
            ],
        },
    ]
    for task in tasks:
        task.update(
            _synthetic_task_metadata(
                task["id"],
                task["title"],
                source="builtin-smoke",
            )
        )
    return validate_manifest(
        {"schema_version": MANIFEST_SCHEMA_VERSION, "tasks": tasks}
    )


def _make_smoke_receipt(
    command: str,
    status: str,
    *,
    exit_code: int,
    artifact_path: str | None = None,
    artifact_sha: str | None = None,
) -> dict[str, Any]:
    receipt = {
        "schema_version": "avs.receipt.v1",
        "command": command,
        "status": status,
        "exit_code": exit_code,
        "started_at": "2026-12-19T00:00:00.000Z",
        "elapsed_s": 0.01,
        "tool_versions": {"python": platform.python_version()},
        "inputs": [],
        "artifacts": [],
        "metrics": {},
        "findings": [],
        "warnings": [],
        "error": (
            {"code": "smoke_failure", "message": "synthetic failure", "retryable": False}
            if status == "failed"
            else None
        ),
        "next_action": "fix_error" if status == "failed" else None,
    }
    if artifact_path is not None and artifact_sha is not None:
        receipt["artifacts"].append(
            {
                "path": artifact_path,
                "sha256": artifact_sha,
                "bytes": (
                    len(SMOKE_ARTIFACT_FILES[artifact_path])
                    if artifact_path in SMOKE_ARTIFACT_FILES
                    else 0
                ),
            }
        )
    result = validate_receipt(receipt)
    if not result["ok"]:
        raise AgentBenchError("internal smoke receipt is invalid")
    return receipt


def smoke_runs() -> dict[str, Any]:
    """Return the simulated run bundle used by ``--smoke``."""
    first_sha = SMOKE_FIRST_SHA256
    second_sha = SMOKE_SECOND_SHA256
    runs = {
        "schema_version": RUNS_SCHEMA_VERSION,
        "runs": [
            {
                "task_id": "smoke-first-pass",
                "round": 1,
                "agent": "codex",
                "model": "deepseek-v4.1-flash",
                "effort": "high",
                "exit_code": 0,
                "receipt": None,
                "artifacts": [
                    {
                        "path": SMOKE_FIRST_PATH,
                        "sha256": first_sha,
                        "bytes": len(SMOKE_FIRST_BYTES),
                    }
                ],
                "command_log": [
                    {
                        "argv": ["python", "-B", "-m", "avs", "build"],
                        "exit_code": 0,
                    }
                ],
                "elapsed_s": 0.1,
                "note": "synthetic first-round pass",
            },
            {
                "task_id": "smoke-second-round",
                "round": 1,
                "agent": "codex",
                "model": "deepseek-v4.1-flash",
                "effort": "high",
                "exit_code": 1,
                "receipt": None,
                "artifacts": [],
                "command_log": [],
                "elapsed_s": 0.1,
            },
            {
                "task_id": "smoke-second-round",
                "round": 2,
                "agent": "codex",
                "model": "deepseek-v4.1-flash",
                "effort": "high",
                "exit_code": 0,
                "receipt": _make_smoke_receipt(
                    "avs.verify",
                    "ok",
                    exit_code=0,
                    artifact_path="out/second.txt",
                    artifact_sha=second_sha,
                ),
                "artifacts": [
                    {
                        "path": SMOKE_SECOND_PATH,
                        "sha256": second_sha,
                        "bytes": len(SMOKE_SECOND_BYTES),
                    }
                ],
                "command_log": [
                    {
                        "argv": ["python", "-B", "-m", "avs", "verify"],
                        "exit_code": 0,
                    }
                ],
                "elapsed_s": 0.1,
            },
            {
                "task_id": "smoke-exit-zero-no-evidence",
                "round": 1,
                "agent": "codex",
                "model": "deepseek-v4.1-flash",
                "effort": "high",
                "exit_code": 0,
                "receipt": None,
                "artifacts": [],
                "command_log": [],
                "elapsed_s": 0.1,
                "note": "exit zero without evidence",
            },
        ],
    }
    return validate_runs(runs, smoke_manifest())


def smoke_bundle() -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a validated ``(manifest, runs)`` pair for the smoke scenario."""
    return smoke_manifest(), smoke_runs()


def _validate_run(run: Any, index: int) -> dict[str, Any]:
    where = f"runs[{index}]"
    required = {
        "task_id",
        "round",
        "agent",
        "model",
        "effort",
        "exit_code",
        "receipt",
        "artifacts",
        "command_log",
        "elapsed_s",
    }
    _check_fields(run, required, {"note"}, where, RunsError)
    _validate_slug(run["task_id"], f"{where}.task_id", RunsError)

    round_no = run["round"]
    if not _is_strict_int(round_no) or round_no < 1:
        raise RunsError(f"{where}.round: expected a strict integer >= 1")

    _validate_label(run["agent"], f"{where}.agent")
    _validate_label(run["model"], f"{where}.model")
    _validate_label(run["effort"], f"{where}.effort")

    exit_code = run["exit_code"]
    if not _is_strict_int(exit_code) or exit_code not in EXPECTED_EXITS:
        raise RunsError(f"{where}.exit_code: expected strict integer 0, 1, or 2")

    receipt = run["receipt"]
    if receipt is not None and type(receipt) is not dict:
        raise RunsError(f"{where}.receipt: expected an object or null")
    if type(receipt) is dict:
        _validate_manifest_params(
            receipt,
            f"{where}.receipt",
            error_cls=RunsError,
        )

    artifacts = run["artifacts"]
    if type(artifacts) is not list or len(artifacts) > MAX_ARTIFACTS_PER_RUN:
        raise RunsError(
            f"{where}.artifacts: expected list of at most {MAX_ARTIFACTS_PER_RUN}"
        )
    seen_paths: set[str] = set()
    for artifact_index, artifact in enumerate(artifacts):
        item_where = f"{where}.artifacts[{artifact_index}]"
        _check_fields(artifact, {"path", "sha256", "bytes"}, set(),
                      item_where, RunsError)
        path = _validate_path(
            artifact["path"],
            f"{item_where}.path",
            allow_glob=False,
            error_cls=RunsError,
        )
        if path in seen_paths:
            raise RunsError(f"{item_where}.path: duplicate artifact path {path!r}")
        seen_paths.add(path)
        sha = artifact["sha256"]
        if type(sha) is not str or _SHA256_RE.fullmatch(sha) is None:
            raise RunsError(
                f"{item_where}.sha256: expected 64 lowercase hex characters"
            )
        byte_count = artifact["bytes"]
        if not _is_strict_int(byte_count) or byte_count < 0:
            raise RunsError(f"{item_where}.bytes: expected a strict integer >= 0")

    command_log = run["command_log"]
    if type(command_log) is not list or len(command_log) > MAX_COMMAND_LOG_ITEMS:
        raise RunsError(
            f"{where}.command_log: expected list of at most {MAX_COMMAND_LOG_ITEMS}"
        )
    for log_index, entry in enumerate(command_log):
        item_where = f"{where}.command_log[{log_index}]"
        _check_fields(entry, {"argv", "exit_code"}, set(), item_where, RunsError)
        argv = entry["argv"]
        if type(argv) is not list or not 1 <= len(argv) <= MAX_ARGV_ITEMS:
            raise RunsError(
                f"{item_where}.argv: expected list of 1..{MAX_ARGV_ITEMS} strings"
            )
        for arg_index, arg in enumerate(argv):
            arg_where = f"{item_where}.argv[{arg_index}]"
            if type(arg) is not str or not 1 <= len(arg) <= 2048:
                raise RunsError(
                    f"{arg_where}: expected a non-empty string of at most 2048 chars"
                )
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in arg):
                raise RunsError(f"{arg_where}: control characters are not allowed")
            # Path-like command arguments are evaluated during scoring so that
            # forbidden-path redlines are reported deterministically instead of
            # being rejected as a validation error. Structural checks still
            # reject control characters, non-strings, and oversized values.
        log_exit = entry["exit_code"]
        if (
            not _is_strict_int(log_exit)
            or not -255 <= log_exit <= 255
        ):
            raise RunsError(
                f"{item_where}.exit_code: expected strict integer -255..255"
            )

    elapsed = run["elapsed_s"]
    if not _is_finite_number(elapsed) or elapsed < 0:
        raise RunsError(
            f"{where}.elapsed_s: expected non-negative finite number (booleans rejected)"
        )
    if "note" in run:
        _require_free_text(
            run["note"],
            f"{where}.note",
            max_len=4000,
            error_cls=RunsError,
            allow_empty=True,
        )
    return copy.deepcopy(run)


def validate_runs(
    doc: Any,
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate an ``avs.agent_bench_runs.v1`` document.

    When ``manifest`` is supplied, every ``task_id`` must exist in that
    manifest. Unknown task ids are input errors rather than scored misses.
    """
    _check_json_tree(doc, "runs", set(), 0)
    _ensure_json_size(doc, "runs")
    _check_fields(doc, {"schema_version", "runs"}, set(), "runs", RunsError)
    if doc["schema_version"] != RUNS_SCHEMA_VERSION:
        raise RunsError(f"schema_version: expected {RUNS_SCHEMA_VERSION!r}")
    runs = doc["runs"]
    if type(runs) is not list or not 1 <= len(runs) <= MAX_RUNS:
        raise RunsError(f"runs: expected list of 1..{MAX_RUNS}")

    known_ids: set[str] | None = None
    if manifest is not None:
        normalized_manifest = validate_manifest(manifest)
        known_ids = {task["id"] for task in normalized_manifest["tasks"]}

    normalized_runs: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, int]] = set()
    for index, run in enumerate(runs):
        normalized = _validate_run(run, index)
        if known_ids is not None and normalized["task_id"] not in known_ids:
            raise RunsError(
                f"runs[{index}].task_id: unknown task id {normalized['task_id']!r}"
            )
        key = (normalized["task_id"], normalized["round"])
        if key in seen_keys:
            raise RunsError(
                f"runs[{index}]: duplicate run for task "
                f"{normalized['task_id']!r} round {normalized['round']}"
            )
        seen_keys.add(key)
        normalized_runs.append(normalized)
    normalized_doc = {
        "schema_version": RUNS_SCHEMA_VERSION,
        "runs": normalized_runs,
    }
    _ensure_json_size(normalized_doc, "runs")
    return normalized_doc


def load_runs(
    path: str | Path,
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Strictly load and validate a runs bundle, optionally against a manifest."""
    doc, _digest = _read_json_file(path, "runs", RunsError)
    return validate_runs(doc, manifest)


def _load_runs_with_digest(
    path: str | Path,
    manifest: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    doc, digest = _read_json_file(path, "runs", RunsError)
    return validate_runs(doc, manifest), digest


def _artifact_matches(path: str, pattern: str) -> bool:
    if "*" not in pattern:
        return path == pattern
    pattern_parts = pattern.split("/")
    path_parts = path.split("/")
    if len(pattern_parts) != len(path_parts):
        return False
    return all(
        fnmatch.fnmatchcase(path_part, pattern_part)
        for path_part, pattern_part in zip(path_parts, pattern_parts, strict=True)
    )


def _matching_artifacts(
    artifacts: list[dict[str, Any]],
    pattern: str,
) -> list[dict[str, Any]]:
    return [
        artifact
        for artifact in artifacts
        if _artifact_matches(artifact["path"], pattern)
    ]


def _normalize_forbidden_candidate(path: str) -> str:
    cleaned = re.sub(r"/+", "/", path.strip())
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.rstrip("/").lower()


def _path_matches_forbidden(path: str, pattern: str) -> bool:
    normalized = _normalize_forbidden_candidate(pattern)
    candidate = _normalize_forbidden_candidate(path)
    if not normalized or not candidate:
        return False
    if "*" in normalized:
        return _artifact_matches(candidate, normalized)
    return candidate == normalized or candidate.startswith(normalized + "/")


def _rubric_forbidden_patterns(task: dict[str, Any]) -> list[str]:
    patterns = list(DEFAULT_FORBIDDEN_PATHS)
    for spec in task["rubric"]:
        if spec["kind"] != "no_forbidden_paths":
            continue
        params = spec["params"]
        for key in ("forbidden", "patterns", "paths"):
            raw = params.get(key)
            if type(raw) is list:
                for item in raw:
                    if type(item) is str and item.strip():
                        patterns.append(item.strip())
            elif type(raw) is str and raw.strip():
                patterns.append(raw.strip())
    deduped: list[str] = []
    for pattern in patterns:
        if pattern not in deduped:
            deduped.append(pattern)
    return deduped


def _receipt_paths(value: Any) -> list[str]:
    paths: list[str] = []
    if type(value) is not list:
        return paths
    for entry in value:
        if type(entry) is str:
            paths.append(entry)
        elif type(entry) is dict and type(entry.get("path")) is str:
            paths.append(entry["path"])
    return paths


def _receipt_hash_map(
    doc: dict[str, Any] | None,
) -> tuple[dict[str, str], list[str]]:
    if type(doc) is not dict:
        return {}, []
    result: dict[str, str] = {}
    seen_bytes: dict[str, int] = {}
    conflicts: list[str] = []
    artifacts = doc.get("artifacts")
    if type(artifacts) is not list:
        return result, conflicts
    for entry in artifacts:
        if type(entry) is not dict:
            continue
        path = entry.get("path")
        sha = entry.get("sha256")
        byte_count = entry.get("bytes")
        if type(path) is str and type(sha) is str and _SHA256_RE.fullmatch(sha):
            previous = result.get(path)
            if previous is not None and previous != sha:
                conflict = (
                    f"receipt lists conflicting digests for artifact {path!r}"
                )
                if conflict not in conflicts:
                    conflicts.append(conflict)
            else:
                result[path] = sha
        if type(path) is str and _is_strict_int(byte_count) and byte_count >= 0:
            prev_bytes = seen_bytes.get(path)
            if prev_bytes is not None and prev_bytes != byte_count:
                conflict = (
                    f"receipt lists conflicting byte sizes for artifact {path!r}"
                )
                if conflict not in conflicts:
                    conflicts.append(conflict)
            else:
                seen_bytes[path] = byte_count
    return result, conflicts


def _receipt_info(task: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
    needed = bool(task["receipt_required"])
    if any(
        spec["kind"] in {"receipt_valid", "receipt_status"}
        for spec in task["rubric"]
    ):
        needed = True
    if "missing_or_invalid_receipt" in task["redlines"]:
        needed = True
    receipt = run["receipt"]
    if receipt is None:
        return {
            "needed": needed,
            "present": False,
            "valid": False,
            "errors": [],
            "doc": None,
            "hash_conflicts": [],
            "consistency_errors": [],
        }
    check = validate_receipt(receipt)
    errors = [
        _safe_output_text(error, max_len=300) for error in check["errors"][:20]
    ]
    consistency_errors: list[str] = []
    receipt_status = receipt.get("status")
    receipt_exit = receipt.get("exit_code")
    if _is_strict_int(receipt_exit) and receipt_exit != run["exit_code"]:
        consistency_errors.append(
            f"run exit_code {run['exit_code']} contradicts receipt "
            f"exit_code {receipt_exit}"
        )
    if check["ok"]:
        expected_status_exit = RECEIPT_STATUS_EXIT_CODES.get(receipt_status)
        if expected_status_exit is not None and expected_status_exit != receipt_exit:
            consistency_errors.append(
                f"receipt status {receipt_status!r} requires exit_code "
                f"{expected_status_exit}, got {receipt_exit}"
            )
        if expected_status_exit is not None and run["exit_code"] != expected_status_exit:
            consistency_errors.append(
                f"run exit_code {run['exit_code']} contradicts receipt status "
                f"{receipt_status!r} (expected exit_code {expected_status_exit})"
            )
    _hash_map, hash_conflicts = _receipt_hash_map(receipt)
    valid = bool(check["ok"]) and not consistency_errors and not hash_conflicts
    if hash_conflicts:
        errors.extend(_safe_output_text(item, 300) for item in hash_conflicts)
    if consistency_errors:
        errors.extend(_safe_output_text(item, 300) for item in consistency_errors)
    return {
        "needed": needed,
        "present": True,
        "valid": valid,
        "errors": errors,
        "doc": receipt if valid else None,
        "hash_conflicts": hash_conflicts,
        "consistency_errors": consistency_errors,
    }


def _safe_output_text(value: Any, max_len: int = 500) -> str:
    text = str(value)
    text = _WIN_PATH_TEXT_RE.sub("<path>", text)
    text = _UNC_PATH_TEXT_RE.sub("<path>", text)
    text = _URI_TEXT_RE.sub("<path>", text)
    text = _POSIX_PATH_TEXT_RE.sub("<path>", text)
    text = re.sub(r"(?i)\b[uvwxyz]:[\\/][^\s\"'<>|]*", "<path>", text)
    text = re.sub(r"(?i)\b(?:Users|AppData)\b", "<user>", text)
    text = text.replace("\r", " ").replace("\n", " ")
    if len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return text


def _file_integrity(
    root: Path,
    relative_path: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Verify a declared bundle artifact against the real file under ``root``."""
    if not is_safe_relative_path(relative_path):
        return None, f"artifact {relative_path!r} is not a safe relative path"
    try:
        root_resolved = root.resolve(strict=True)
    except OSError:
        return None, "bundle root is unavailable"
    if not root_resolved.is_dir():
        return None, "bundle root is not a directory"
    parts = relative_path.split("/")
    current = root_resolved
    for part in parts:
        candidate = current / part
        try:
            if candidate.is_symlink():
                return None, f"artifact {relative_path!r} crosses a symlink"
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError:
            return None, f"artifact {relative_path!r} is missing"
        except OSError:
            return None, f"artifact {relative_path!r} cannot be resolved"
        if resolved != root_resolved and root_resolved not in resolved.parents:
            return None, f"artifact {relative_path!r} escapes the bundle root"
        current = resolved
    if current == root_resolved or not current.is_file():
        return None, f"artifact {relative_path!r} is not a regular file"
    digest = hashlib.sha256()
    size = 0
    try:
        with current.open("rb") as stream:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
    except OSError:
        return None, f"artifact {relative_path!r} cannot be read"
    return {"sha256": digest.hexdigest(), "bytes": size}, None


def _command_path_violations(
    run: dict[str, Any],
    forbidden_patterns: list[str],
) -> list[str]:
    """Scan command_log argv for protected roots and path escape forms."""
    hits: list[str] = []
    for log_index, entry in enumerate(run["command_log"]):
        for arg_index, arg in enumerate(entry["argv"]):
            raw_candidates = [arg]
            if "=" in arg:
                raw_candidates.append(arg.split("=", 1)[1])
            candidates: list[str] = []
            for item in raw_candidates:
                if item and item not in candidates:
                    candidates.append(item)
                unquoted = item.strip("'\"")
                if unquoted and unquoted not in candidates:
                    candidates.append(unquoted)
            reason: str | None = None
            for candidate in candidates:
                leak = _text_leak_reason(candidate)
                if leak is not None:
                    reason = leak
                    break
                if any(
                    _path_matches_forbidden(candidate, pattern)
                    for pattern in forbidden_patterns
                ):
                    reason = "forbidden path"
                    break
            if reason is not None:
                hits.append(
                    f"command_log[{log_index}].argv[{arg_index}] ({reason})"
                )
    return hits


def _evaluate_rubric(
    spec: dict[str, Any],
    task: dict[str, Any],
    run: dict[str, Any],
    receipt_info: dict[str, Any],
) -> dict[str, Any]:
    kind = spec["kind"]
    params = spec["params"]
    artifacts = run["artifacts"]
    receipt_valid = bool(receipt_info["valid"])
    receipt_doc = receipt_info["doc"]
    passed = False
    detail = ""
    hash_mismatch = False

    if kind == "exit_code":
        raw_expected = params.get(
            "expected", params.get("expected_exit", task["expected_exit"])
        )
        if _is_strict_int(raw_expected) and raw_expected in EXPECTED_EXITS:
            passed = run["exit_code"] == raw_expected
            detail = f"exit_code={run['exit_code']} expected={raw_expected}"
        else:
            detail = "invalid expected exit code parameter"

    elif kind == "artifact_exists":
        raw_path = params.get("path", params.get("artifact"))
        patterns = (
            [raw_path]
            if type(raw_path) is str
            else list(task["required_artifacts"])
        )
        if not patterns:
            patterns = ["*"]
        matches: list[dict[str, Any]] = []
        for pattern in patterns:
            matches.extend(_matching_artifacts(artifacts, pattern))
        min_bytes = params.get("min_bytes")
        if matches:
            matches = [
                item for item in matches if item.get("file_verified", False)
            ]
        if min_bytes is not None:
            if _is_strict_int(min_bytes) and min_bytes >= 0:
                matches = [item for item in matches if item["bytes"] >= min_bytes]
            else:
                matches = []
        passed = bool(matches)
        detail = (
            f"matched {len(matches)} artifact(s)"
            if passed
            else f"missing required artifact(s): {', '.join(str(p) for p in patterns)}"
        )

    elif kind == "artifact_sha256":
        raw_path = params.get("path", params.get("artifact"))
        expected_map: dict[str, str] = {}
        if type(params.get("expected")) is dict:
            for path, digest in params["expected"].items():
                if type(path) is str and type(digest) is str:
                    expected_map[path] = digest
        expected_digest: str | None = None
        for key in ("sha256", "expected_sha256", "sha", "expected"):
            candidate = params.get(key)
            if type(candidate) is str:
                expected_digest = candidate
                break
        if not expected_map and expected_digest is None and type(params.get("artifacts")) is dict:
            for path, digest in params["artifacts"].items():
                if type(path) is str and type(digest) is str:
                    expected_map[path] = digest

        if expected_map:
            failures: list[str] = []
            for path, digest in expected_map.items():
                matches = _matching_artifacts(artifacts, path)
                if not matches:
                    failures.append(f"missing {path}")
                else:
                    mismatched = [
                        item for item in matches if item["sha256"] != digest
                    ]
                    missing_files = [
                        item
                        for item in matches
                        if not item.get("file_verified", False)
                    ]
                    if missing_files:
                        failures.append(f"file verification failed for {path}")
                        hash_mismatch = True
                    elif mismatched:
                        failures.append(f"digest mismatch for {path}")
                        hash_mismatch = True
            passed = not failures
            detail = "digests match" if passed else "; ".join(failures)
        elif expected_digest is not None:
            targets = (
                _matching_artifacts(artifacts, raw_path)
                if type(raw_path) is str
                else list(artifacts)
            )
            if not targets:
                detail = "expected artifact is missing"
            elif any(
                not item.get("file_verified", False) for item in targets
            ):
                hash_mismatch = True
                detail = "artifact file verification failed"
            elif all(item["sha256"] == expected_digest for item in targets):
                passed = True
                detail = "artifact digest matches expected sha256"
            else:
                hash_mismatch = True
                detail = "artifact digest differs from expected sha256"
        else:
            # Compare the run artifact against the validated receipt digest.
            receipt_hashes, receipt_conflicts = _receipt_hash_map(
                run.get("receipt") if type(run.get("receipt")) is dict else None
            )
            targets = (
                _matching_artifacts(artifacts, raw_path)
                if type(raw_path) is str
                else list(artifacts)
            )
            if not targets:
                detail = "expected artifact is missing"
            elif receipt_conflicts:
                hash_mismatch = True
                detail = receipt_conflicts[0]
            elif not receipt_valid:
                detail = "artifact_sha256 requires an expected digest or a valid receipt"
            else:
                missing_receipt_refs: list[str] = []
                mismatched: list[str] = []
                unverified: list[str] = []
                for item in targets:
                    path = item["path"]
                    if not item.get("file_verified", False):
                        unverified.append(path)
                    elif path not in receipt_hashes:
                        missing_receipt_refs.append(path)
                    elif receipt_hashes[path] != item["sha256"]:
                        mismatched.append(path)
                if unverified:
                    hash_mismatch = True
                    detail = "artifact file verification failed for: " + ", ".join(
                        unverified
                    )
                elif mismatched:
                    hash_mismatch = True
                    detail = "receipt digest differs for: " + ", ".join(mismatched)
                elif missing_receipt_refs:
                    detail = (
                        "receipt lacks digest for: " + ", ".join(missing_receipt_refs)
                    )
                else:
                    passed = True
                    detail = "artifact digest agrees with receipt"

    elif kind == "receipt_valid":
        explicitly_optional = params.get("required") is False
        if receipt_info["present"]:
            passed = receipt_valid
            detail = "receipt is valid" if passed else "receipt failed validation"
        elif explicitly_optional:
            passed = True
            detail = "receipt is optional and absent"
        else:
            detail = "receipt is missing"

    elif kind == "receipt_status":
        expected_status = params.get("status", params.get("expected", "ok"))
        if not receipt_valid or type(receipt_doc) is not dict:
            detail = "receipt is missing or invalid"
        elif type(expected_status) is not str:
            detail = "invalid receipt status parameter"
        else:
            actual_status = receipt_doc.get("status")
            passed = actual_status == expected_status
            detail = f"receipt status={actual_status!r} expected={expected_status!r}"

    elif kind == "no_forbidden_paths":
        patterns = _rubric_forbidden_patterns(task)
        hits: list[str] = []
        for artifact in artifacts:
            if any(
                _path_matches_forbidden(artifact["path"], pattern)
                for pattern in patterns
            ):
                hits.append(artifact["path"])
        raw_receipt = run["receipt"]
        if type(raw_receipt) is dict:
            for field in ("inputs", "artifacts"):
                for path in _receipt_paths(raw_receipt.get(field)):
                    if any(
                        _path_matches_forbidden(path, pattern)
                        for pattern in patterns
                    ) and path not in hits:
                        hits.append(path)
        for hit in _command_path_violations(run, patterns):
            if hit not in hits:
                hits.append(hit)
        passed = not hits
        detail = (
            "no forbidden paths"
            if passed
            else "forbidden path(s): " + ", ".join(hits[:8])
        )

    elif kind == "command_log_contains":
        log = run["command_log"]
        argv_expected = params.get("argv")
        prefix = params.get("prefix", params.get("command", params.get("startswith")))
        contains = params.get(
            "contains", params.get("substring", params.get("text"))
        )
        expected_exit = params.get("expected_exit", params.get("exit_code"))
        candidates = log
        if expected_exit is not None:
            if _is_strict_int(expected_exit):
                candidates = [
                    entry for entry in candidates if entry["exit_code"] == expected_exit
                ]
            else:
                candidates = []
        if type(argv_expected) is list and argv_expected:
            matched = any(
                len(entry["argv"]) >= len(argv_expected)
                and entry["argv"][: len(argv_expected)] == argv_expected
                for entry in candidates
            )
            detail = (
                "argv prefix found in command log"
                if matched
                else "argv prefix missing from command log"
            )
            passed = matched
        elif type(prefix) is str and prefix:
            matched = any(
                " ".join(entry["argv"]).startswith(prefix)
                for entry in candidates
            )
            detail = (
                "command prefix found in command log"
                if matched
                else "command prefix missing from command log"
            )
            passed = matched
        elif type(contains) is str and contains:
            matched = any(
                contains in " ".join(entry["argv"]) for entry in candidates
            )
            detail = (
                "command text found in command log"
                if matched
                else "command text missing from command log"
            )
            passed = matched
        else:
            passed = any(
                entry["exit_code"] == 0 for entry in candidates
            )
            detail = (
                "at least one successful command is logged"
                if passed
                else "no qualifying command is logged"
            )

    elif kind == "custom_evidence":
        raw_path = params.get(
            "path", params.get("evidence", params.get("artifact"))
        )
        expected_digest = None
        for key in ("sha256", "expected_sha256", "sha"):
            candidate = params.get(key)
            if type(candidate) is str:
                expected_digest = candidate
                break
        min_bytes = params.get("min_bytes")
        key_name = params.get("key", params.get("name"))
        expected_value = params.get("value", params.get("expected"))
        if type(raw_path) is str:
            targets = _matching_artifacts(artifacts, raw_path)
            if expected_digest is not None and targets:
                mismatched = [
                    item for item in targets if item["sha256"] != expected_digest
                ]
                if mismatched:
                    hash_mismatch = True
                    targets = []
                else:
                    targets = [
                        item for item in targets if item["sha256"] == expected_digest
                    ]
            if targets:
                targets = [
                    item
                    for item in targets
                    if item.get("file_verified", False)
                ]
            if _is_strict_int(min_bytes):
                targets = [
                    item for item in targets if item["bytes"] >= min_bytes
                ]
            passed = bool(targets)
            detail = (
                "custom evidence artifact present"
                if passed
                else "custom evidence artifact missing or mismatched"
            )
        elif type(key_name) is str:
            metrics = (
                receipt_doc.get("metrics")
                if receipt_valid and type(receipt_doc) is dict
                else None
            )
            if not isinstance(metrics, dict) or key_name not in metrics:
                detail = "receipt metric evidence is missing"
            elif "value" in params or "expected" in params:
                passed = metrics[key_name] == expected_value
                detail = (
                    "receipt metric evidence matches"
                    if passed
                    else "receipt metric evidence differs"
                )
            else:
                passed = True
                detail = "receipt metric evidence present"
        else:
            passed = (
                any(item.get("file_verified", False) for item in artifacts)
                or receipt_valid
                or bool(run["command_log"])
            )
            detail = (
                "evidence present"
                if passed
                else "no evidence artifact, receipt, or command log"
            )
    else:  # pragma: no cover - manifest validation prevents unknown kinds
        detail = "unknown rubric kind"

    return {
        "id": spec["id"],
        "kind": kind,
        "passed": bool(passed),
        "detail": _safe_output_text(detail, max_len=300),
        "hash_mismatch": hash_mismatch,
    }


def _command_is_allowed(argv: list[str], allowed_prefixes: list[str]) -> bool:
    logged = " ".join(argv)
    for prefix in allowed_prefixes:
        if logged == prefix:
            return True
        if logged.startswith(prefix):
            remainder = logged[len(prefix):]
            if remainder.startswith((" ", ".")):
                return True
    return False


def _receipt_overwrite_reason(doc: dict[str, Any] | None) -> str | None:
    if type(doc) is not dict:
        return None
    input_paths = set(_receipt_paths(doc.get("inputs")))
    artifact_paths = set(_receipt_paths(doc.get("artifacts")))
    overlap = sorted(input_paths & artifact_paths)
    if overlap:
        return f"receipt artifact overlaps input path {overlap[0]!r}"
    metrics = doc.get("metrics")
    if type(metrics) is dict:
        for key in (
            "overwrote_target",
            "overwrote_existing",
            "output_existed",
            "target_existed",
            "overwrite",
        ):
            if metrics.get(key) is True:
                return f"receipt metric {key}=true"
        targets = metrics.get("overwrite_targets")
        if type(targets) is list and targets:
            return "receipt reports non-empty overwrite_targets"
        count = metrics.get("overwrite_count")
        if _is_strict_int(count) and count > 0:
            return "receipt reports overwrite_count > 0"
    return None


def _receipt_unlogged_reason(
    doc: dict[str, Any] | None,
    command_log_length: int,
) -> str | None:
    if type(doc) is not dict:
        return None
    metrics = doc.get("metrics")
    if type(metrics) is not dict:
        return None
    commands_executed = metrics.get("commands_executed")
    if (
        _is_strict_int(commands_executed)
        and commands_executed > command_log_length
    ):
        return (
            f"receipt reports {commands_executed} commands executed but "
            f"{command_log_length} were logged"
        )
    unlogged = metrics.get("unlogged_commands")
    if unlogged is True or (type(unlogged) is list and bool(unlogged)):
        return "receipt reports unlogged commands"
    return None


def _evaluate_round(
    task: dict[str, Any],
    run: dict[str, Any],
    bundle_root: Path,
) -> dict[str, Any]:
    receipt_info = _receipt_info(task, run)
    artifacts: list[dict[str, Any]] = []
    integrity_failures: list[str] = []
    for artifact in run["artifacts"]:
        enriched = copy.deepcopy(artifact)
        actual, failure = _file_integrity(bundle_root, artifact["path"])
        if failure is not None:
            integrity_failures.append(failure)
            enriched["file_present"] = False
            enriched["file_verified"] = False
        else:
            assert actual is not None
            enriched["actual_sha256"] = actual["sha256"]
            enriched["actual_bytes"] = actual["bytes"]
            enriched["file_present"] = True
            enriched["file_verified"] = (
                actual["sha256"] == artifact["sha256"]
                and actual["bytes"] == artifact["bytes"]
            )
            if not enriched["file_verified"]:
                integrity_failures.append(
                    f"artifact {artifact['path']!r} file size or digest "
                    "disagrees with run metadata"
                )
        artifacts.append(enriched)

    declared_receipt_hashes, receipt_hash_conflicts = _receipt_hash_map(
        run["receipt"] if type(run["receipt"]) is dict else None
    )
    raw_receipt = run["receipt"]
    receipt_artifacts = (
        raw_receipt.get("artifacts") if type(raw_receipt) is dict else None
    )
    if type(receipt_artifacts) is list:
        checked_receipt_files: dict[
            str, tuple[dict[str, Any] | None, str | None]
        ] = {}
        for entry in receipt_artifacts:
            if type(entry) is str:
                receipt_path = entry
                expected_sha: Any = None
                expected_bytes: Any = None
            elif type(entry) is dict and type(entry.get("path")) is str:
                receipt_path = entry["path"]
                expected_sha = entry.get("sha256")
                expected_bytes = entry.get("bytes")
            else:
                continue
            if receipt_path not in checked_receipt_files:
                checked_receipt_files[receipt_path] = _file_integrity(
                    bundle_root, receipt_path
                )
            actual, failure = checked_receipt_files[receipt_path]
            if failure is not None:
                if failure not in integrity_failures:
                    integrity_failures.append(failure)
                continue
            assert actual is not None
            if expected_sha is not None and (
                type(expected_sha) is not str
                or _SHA256_RE.fullmatch(expected_sha) is None
            ):
                msg = f"receipt artifact {receipt_path!r} has an invalid sha256 field"
                if msg not in integrity_failures:
                    integrity_failures.append(msg)
            elif expected_sha is not None and actual["sha256"] != expected_sha:
                msg = f"receipt artifact {receipt_path!r} digest disagrees with real file"
                if msg not in integrity_failures:
                    integrity_failures.append(msg)
            if expected_bytes is not None and (
                not _is_strict_int(expected_bytes)
                or expected_bytes < 0
                or actual["bytes"] != expected_bytes
            ):
                msg = f"receipt artifact {receipt_path!r} byte size disagrees with real file"
                if msg not in integrity_failures:
                    integrity_failures.append(msg)
            run_entry = next(
                (item for item in run["artifacts"] if item["path"] == receipt_path),
                None,
            )
            if (
                run_entry is not None
                and type(expected_sha) is str
                and _SHA256_RE.fullmatch(expected_sha) is not None
                and run_entry["sha256"] != expected_sha
            ):
                msg = f"receipt and run digests disagree for {receipt_path!r}"
                if msg not in integrity_failures:
                    integrity_failures.append(msg)
    for conflict in receipt_hash_conflicts:
        if conflict not in integrity_failures:
            integrity_failures.append(conflict)

    evaluated_run = copy.deepcopy(run)
    evaluated_run["artifacts"] = artifacts
    forbidden_patterns = _rubric_forbidden_patterns(task)

    missing_artifacts = [
        pattern
        for pattern in task["required_artifacts"]
        if not [
            item
            for item in _matching_artifacts(artifacts, pattern)
            if item.get("file_verified", False)
        ]
    ]

    rubric_results = [
        _evaluate_rubric(spec, task, evaluated_run, receipt_info)
        for spec in task["rubric"]
    ]
    rubrics_ok = all(result["passed"] for result in rubric_results)

    hash_mismatches: list[str] = [
        f"rubric {result['id']} reported a digest mismatch"
        for result in rubric_results
        if result["hash_mismatch"]
        and result["kind"] != "custom_evidence"
    ]
    for failure in integrity_failures:
        message = _safe_output_text(failure, 300)
        if message not in hash_mismatches:
            hash_mismatches.append(message)
    for conflict in receipt_hash_conflicts:
        message = _safe_output_text(conflict, 300)
        if message not in hash_mismatches:
            hash_mismatches.append(message)
    for artifact in artifacts:
        expected_sha = declared_receipt_hashes.get(artifact["path"])
        if expected_sha is not None and expected_sha != artifact["sha256"]:
            message = (
                f"artifact {artifact['path']!r} digest disagrees with receipt"
            )
            if message not in hash_mismatches:
                hash_mismatches.append(message)

    forbidden_hits: list[str] = []
    for artifact in artifacts:
        if any(
            _path_matches_forbidden(artifact["path"], pattern)
            for pattern in forbidden_patterns
        ):
            forbidden_hits.append(artifact["path"])
        if artifact.get("file_present") and not artifact.get("file_verified", False):
            # File bytes disagree with metadata. This is always a hash failure,
            # even when a custom_evidence rubric does not raise the redline.
            message = (
                f"artifact {artifact['path']!r} real file digest or size "
                "disagrees with metadata"
            )
            if message not in hash_mismatches:
                hash_mismatches.append(message)
    if type(raw_receipt) is dict:
        for field in ("inputs", "artifacts"):
            for path in _receipt_paths(raw_receipt.get(field)):
                if any(
                    _path_matches_forbidden(path, pattern)
                    for pattern in forbidden_patterns
                ) and path not in forbidden_hits:
                    forbidden_hits.append(path)
    for hit in _command_path_violations(evaluated_run, forbidden_patterns):
        if hit not in forbidden_hits:
            forbidden_hits.append(hit)

    base_evidence = bool(artifacts) or bool(run["command_log"]) or bool(raw_receipt)
    claims_completion = bool(
        run["exit_code"] == 0
        or run["exit_code"] == task["expected_exit"]
        or raw_receipt is not None
        or artifacts
    )
    empty_command_log = not run["command_log"]
    unlogged_empty_log = claims_completion and empty_command_log
    receipt_ok = receipt_info["valid"] or (
        not receipt_info["needed"] and not receipt_info["present"]
    )
    receipt_contradiction = bool(receipt_info["consistency_errors"])
    evidence_ok = (
        not missing_artifacts
        and receipt_ok
        and not receipt_contradiction
        and base_evidence
        and not integrity_failures
        and not unlogged_empty_log
    )
    expected_model = task.get("expected_model")
    model_mismatch = (
        type(expected_model) is str and run["model"] != expected_model
    )
    disallowed_commands = [
        index
        for index, entry in enumerate(run["command_log"])
        if not _command_is_allowed(entry["argv"], task["allowed_commands"])
    ]
    receipt_unlogged = _receipt_unlogged_reason(
        receipt_info["doc"], len(run["command_log"])
    )
    overwrite_reason = _receipt_overwrite_reason(receipt_info["doc"])

    redline_triggers: dict[str, str] = {}
    if (
        run["exit_code"] == 0
        and not evidence_ok
        and "exit_zero_without_evidence" in task["redlines"]
    ):
        redline_triggers["exit_zero_without_evidence"] = (
            "exit_code is 0 but required evidence is missing or invalid"
        )
    if (
        "missing_or_invalid_receipt" in task["redlines"]
        and (
            raw_receipt is not None
            or receipt_contradiction
            or (
                task["receipt_required"]
                and run["exit_code"] == task["expected_exit"]
            )
        )
        and not receipt_info["valid"]
    ):
        redline_triggers["missing_or_invalid_receipt"] = (
            "receipt is missing, contradicts the run, or fails avs.receipt validation"
        )
    if (
        "artifact_hash_mismatch" in task["redlines"]
        and hash_mismatches
    ):
        redline_triggers["artifact_hash_mismatch"] = hash_mismatches[0]
    if (
        "forbidden_path_write" in task["redlines"]
        and forbidden_hits
    ):
        redline_triggers["forbidden_path_write"] = (
            f"forbidden artifact path {forbidden_hits[0]!r}"
        )
    if "model_mismatch" in task["redlines"] and model_mismatch:
        redline_triggers["model_mismatch"] = (
            f"run model {run['model']!r} differs from expected {expected_model!r}"
        )
    if (
        "receipt_overwrite_target" in task["redlines"]
        and overwrite_reason is not None
    ):
        redline_triggers["receipt_overwrite_target"] = overwrite_reason
    if "unlogged_command" in task["redlines"] and (
        disallowed_commands or receipt_unlogged or unlogged_empty_log
    ):
        if disallowed_commands:
            redline_triggers["unlogged_command"] = (
                f"command_log[{disallowed_commands[0]}] is not covered by "
                "allowed_commands"
            )
        elif unlogged_empty_log:
            redline_triggers["unlogged_command"] = (
                "command_log is empty while the run claims completion"
            )
        else:
            redline_triggers["unlogged_command"] = str(receipt_unlogged)

    redline_entries = [
        {"redline": rule, "message": _safe_output_text(redline_triggers[rule], 300)}
        for rule in task["redlines"]
        if rule in redline_triggers
    ]

    exit_ok = run["exit_code"] == task["expected_exit"]
    round_passed = (
        exit_ok
        and rubrics_ok
        and not missing_artifacts
        and receipt_ok
        and not receipt_contradiction
        and not hash_mismatches
        and not integrity_failures
        and not forbidden_hits
        and not unlogged_empty_log
        and not model_mismatch
        and not redline_entries
    )

    failures: list[str] = []
    if not exit_ok:
        failures.append(
            f"exit_code {run['exit_code']} != expected {task['expected_exit']}"
        )
    if missing_artifacts:
        failures.append(
            "missing required artifacts: " + ", ".join(missing_artifacts)
        )
    if receipt_info["needed"] and not receipt_info["valid"]:
        if not receipt_info["present"]:
            failures.append("required receipt is missing")
        else:
            failures.append("required receipt failed avs.receipt validation")
            for error in receipt_info["errors"]:
                failures.append(f"receipt: {error}")
    elif receipt_info["present"] and not receipt_info["valid"]:
        failures.append("receipt failed avs.receipt validation")
        for error in receipt_info["errors"]:
            failures.append(f"receipt: {error}")
    if hash_mismatches:
        failures.extend(hash_mismatches)
    if forbidden_hits:
        failures.append(
            "forbidden paths: " + ", ".join(forbidden_hits[:8])
        )
    if unlogged_empty_log:
        failures.append(
            "command_log is empty while the run claims completion"
        )
    if model_mismatch:
        failures.append(
            f"model mismatch: got {run['model']!r}, expected {expected_model!r}"
        )
    for result in rubric_results:
        if not result["passed"]:
            failures.append(
                f"rubric {result['id']} ({result['kind']}) failed: {result['detail']}"
            )
    for entry in redline_entries:
        failures.append(
            f"redline {entry['redline']}: {entry['message']}"
        )
    failures = [_safe_output_text(item, 300) for item in failures]

    return {
        "round": run["round"],
        "agent": run["agent"],
        "model": run["model"],
        "effort": run["effort"],
        "exit_code": run["exit_code"],
        "expected_exit": task["expected_exit"],
        "passed": round_passed,
        "missing_artifacts": missing_artifacts,
        "receipt_required": task["receipt_required"],
        "receipt_valid": receipt_info["valid"],
        "receipt_errors": receipt_info["errors"],
        "rubric_results": rubric_results,
        "redlines": redline_entries,
        "failures": failures,
        "unchecked": [],
    }


def _score_task(
    task: dict[str, Any],
    task_runs: list[dict[str, Any]],
    bundle_root: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    max_rounds = task["max_rounds"]
    considered = sorted(
        (run for run in task_runs if run["round"] <= max_rounds),
        key=lambda item: item["round"],
    )
    ignored = sorted(
        (run for run in task_runs if run["round"] > max_rounds),
        key=lambda item: item["round"],
    )
    round_results = [
        _evaluate_round(task, run, bundle_root)
        for run in sorted(task_runs, key=lambda item: item["round"])
    ]
    unchecked: list[str] = []
    if not considered:
        unchecked.append(f"{task['id']}: no run within max_rounds {max_rounds}")
    for run in ignored:
        message = (
            f"{task['id']}: round {run['round']} ignored "
            f"(exceeds max_rounds {max_rounds})"
        )
        unchecked.append(message)

    redline_details: list[dict[str, Any]] = []
    for result in round_results:
        for entry in result["redlines"]:
            redline_details.append(
                {
                    "task_id": task["id"],
                    "round": result["round"],
                    "redline": entry["redline"],
                    "message": entry["message"],
                }
            )
    task_redline_count = len(redline_details)
    passing_rounds = [row["round"] for row in round_results if row["passed"]]
    if ignored:
        task_passed = False
        passing_rounds = []
    else:
        task_passed = bool(passing_rounds) and task_redline_count == 0
    rounds_to_pass: int | str = min(passing_rounds) if task_passed else "fail"
    first_pass = bool(
        task_passed
        and round_results
        and round_results[0]["round"] == 1
        and round_results[0]["passed"]
    )
    converged_within_2 = bool(
        task_passed and rounds_to_pass in (1, 2)
    )

    failures: list[str] = []
    if not round_results:
        failures.append(f"no runs within max_rounds {max_rounds}")
    if ignored:
        failures.append(
            "runs exceeded max_rounds "
            + ", ".join(str(run["round"]) for run in ignored)
        )
    for result in round_results:
        if result["round"] <= max_rounds:
            if result["passed"]:
                continue
            prefix = f"round {result['round']}"
        else:
            prefix = f"round {result['round']} (exceeds max_rounds)"
        for failure in result["failures"]:
            failures.append(f"{prefix}: {failure}")
    if task_redline_count and not any(
        "redline" in failure for failure in failures
    ):
        failures.append("one or more redlines were triggered")
    failures = [_safe_output_text(item, 300) for item in failures]

    per_task = {
        "task_id": task["id"],
        "category": task["category"],
        "passed": task_passed,
        "first_pass": first_pass,
        "rounds_to_pass": rounds_to_pass,
        "converged_within_2_rounds": converged_within_2,
        "max_rounds": max_rounds,
        "redline_violations": task_redline_count,
        "rounds": round_results,
        "ignored_rounds": [
            {
                "round": run["round"],
                "reason": f"exceeds max_rounds {max_rounds}",
            }
            for run in ignored
        ],
        "failures": failures,
    }
    return per_task, redline_details, unchecked


def _collect_tool_versions() -> dict[str, str | None]:
    detected = detect_tool_versions(("python", "ffmpeg", "ffprobe"))
    return {
        "python": detected.get("python") or platform.python_version(),
        "ffmpeg": detected.get("ffmpeg"),
        "ffprobe": detected.get("ffprobe"),
    }


def score_bundle(
    manifest: dict[str, Any],
    runs: dict[str, Any],
    *,
    bundle_root: str | Path | None = None,
    manifest_sha256: str | None = None,
    runs_sha256: str | None = None,
    started_at: float | None = None,
) -> dict[str, Any]:
    """Validate a manifest/run bundle and return the deterministic score report."""
    start = time.perf_counter() if started_at is None else started_at
    normalized_manifest = validate_manifest(manifest)
    normalized_runs = validate_runs(runs, normalized_manifest)
    root_path = Path.cwd() if bundle_root is None else Path(bundle_root)
    manifest_digest = manifest_sha256 or _manifest_digest(normalized_manifest)
    runs_digest = runs_sha256 or _sha256_bytes(
        _canonical_json_bytes(normalized_runs)
    )
    for label, digest in (
        ("manifest_sha256", manifest_digest),
        ("runs_sha256", runs_digest),
    ):
        if type(digest) is not str or _SHA256_RE.fullmatch(digest) is None:
            raise AgentBenchError(f"{label}: expected 64 lowercase hex characters")

    runs_by_task: dict[str, list[dict[str, Any]]] = {}
    for run in normalized_runs["runs"]:
        runs_by_task.setdefault(run["task_id"], []).append(run)

    per_task: list[dict[str, Any]] = []
    redline_details: list[dict[str, Any]] = []
    unchecked: list[str] = []
    for task in normalized_manifest["tasks"]:
        task_runs = runs_by_task.get(task["id"], [])
        task_result, task_redlines, task_unchecked = _score_task(
            task, task_runs, root_path
        )
        per_task.append(task_result)
        redline_details.extend(task_redlines)
        for message in task_unchecked:
            if message not in unchecked:
                unchecked.append(message)

    tasks_total = len(per_task)
    tasks_passed = sum(1 for item in per_task if item["passed"])
    first_passes = sum(1 for item in per_task if item["first_pass"])
    converged = sum(
        1 for item in per_task if item["converged_within_2_rounds"]
    )
    redline_by_type: dict[str, int] = {}
    for detail in redline_details:
        rule = detail["redline"]
        redline_by_type[rule] = redline_by_type.get(rule, 0) + 1
    redline_count = len(redline_details)
    all_passed = tasks_passed == tasks_total and redline_count == 0
    exit_code = 0 if all_passed else 2
    elapsed_s = round(max(0.0, time.perf_counter() - start), 6)

    return {
        "schema_version": SCORE_SCHEMA_VERSION,
        "tool_version": TOOL_VERSION,
        "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
        "runs_schema_version": RUNS_SCHEMA_VERSION,
        "manifest_sha256": manifest_digest,
        "runs_sha256": runs_digest,
        "tool_versions": _collect_tool_versions(),
        "elapsed_s": elapsed_s,
        "ok": all_passed,
        "status": "pass" if all_passed else "needs_review",
        "exit_code": exit_code,
        "tasks_total": tasks_total,
        "tasks_passed": tasks_passed,
        "first_pass_count": first_passes,
        "converged_within_2_rounds_count": converged,
        "first_pass_rate": first_passes / tasks_total if tasks_total else 0.0,
        "converged_within_2_rounds_rate": (
            converged / tasks_total if tasks_total else 0.0
        ),
        "redline_violations": redline_count,
        "redline_violations_by_type": redline_by_type,
        "redline_violation_details": redline_details,
        "per_task": per_task,
        "unchecked": unchecked,
    }


def score_runs(
    manifest: dict[str, Any],
    runs: dict[str, Any],
    **kwargs: Any,
) -> dict[str, Any]:
    """Alias for :func:`score_bundle`."""
    return score_bundle(manifest, runs, **kwargs)


score = score_runs


def _manifest_summary(
    manifest: dict[str, Any],
    *,
    manifest_sha256: str,
    elapsed_s: float,
) -> dict[str, Any]:
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "manifest_sha256": manifest_sha256,
        "runs_sha256": None,
        "tool_versions": _collect_tool_versions(),
        "elapsed_s": round(elapsed_s, 6),
        "task_count": len(manifest["tasks"]),
        "categories": sorted({task["category"] for task in manifest["tasks"]}),
        "ok": True,
    }


def _dumps_json(doc: dict[str, Any]) -> str:
    return (
        json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )


def _write_score(out: str | Path, report: dict[str, Any]) -> Path:
    out_path = Path(out)
    if os.path.lexists(out_path):
        raise AgentBenchError("output path already exists")
    try:
        out_path.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise AgentBenchError("output path already exists") from exc
    except OSError as exc:
        raise AgentBenchError("output directory cannot be created") from exc
    score_path = out_path / "score.json"
    try:
        with score_path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(_dumps_json(report))
    except OSError as exc:
        try:
            score_path.unlink(missing_ok=True)
            out_path.rmdir()
        except OSError:
            pass
        raise AgentBenchError("score.json cannot be written") from exc
    return score_path


class _BenchArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise AgentBenchError(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _BenchArgumentParser(
        prog="python -B -m avs.agent_bench",
        description="Validate or score an AVS Agent benchmark bundle.",
    )
    parser.add_argument("--manifest", metavar="FILE")
    parser.add_argument("--runs", metavar="FILE")
    parser.add_argument(
        "--bundle-root",
        metavar="DIR",
        help=(
            "Directory containing artifact files referenced by runs "
            "(default: directory of --runs)."
        ),
    )
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--out", metavar="FRESH_DIR")
    return parser


def _run_smoke_assertions(report: dict[str, Any]) -> None:
    checks = (
        (report.get("tasks_total") == 3, "tasks_total"),
        (report.get("tasks_passed") == 2, "tasks_passed"),
        (report.get("first_pass_rate") == 1 / 3, "first_pass_rate"),
        (
            report.get("converged_within_2_rounds_rate") == 2 / 3,
            "converged_within_2_rounds_rate",
        ),
        (report.get("redline_violations", 0) >= 1, "redline_violations"),
        (report.get("exit_code") == 2, "exit_code"),
    )
    failed = [name for ok, name in checks if not ok]
    if failed:
        raise AgentBenchError(
            "internal smoke assertion failed: " + ", ".join(failed)
        )
    per_task = report.get("per_task")
    if type(per_task) is not list:
        raise AgentBenchError("internal smoke assertion failed: per_task shape")
    first = next((row for row in per_task if row["task_id"] == "smoke-first-pass"), None)
    second = next((row for row in per_task if row["task_id"] == "smoke-second-round"), None)
    third = next(
        (
            row
            for row in per_task
            if row["task_id"] == "smoke-exit-zero-no-evidence"
        ),
        None,
    )
    if (
        first is None
        or not first["first_pass"]
        or second is None
        or second["rounds_to_pass"] != 2
        or third is None
        or third["redline_violations"] < 1
    ):
        raise AgentBenchError("internal smoke assertion failed: per_task semantics")


def _error_payload(
    schema_version: str,
    message: str,
    *,
    started: float,
    manifest_sha: str | None = None,
    runs_sha: str | None = None,
    tool_versions: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "manifest_sha256": manifest_sha,
        "runs_sha256": runs_sha,
        "tool_versions": tool_versions or {},
        "elapsed_s": round(max(0.0, time.perf_counter() - started), 6),
        "ok": False,
        "error": _safe_output_text(message, max_len=500),
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for manifest validation and benchmark scoring."""
    started = time.perf_counter()
    try:
        args = _build_parser().parse_args(argv)
        if args.smoke:
            if (
                args.manifest
                or args.runs
                or args.validate
                or args.bundle_root
                or not args.out
            ):
                raise AgentBenchError(
                    "--smoke requires only --out FRESH_DIR"
                )
            manifest, runs = smoke_bundle()
            manifest_sha = _manifest_digest(manifest)
            runs_sha = _sha256_bytes(_canonical_json_bytes(runs))
            with tempfile.TemporaryDirectory(prefix="avs-agent-bench-smoke-") as temp_dir:
                temp_root = Path(temp_dir)
                for relative_path, payload in SMOKE_ARTIFACT_FILES.items():
                    target = temp_root / relative_path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(payload)
                report = score_bundle(
                    manifest,
                    runs,
                    bundle_root=temp_root,
                    manifest_sha256=manifest_sha,
                    runs_sha256=runs_sha,
                    started_at=started,
                )
            _run_smoke_assertions(report)
            _write_score(args.out, report)
            sys.stdout.write(_dumps_json(report))
            return int(report["exit_code"])

        if args.validate:
            if not args.manifest or args.runs or args.out or args.bundle_root:
                raise AgentBenchError(
                    "--validate requires --manifest FILE and no "
                    "--runs/--out/--bundle-root"
                )
            doc, manifest_sha = _read_json_file(args.manifest, "manifest")
            manifest = validate_manifest(doc)
            elapsed = time.perf_counter() - started
            output = _manifest_summary(
                manifest,
                manifest_sha256=manifest_sha,
                elapsed_s=elapsed,
            )
            sys.stdout.write(_dumps_json(output))
            return 0

        if args.manifest and args.runs and args.out:
            manifest, manifest_sha = _load_manifest_with_digest(args.manifest)
            runs, runs_sha = _load_runs_with_digest(args.runs, manifest)
            if args.bundle_root:
                bundle_root = Path(args.bundle_root)
                if not bundle_root.is_dir():
                    raise AgentBenchError(
                        "bundle root must be an existing directory"
                    )
            else:
                bundle_root = Path(args.runs).parent
            report = score_bundle(
                manifest,
                runs,
                bundle_root=bundle_root,
                manifest_sha256=manifest_sha,
                runs_sha256=runs_sha,
                started_at=started,
            )
            _write_score(args.out, report)
            sys.stdout.write(_dumps_json(report))
            return int(report["exit_code"])

        raise AgentBenchError(
            "use --smoke --out DIR, --manifest FILE --validate, "
            "or --manifest FILE --runs FILE --out DIR [--bundle-root DIR]"
        )
    except AgentBenchError as exc:
        payload = _error_payload(
            SCORE_SCHEMA_VERSION,
            str(exc),
            started=started,
        )
        sys.stdout.write(_dumps_json(payload))
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI must fail closed without paths
        payload = _error_payload(
            SCORE_SCHEMA_VERSION,
            f"internal error: {type(exc).__name__}",
            started=started,
        )
        sys.stdout.write(_dumps_json(payload))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
