"""Unified structured receipt contract (`avs.receipt.v1`) and strict JSON helpers.

All fields of an `avs.receipt.v1` document are required and validated strictly:

- `schema_version`: frozen string `"avs.receipt.v1"`.
- `command`: non-empty string identifying the producing command (e.g. `"avs.preflight"`).
- `status`: one of `"ok"`, `"needs_review"`, `"failed"`, `"abstain"`.
- `exit_code`: integer strictly matching the status mapping:
  - `"ok"` -> `0`
  - `"failed"` -> `1`
  - `"needs_review"` -> `2`
  - `"abstain"` -> `2`
- `started_at`: ISO-8601 datetime string including timezone offset (UTC `"Z"` by default).
- `elapsed_s`: non-negative finite int or float (booleans rejected).
- `tool_versions`: dict mapping non-empty tool names to non-empty version strings.
- `inputs`: list of input descriptors (strings or dicts); any string entry or `"path"`
  field must be a safe relative path (no absolute/drive/UNC paths or `..` segments).
- `artifacts`: list of output artifact descriptors (same relative-path rule as `inputs`).
- `metrics`: dict mapping string keys to finite JSON values.
- `findings`: list of dicts, each with required `code`, `severity`
  (`"info" | "warning" | "blocker"`), `message`, and optional `rule_id`, `path`,
  `line` (strict int >= 1), `dimension`, `evidence`, `detail`.
- `warnings`: list of non-empty warning strings.
- `error`: `None` or a dict with exact keys `{"code", "message", "retryable"}`
  where `code` and `message` are non-empty strings and `retryable` is a strict `bool`.
- `next_action`: `None` or a non-empty actionable string. For `"ok"` it may be
  `None` or a completion hint; for `"failed"`, `"needs_review"` and `"abstain"`
  it must be a non-empty action and must not be a pass/no-op marker.

No third-party dependencies are required. Python >= 3.11.
"""

from __future__ import annotations

import json
import math
import os
import platform
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    from ntpath import isreserved as _is_reserved_name
except ImportError:  # Python 3.11 and 3.12
    from pathlib import PureWindowsPath

    def _is_reserved_name(part: str) -> bool:
        return PureWindowsPath(part).is_reserved()


SCHEMA_VERSION = "avs.receipt.v1"

EXIT_CODES: dict[str, int] = {
    "ok": 0,
    "failed": 1,
    "needs_review": 2,
    "abstain": 2,
}
ALLOWED_STATUSES: frozenset[str] = frozenset(EXIT_CODES)

REQUIRED_FIELDS: tuple[str, ...] = (
    "schema_version",
    "command",
    "status",
    "exit_code",
    "started_at",
    "elapsed_s",
    "tool_versions",
    "inputs",
    "artifacts",
    "metrics",
    "findings",
    "warnings",
    "error",
    "next_action",
)
_REQUIRED_FIELD_SET: frozenset[str] = frozenset(REQUIRED_FIELDS)

FINDING_REQUIRED: frozenset[str] = frozenset({"code", "severity", "message"})
FINDING_OPTIONAL: frozenset[str] = frozenset(
    {"rule_id", "path", "line", "dimension", "evidence", "detail"}
)
FINDING_SEVERITIES: frozenset[str] = frozenset({"info", "warning", "blocker"})
ERROR_FIELDS: frozenset[str] = frozenset({"code", "message", "retryable"})
ALLOWED_TOOL_PROBES: frozenset[str] = frozenset({"python", "ffmpeg", "ffprobe"})
_PASS_LIKE_NEXT_ACTIONS: frozenset[str] = frozenset(
    {
        "pass",
        "passed",
        "ok",
        "okay",
        "ready",
        "success",
        "succeeded",
        "done",
        "none",
        "null",
        "noop",
        "no_op",
        "no_action",
        "no_action_needed",
        "nothing",
        "nothing_to_do",
        "not_applicable",
        "n_a",
        "n/a",
        "na",
        "skip",
    }
)

_MAX_JSON_DEPTH = 64
_VERSION_RE = re.compile(r"\b(\d+(?:\.\d+)+[^\s,;)]*|\d+\.\d+)\b")
_UNSET: Any = object()


def utc_now_iso() -> str:
    """Return the current UTC timestamp as an ISO-8601 string with millisecond precision."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate key: {key!r}")
        obj[key] = value
    return obj


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def loads_strict_json(raw: str | bytes | bytearray, *, max_bytes: int | None = None) -> Any:
    """Parse JSON strictly, rejecting duplicate keys, NaN/Infinity, and invalid UTF-8."""
    if isinstance(raw, (bytes, bytearray)):
        if max_bytes is not None and len(raw) > max_bytes:
            raise ValueError(f"JSON input exceeds {max_bytes} bytes")
        try:
            text = bytes(raw).decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"invalid UTF-8 JSON input: {exc}") from exc
    elif isinstance(raw, str):
        if max_bytes is not None and len(raw.encode("utf-8")) > max_bytes:
            raise ValueError(f"JSON input exceeds {max_bytes} bytes")
        text = raw.removeprefix("\ufeff")
    else:
        raise TypeError("JSON input must be str or bytes")
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except RecursionError as exc:
        raise ValueError("JSON input exceeds nesting limit") from exc


def load_json_file(path: str | Path, *, max_bytes: int = 1024 * 1024) -> Any:
    """Read and strictly parse a UTF-8 JSON file with a hard byte limit."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    with Path(path).open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"JSON file exceeds {max_bytes} bytes")
    return loads_strict_json(data, max_bytes=max_bytes)


def is_safe_relative_path(path: Any, *, allow_dot: bool = False) -> bool:
    """Return True iff `path` is a portable relative path inside a workspace root."""
    if not isinstance(path, str) or not path:
        return False
    if allow_dot and path == ".":
        return True
    if any(ch in path for ch in "\\:\0") or path.startswith("/"):
        return False
    parts = path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return False
        if part.endswith((" ", ".")) or _is_reserved_name(part):
            return False
    return True


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _is_finite_number(value: Any) -> bool:
    if type(value) is int:
        return True
    if type(value) is float:
        return math.isfinite(value)
    return False


def _is_valid_iso_datetime(value: Any) -> bool:
    if not isinstance(value, str) or ("T" not in value and " " not in value):
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _check_json_value(value: Any, where: str, errors: list[str], seen: set[int], depth: int) -> None:
    if depth > _MAX_JSON_DEPTH:
        errors.append(f"{where}: exceeds maximum nesting depth")
        return
    if value is None or type(value) in (bool, int, str):
        return
    if type(value) is float:
        if not math.isfinite(value):
            errors.append(f"{where}: non-finite float is not allowed")
        return
    if type(value) is list:
        obj_id = id(value)
        if obj_id in seen:
            errors.append(f"{where}: circular reference detected")
            return
        seen.add(obj_id)
        try:
            for index, item in enumerate(value):
                _check_json_value(item, f"{where}[{index}]", errors, seen, depth + 1)
        finally:
            seen.remove(obj_id)
        return
    if type(value) is dict:
        obj_id = id(value)
        if obj_id in seen:
            errors.append(f"{where}: circular reference detected")
            return
        seen.add(obj_id)
        try:
            for key, item in value.items():
                if type(key) is not str:
                    errors.append(f"{where}: dict keys must be strings")
                    continue
                _check_json_value(item, f"{where}.{key}", errors, seen, depth + 1)
        finally:
            seen.remove(obj_id)
        return
    errors.append(f"{where}: unsupported JSON type {type(value).__name__}")


def _validate_ref_list(value: Any, field: str, errors: list[str]) -> None:
    if type(value) is not list:
        errors.append(f"{field}: expected a list")
        return
    for index, item in enumerate(value):
        where = f"{field}[{index}]"
        if type(item) is str:
            if not is_safe_relative_path(item, allow_dot=True):
                errors.append(f"{where}: path must be a safe relative path")
        elif type(item) is dict:
            _check_json_value(item, where, errors, set(), 0)
            if "path" in item and not is_safe_relative_path(item["path"], allow_dot=True):
                errors.append(f"{where}.path: must be a safe relative path")
        else:
            errors.append(f"{where}: expected a string or object")


def _validate_findings(value: Any, errors: list[str]) -> None:
    if type(value) is not list:
        errors.append("findings: expected a list")
        return
    allowed = FINDING_REQUIRED | FINDING_OPTIONAL
    for index, item in enumerate(value):
        where = f"findings[{index}]"
        if type(item) is not dict:
            errors.append(f"{where}: expected an object")
            continue
        keys = set(item.keys())
        missing = sorted(FINDING_REQUIRED - keys)
        unknown = sorted(keys - allowed)
        if missing:
            errors.append(f"{where}: missing required keys {missing}")
        if unknown:
            errors.append(f"{where}: unknown keys {unknown}")
        if "code" in item and not _is_nonempty_str(item["code"]):
            errors.append(f"{where}.code: expected a non-empty string")
        if "severity" in item and (
            type(item["severity"]) is not str or item["severity"] not in FINDING_SEVERITIES
        ):
            errors.append(
                f"{where}.severity: expected one of {sorted(FINDING_SEVERITIES)}"
            )
        if "message" in item and not _is_nonempty_str(item["message"]):
            errors.append(f"{where}.message: expected a non-empty string")
        if "rule_id" in item and not _is_nonempty_str(item["rule_id"]):
            errors.append(f"{where}.rule_id: expected a non-empty string")
        if "dimension" in item and not _is_nonempty_str(item["dimension"]):
            errors.append(f"{where}.dimension: expected a non-empty string")
        if "path" in item and not is_safe_relative_path(item["path"], allow_dot=True):
            errors.append(f"{where}.path: must be a safe relative path")
        if "line" in item and (not _is_strict_int(item["line"]) or item["line"] < 1):
            errors.append(f"{where}.line: expected an integer >= 1")
        if "evidence" in item:
            _check_json_value(item["evidence"], f"{where}.evidence", errors, set(), 0)
        if "detail" in item:
            _check_json_value(item["detail"], f"{where}.detail", errors, set(), 0)


def _validate_error(value: Any, errors: list[str]) -> None:
    if value is None:
        return
    if type(value) is not dict:
        errors.append("error: expected null or an object")
        return
    keys = set(value.keys())
    if keys != ERROR_FIELDS:
        missing = sorted(ERROR_FIELDS - keys)
        unknown = sorted(keys - ERROR_FIELDS)
        if missing:
            errors.append(f"error: missing required keys {missing}")
        if unknown:
            errors.append(f"error: unknown keys {unknown}")
    if "code" in value and not _is_nonempty_str(value["code"]):
        errors.append("error.code: expected a non-empty string")
    if "message" in value and not _is_nonempty_str(value["message"]):
        errors.append("error.message: expected a non-empty string")
    if "retryable" in value and type(value["retryable"]) is not bool:
        errors.append("error.retryable: expected a boolean")


def _normalize_next_action_token(value: str) -> str:
    token = re.sub(r"[\s\-]+", "_", value.strip().lower())
    return token.rstrip(".!:")


def _validate_next_action(
    value: Any,
    status: Any,
    has_valid_status: bool,
    errors: list[str],
) -> None:
    if value is None:
        if has_valid_status and status != "ok":
            errors.append(
                f"next_action: required non-empty action for status {status!r}"
            )
        return
    if type(value) is not str:
        errors.append("next_action: expected a non-empty string or null")
        return
    if not value.strip():
        errors.append("next_action: expected a non-empty string or null")
        return
    if (
        has_valid_status
        and status != "ok"
        and _normalize_next_action_token(value) in _PASS_LIKE_NEXT_ACTIONS
    ):
        errors.append(
            f"next_action: must be actionable for status {status!r}, "
            f"not pass/no-op value {value!r}"
        )


def default_next_action(
    status: str,
    error: dict[str, Any] | None = None,
) -> str | None:
    """Return the default `next_action` for a receipt status and error."""
    if type(status) is not str or status not in ALLOWED_STATUSES:
        raise ValueError(f"invalid status {status!r}; expected one of {sorted(EXIT_CODES)}")
    if status == "ok":
        return None
    if status == "needs_review":
        return "review_input"
    if status == "abstain":
        return "abstain"
    if isinstance(error, dict):
        code = error.get("code")
        if code == "receipt_unwritable":
            return "fix_receipt_path"
        if code == "permission_denied":
            return "fix_permissions"
        if code in {"missing_input", "invalid_input", "invalid_path"}:
            return "fix_input"
        if code == "output_exists":
            return "choose_new_output"
        if error.get("retryable") is True:
            return "retry"
    return "fix_error"


def validate_receipt(doc: Any) -> dict[str, Any]:
    """Validate an `avs.receipt.v1` document and return `{"ok": bool, "errors": list[str]}`."""
    errors: list[str] = []
    if type(doc) is not dict:
        return {"ok": False, "errors": ["receipt: expected a JSON object"]}

    non_str_keys = [k for k in doc if type(k) is not str]
    if non_str_keys:
        errors.append("receipt: all top-level keys must be strings")
    keys = {k for k in doc if type(k) is str}
    missing = [name for name in REQUIRED_FIELDS if name not in keys]
    unknown = sorted(keys - _REQUIRED_FIELD_SET)
    if missing:
        errors.append(f"receipt: missing required fields {missing}")
    if unknown:
        errors.append(f"receipt: unknown top-level fields {unknown}")

    if "schema_version" in doc and doc["schema_version"] != SCHEMA_VERSION:
        errors.append(f"schema_version: expected {SCHEMA_VERSION!r}")
    if "command" in doc and not _is_nonempty_str(doc["command"]):
        errors.append("command: expected a non-empty string")

    status = doc.get("status")
    has_valid_status = type(status) is str and status in ALLOWED_STATUSES
    if "status" in doc and not has_valid_status:
        errors.append(f"status: expected one of {sorted(EXIT_CODES)}")

    exit_code = doc.get("exit_code")
    if "exit_code" in doc:
        if not _is_strict_int(exit_code):
            errors.append("exit_code: expected an integer (booleans rejected)")
        elif has_valid_status and exit_code != EXIT_CODES[status]:
            errors.append(
                f"exit_code: status {status!r} requires {EXIT_CODES[status]}, got {exit_code}"
            )

    if "started_at" in doc and not _is_valid_iso_datetime(doc["started_at"]):
        errors.append("started_at: expected a timezone-aware ISO-8601 datetime string")

    if "elapsed_s" in doc:
        elapsed = doc["elapsed_s"]
        if not _is_finite_number(elapsed) or elapsed < 0:
            errors.append("elapsed_s: expected a non-negative finite number (booleans rejected)")

    if "tool_versions" in doc:
        tv = doc["tool_versions"]
        if type(tv) is not dict:
            errors.append("tool_versions: expected an object")
        else:
            for key, val in tv.items():
                if not _is_nonempty_str(key) or not _is_nonempty_str(val):
                    errors.append(f"tool_versions[{key!r}]: keys and values must be non-empty strs")

    if "inputs" in doc:
        _validate_ref_list(doc["inputs"], "inputs", errors)
    if "artifacts" in doc:
        _validate_ref_list(doc["artifacts"], "artifacts", errors)

    if "metrics" in doc:
        metrics = doc["metrics"]
        if type(metrics) is not dict:
            errors.append("metrics: expected an object")
        else:
            _check_json_value(metrics, "metrics", errors, set(), 0)

    if "findings" in doc:
        _validate_findings(doc["findings"], errors)

    if "warnings" in doc:
        warnings = doc["warnings"]
        if type(warnings) is not list:
            errors.append("warnings: expected a list")
        else:
            for index, item in enumerate(warnings):
                if not _is_nonempty_str(item):
                    errors.append(f"warnings[{index}]: expected a non-empty string")

    if "error" in doc:
        _validate_error(doc["error"], errors)
    if "next_action" in doc:
        _validate_next_action(doc["next_action"], status, has_valid_status, errors)

    return {"ok": not errors, "errors": errors}


def _windows_safe_env() -> dict[str, str]:
    env = dict(os.environ)
    if os.name == "nt":
        system = Path(env.setdefault("SystemRoot", r"C:\Windows")) / "System32"
        env.update(
            ComSpec=str(system / "cmd.exe"),
            PATHEXT=".COM;.EXE;.BAT;.CMD",
            PATH=str(system) + os.pathsep + env.get("PATH", ""),
        )
    return env


def _probe_binary_version(tool: str, timeout: float) -> str | None:
    binary = shutil.which(tool)
    if not binary:
        return None
    try:
        result = subprocess.run(
            [binary, "-version"],
            env=_windows_safe_env(),
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    first_line = (result.stdout or result.stderr).decode("utf-8", "replace").splitlines()
    if not first_line:
        return None
    line = first_line[0].strip()
    marker = re.search(r"\bversion\s+([^\s]+)", line)
    if marker:
        return marker.group(1)
    match = _VERSION_RE.search(line)
    return match.group(1) if match else None


def detect_tool_versions(
    tools: tuple[str, ...] = ("python", "ffmpeg", "ffprobe"),
    *,
    timeout: float = 10.0,
) -> dict[str, str]:
    """Query locally available tool versions without fabricating missing entries."""
    if not _is_finite_number(timeout) or timeout <= 0:
        raise ValueError("timeout must be a positive finite number")
    versions: dict[str, str] = {}
    for tool in tools:
        if type(tool) is not str or tool not in ALLOWED_TOOL_PROBES:
            raise ValueError(f"unsupported tool probe: {tool!r}")
        if tool == "python":
            versions["python"] = platform.python_version()
        else:
            detected = _probe_binary_version(tool, timeout)
            if detected:
                versions[tool] = detected
    return versions


def make_receipt(
    command: str,
    status: str,
    *,
    exit_code: int | None = None,
    started_at: str | None = None,
    elapsed_s: float | None = None,
    tool_versions: dict[str, str] | None = None,
    inputs: list[Any] | None = None,
    artifacts: list[Any] | None = None,
    metrics: dict[str, Any] | None = None,
    findings: list[dict[str, Any]] | None = None,
    warnings: list[str] | None = None,
    error: dict[str, Any] | None = None,
    next_action: Any = _UNSET,
) -> dict[str, Any]:
    """Build and strictly validate a deterministic `avs.receipt.v1` JSON dict."""
    if type(status) is not str or status not in ALLOWED_STATUSES:
        raise ValueError(f"invalid status {status!r}; expected one of {sorted(EXIT_CODES)}")
    expected_code = EXIT_CODES[status]
    if exit_code is None:
        resolved_code = expected_code
    elif not _is_strict_int(exit_code) or exit_code != expected_code:
        raise ValueError(
            f"exit_code {exit_code!r} does not match status {status!r} (expected {expected_code})"
        )
    else:
        resolved_code = exit_code
    resolved_next_action = (
        default_next_action(status, error) if next_action is _UNSET else next_action
    )

    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "command": command,
        "status": status,
        "exit_code": resolved_code,
        "started_at": utc_now_iso() if started_at is None else started_at,
        "elapsed_s": 0.0 if elapsed_s is None else elapsed_s,
        "tool_versions": {} if tool_versions is None else dict(tool_versions),
        "inputs": [] if inputs is None else list(inputs),
        "artifacts": [] if artifacts is None else list(artifacts),
        "metrics": {} if metrics is None else dict(metrics),
        "findings": [] if findings is None else list(findings),
        "warnings": [] if warnings is None else list(warnings),
        "error": None if error is None else dict(error),
        "next_action": resolved_next_action,
    }
    check = validate_receipt(doc)
    if not check["ok"]:
        raise ValueError("invalid receipt: " + "; ".join(check["errors"]))
    # Round-trip sanity check guarantees JSON serializability with allow_nan=False.
    json.dumps(doc, ensure_ascii=False, allow_nan=False)
    return doc


def dumps_receipt(doc: dict[str, Any], *, indent: int | None = 2) -> str:
    """Serialize a validated receipt as deterministic UTF-8 JSON text."""
    return json.dumps(doc, ensure_ascii=False, indent=indent, allow_nan=False)
