"""Pure-stdlib validators and workspace path safety for frozen MV contracts v1.

Covers the three frozen ACP x AVS cross-repo v1 contracts:
- ``music_timeline.v1``
- ``hybrid_render_job.v1``
- ``render_artifact_receipt.v1``

Zero third-party dependencies are required. All JSON inputs are parsed strictly
(duplicate keys, NaN/Infinity, >1 MiB payloads rejected) and all paths stay
strictly inside the workspace root with symlink/reparse rejection (compatible
with macOS immutable system root aliases ``/tmp``, ``/var``, ``/etc``).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .receipt import is_safe_relative_path, load_json_file, loads_strict_json

MAX_CONTRACT_BYTES = 1024 * 1024  # 1 MiB (jobs, receipts, schemas)
MAX_TIMELINE_BYTES = 16 * 1024 * 1024  # 16 MiB (long-form music_timeline.v1)
SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"

MUSIC_TIMELINE_SCHEMA_VERSION = "music_timeline.v1"
HYBRID_RENDER_JOB_SCHEMA_VERSION = "hybrid_render_job.v1"
RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION = "render_artifact_receipt.v1"

SECTION_LABELS: tuple[str, ...] = (
    "intro",
    "verse",
    "pre_chorus",
    "chorus",
    "bridge",
    "interlude",
    "outro",
)
SECTION_LABEL_SET: frozenset[str] = frozenset(SECTION_LABELS)

RENDER_MODES: frozenset[str] = frozenset({"code_motion", "ai_video", "hybrid_composite"})
LYRIC_SOURCE_FORMATS: frozenset[str] = frozenset({"lrc", "srt", "none"})
LYRIC_MODES: frozenset[str] = frozenset({"overlay_layer", "ass_burnin", "none"})
LYRIC_FONT_FAMILIES: frozenset[str] = frozenset(
    {
        "PingFang SC",
        "Hiragino Sans GB",
        "STHeiti Medium",
        "Songti SC",
        "Noto Sans CJK SC",
        "Noto Serif CJK SC",
        "CustomAssetFont",
    }
)
LYRIC_POSITIONS: frozenset[str] = frozenset(
    {"bottom_center", "middle_center", "top_center", "lower_third"}
)
LYRIC_ANIMATIONS: frozenset[str] = frozenset(
    {"none", "fade", "slide_up", "karaoke_fill", "word_pop", "typewriter"}
)
BILINGUAL_LAYOUTS: frozenset[str] = frozenset(
    {"none", "stacked_below", "stacked_above", "side_by_side"}
)
TEMPLATE_ALLOWLIST: tuple[str, ...] = (
    "atmos.starfield_drift",
    "atmos.horizon_mist",
    "atmos.ink_wash_flow",
    "atmos.rain_glass_bokeh",
    "atmos.soft_organic_gradient",
    "rhythm.spectrum_bars",
    "rhythm.pulse_rings",
    "rhythm.particle_burst",
    "rhythm.geometric_tunnel",
    "rhythm.synthwave_grid",
    "rhythm.glitch_beat",
    "typo.kinetic_title",
    "typo.lyric_focus",
    "plate.ken_burns_image",
)
TEMPLATE_ALLOWLIST_SET: frozenset[str] = frozenset(TEMPLATE_ALLOWLIST)
TEMPLATE_VERSIONS: dict[str, str] = {tid: "1.0.0" for tid in TEMPLATE_ALLOWLIST}
DEFAULT_LYRICS_OVERLAY: dict[str, Any] = {
    "mode": "overlay_layer",
    "font_family": "PingFang SC",
    "font_asset_id": None,
    "font_size_px": 44,
    "safe_margin_ratio": {"horizontal": 0.08, "vertical": 0.08},
    "position": "bottom_center",
    "colors": {
        "primary_hex": "#FFFFFF",
        "secondary_hex": "#D2E4FF",
        "outline_hex": "#0B1020",
        "outline_width_px": 3.0,
        "shadow_opacity": 0.65,
    },
    "animation": "fade",
    "bilingual_layout": "stacked_below",
    "translation_scale": 0.72,
}


def effective_lyrics_overlay(job: dict[str, Any]) -> dict[str, Any]:
    """Return job's ``lyrics_overlay`` or the frozen default ``overlay_layer`` config."""
    lo = job.get("lyrics_overlay")
    if isinstance(lo, dict):
        return lo
    return {
        **DEFAULT_LYRICS_OVERLAY,
        "safe_margin_ratio": dict(DEFAULT_LYRICS_OVERLAY["safe_margin_ratio"]),
        "colors": dict(DEFAULT_LYRICS_OVERLAY["colors"]),
    }
TRANSITION_KINDS: frozenset[str] = frozenset({"cut", "dissolve", "fade_black", "ink", "mist"})
AUDIO_REACTIVE_SOURCES: frozenset[str] = frozenset(
    {"rms", "onset", "beat_pulse", "low", "mid", "high"}
)
CAMERA_MOTIONS: frozenset[str] = frozenset(
    {"static", "push_in", "pull_out", "pan_left", "pan_right", "drift"}
)
ARTIFACT_ROLES: frozenset[str] = frozenset(
    {"final_mv", "clean_mv", "shot_clip", "preview_thumbnail", "contact_sheet"}
)
RECEIPT_STATUS_EXIT: dict[str, int] = {"ok": 0, "failed": 1, "needs_review": 2}
REWORK_REASONS: frozenset[str] = frozenset(
    {
        "beat_sync_exceeded",
        "black_frame",
        "freeze_frame",
        "flash_frame",
        "silence_gap",
        "lyric_overflow",
        "decode_error",
        "asset_hash_mismatch",
        "manual_review",
    }
)
ALLOWED_FPS: frozenset[int] = frozenset({24, 30})
ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
}

_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PLAIN_TEXT_RE = re.compile(r"^[^<>{}\\\x00-\x1f]{1,128}$")
_SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_SAFE_RELPATH_RE = re.compile(
    r"^(?!/)(?!.*://)(?!.*\\)(?!.*:)(?!.*(?:^|/)\.\.(?:/|$))"
    r"(?!.*(?:^|/)\.(?:/|$))(?!.*//)[A-Za-z0-9._/-]*[A-Za-z0-9_-]$"
)
_LANGUAGE_RE = re.compile(
    r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*(?:\+[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*)?$"
)
_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_PLAN_STAMP_RE = re.compile(r"^avs(?:-hybrid)?-v1:[0-9a-f]{64}$")
_DETAIL_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_DIGEST_KEY_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")


class ContractError(ValueError):
    """Structured error raised when a frozen MV contract check fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "contract_validation_failed",
        errors: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.errors = list(errors) if errors is not None else [message]


def load_schema(schema_version: str) -> dict[str, Any]:
    """Load one of the three frozen JSON Schema documents bundled with AVS."""
    mapping = {
        MUSIC_TIMELINE_SCHEMA_VERSION: "music_timeline.v1.schema.json",
        HYBRID_RENDER_JOB_SCHEMA_VERSION: "hybrid_render_job.v1.schema.json",
        RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION: "render_artifact_receipt.v1.schema.json",
    }
    filename = mapping.get(schema_version)
    if filename is None:
        raise ContractError(f"unknown schema_version: {schema_version!r}", code="unknown_schema")
    return load_json_file(SCHEMAS_DIR / filename, max_bytes=MAX_CONTRACT_BYTES)


def sha256_file(path: Path) -> str:
    """Return lowercase hex SHA-256 of a regular file."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hybrid_plan_stamp(role: str, digests: dict[str, str]) -> str:
    """Bind one MV artifact role to the raw job, timeline and verified inputs."""
    if role not in ("final_mv", "clean_mv", "shot_clip"):
        raise ValueError("Only video artifacts carry a hybrid plan stamp")
    payload = {
        "digests": digests,
        "job": digests["job"],
        "role": role,
        "timeline": digests["music_timeline"],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "avs-hybrid-v1:" + sha256_bytes(canonical.encode("utf-8"))


def _is_macos_system_alias(path: Path) -> bool:
    """Allow only immutable macOS root aliases (/tmp, /var, /etc -> private/*)."""
    if sys.platform != "darwin":
        return False
    parts = path.parts
    if len(parts) != 2 or parts[0] != "/" or parts[1] not in ("tmp", "var", "etc"):
        return False
    try:
        return os.readlink(path) == f"private/{parts[1]}"
    except OSError:
        return False


def _is_reparse_or_symlink(path: Path) -> bool:
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_ATTR)


def _check_lexical_path_chain(path: Path) -> Path:
    """Walk every prefix of an absolute path using lstat without resolving symlinks first."""
    parts = path.parts
    if not parts:
        raise ContractError("workspace path is empty", code="invalid_workspace")
    current = Path(parts[0])
    for part in parts[1:]:
        if part == ".":
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError as exc:
            raise ContractError(
                f"workspace does not exist: {path.name}", code="workspace_missing"
            ) from exc
        except OSError as exc:
            raise ContractError(
                f"workspace cannot be inspected: {exc.strerror}", code="invalid_workspace"
            ) from exc
        if _is_reparse_or_symlink(current):
            if not _is_macos_system_alias(current):
                raise ContractError(
                    f"workspace path contains symlink/reparse point: {part}",
                    code="unsafe_workspace_symlink",
                )
            info = os.stat(current)
        _ = info
    return current


def validate_workspace_root(workspace: str | Path) -> Path:
    """Validate and resolve a workspace root directory, rejecting any user symlink.

    Lexically absolutizes relative paths (via ``os.getcwd()`` / raw segments)
    BEFORE calling ``.resolve()``, so relative root symlinks like ``./ws_link``
    or ``sub/../ws_link`` are caught with ``unsafe_workspace_symlink``.
    """
    raw_str = os.fspath(workspace)
    if not isinstance(raw_str, str) or not raw_str.strip():
        raise ContractError("workspace path is empty", code="invalid_workspace")
    raw = Path(raw_str)
    if raw.is_absolute():
        checked = _check_lexical_path_chain(raw)
        lexical_abs = Path(os.path.abspath(raw_str))
    else:
        cwd = Path(os.getcwd())
        _check_lexical_path_chain(cwd)
        # Walk every raw segment from cwd before collapsing '..' so intermediate symlinks
        # (e.g. 'sub/../ws_link' or './ws_link') are inspected via lstat.
        current = cwd
        for part in raw.parts:
            if part == ".":
                continue
            if part == "..":
                current = current.parent
                continue
            current = current / part
            try:
                os.lstat(current)
            except FileNotFoundError as exc:
                raise ContractError(
                    f"workspace does not exist: {raw.name}", code="workspace_missing"
                ) from exc
            except OSError as exc:
                raise ContractError(
                    f"workspace cannot be inspected: {exc.strerror}", code="invalid_workspace"
                ) from exc
            if _is_reparse_or_symlink(current) and not _is_macos_system_alias(current):
                raise ContractError(
                    f"workspace path contains symlink/reparse point: {part}",
                    code="unsafe_workspace_symlink",
                )
        checked = current
        lexical_abs = Path(os.path.abspath(raw_str))

    # Also verify the final normalized lexical absolute path chain
    _check_lexical_path_chain(lexical_abs)
    try:
        final_info = os.lstat(checked)
        if _is_reparse_or_symlink(checked):
            if not _is_macos_system_alias(checked):
                raise ContractError(
                    f"workspace path contains symlink/reparse point: {checked.name}",
                    code="unsafe_workspace_symlink",
                )
            final_info = os.stat(checked)
    except FileNotFoundError as exc:
        raise ContractError(
            f"workspace does not exist: {raw.name}", code="workspace_missing"
        ) from exc
    except OSError as exc:
        raise ContractError(
            f"workspace cannot be inspected: {exc.strerror}", code="invalid_workspace"
        ) from exc
    if not stat.S_ISDIR(final_info.st_mode):
        raise ContractError("workspace must be a directory", code="invalid_workspace")
    resolved = checked.resolve(strict=True)
    if not resolved.is_dir():
        raise ContractError("workspace must be a directory", code="invalid_workspace")
    return resolved


def is_contract_relpath(path: Any, *, extensions: tuple[str, ...] | None = None) -> bool:
    """Return True iff path satisfies frozen safe_relpath rules (and optional suffix)."""
    if type(path) is not str:
        return False
    if not (1 <= len(path) <= 260):
        return False
    if "://" in path or "\\" in path or ":" in path or "\0" in path:
        return False
    if not is_safe_relative_path(path, allow_dot=False):
        return False
    if not _SAFE_RELPATH_RE.fullmatch(path):
        return False
    if extensions is not None:
        lower = path.lower()
        if not any(lower.endswith(ext) for ext in extensions):
            return False
    return True


def resolve_workspace_relpath(
    workspace_root: Path,
    relpath: str,
    *,
    must_exist: bool = True,
    expect_file: bool = True,
    extensions: tuple[str, ...] | None = None,
) -> Path:
    """Resolve a safe workspace-relative path, rejecting traversal and user symlinks."""
    if not is_contract_relpath(relpath, extensions=extensions):
        raise ContractError(
            f"unsafe or malformed relative path: {relpath!r}", code="unsafe_path"
        )
    root = validate_workspace_root(workspace_root)
    current = root
    segments = relpath.split("/")
    for index, seg in enumerate(segments):
        current = current / seg
        is_last = index == len(segments) - 1
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            if must_exist:
                raise ContractError(f"path does not exist: {relpath}", code="missing_input")
            continue
        except OSError as exc:
            raise ContractError(
                f"cannot inspect path {relpath}: {exc.strerror}", code="unsafe_path"
            ) from exc
        if _is_reparse_or_symlink(current):
            raise ContractError(
                f"symlink or reparse point rejected: {relpath}", code="symlink_rejected"
            )
        if not is_last and not stat.S_ISDIR(info.st_mode):
            raise ContractError(
                f"non-directory path component in {relpath}", code="unsafe_path"
            )
        if is_last and expect_file and not stat.S_ISREG(info.st_mode):
            raise ContractError(f"expected regular file: {relpath}", code="unsafe_path")

    resolved = current.resolve(strict=must_exist)
    if not resolved.is_relative_to(root):
        raise ContractError(f"path escapes workspace root: {relpath}", code="path_escape")
    return resolved


def atomic_write_json(path: Path, doc: dict[str, Any]) -> bytes:
    """Atomically write deterministic UTF-8 JSON (rejecting NaN/Infinity) and return bytes."""
    payload = (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode(
        "utf-8"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".avs_tmp_", suffix=".json", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return payload


def load_contract_json(path: Path, *, max_bytes: int = MAX_CONTRACT_BYTES) -> tuple[Any, str]:
    """Read and strictly parse a contract JSON file, returning (parsed_obj, sha256)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError as exc:
        raise ContractError(f"JSON file does not exist: {path.name}", code="missing_input") from exc
    except OSError as exc:
        raise ContractError(f"cannot stat JSON file: {exc.strerror}", code="invalid_input") from exc
    if _is_reparse_or_symlink(path):
        raise ContractError(
            f"symlink JSON file rejected: {path.name}", code="symlink_rejected"
        )
    if not stat.S_ISREG(st.st_mode):
        raise ContractError("JSON input must be a regular file", code="invalid_input")
    if st.st_size > max_bytes:
        raise ContractError(
            f"JSON file exceeds {max_bytes} bytes", code="payload_too_large"
        )
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ContractError(
            f"JSON file exceeds {max_bytes} bytes", code="payload_too_large"
        )
    try:
        doc = loads_strict_json(raw, max_bytes=max_bytes)
    except (ValueError, TypeError) as exc:
        raise ContractError(f"invalid strict JSON: {exc}", code="invalid_json") from exc
    return doc, sha256_bytes(raw)


# ---------------------------------------------------------------------------
# Primitive check helpers
# ---------------------------------------------------------------------------

def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_num(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _is_iso_dt(value: Any) -> bool:
    if type(value) is not str or ("T" not in value and " " not in value):
        return False
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return False
    return dt.tzinfo is not None


def _check_obj(
    val: Any,
    where: str,
    required: set[str],
    optional: set[str],
    errors: list[str],
) -> bool:
    if type(val) is not dict:
        errors.append(f"{where}: expected object")
        return False
    for k in val:
        if type(k) is not str:
            errors.append(f"{where}: non-string key")
            return False
    keys = set(val.keys())
    missing = sorted(required - keys)
    extra = sorted(keys - (required | optional))
    if missing:
        errors.append(f"{where}: missing required keys {missing}")
    if extra:
        errors.append(f"{where}: unknown keys {extra}")
    return True


def _check_sha256(val: Any, where: str, errors: list[str], *, nullable: bool = False) -> None:
    if val is None and nullable:
        return
    if type(val) is not str or not _SHA256_RE.fullmatch(val):
        errors.append(f"{where}: expected 64-char lowercase hex sha256")


def _check_safe_id(val: Any, where: str, errors: list[str], *, nullable: bool = False) -> None:
    if val is None and nullable:
        return
    if type(val) is not str or not _SAFE_ID_RE.fullmatch(val):
        errors.append(f"{where}: invalid safe_id")


def _check_shot_id(val: Any, where: str, errors: list[str], *, nullable: bool = False) -> None:
    if val is None and nullable:
        return
    if type(val) is not str or not _SHOT_ID_RE.fullmatch(val):
        errors.append(f"{where}: invalid shot_id")


def _check_int_range(
    val: Any,
    where: str,
    lo: int,
    hi: int | None,
    errors: list[str],
    *,
    nullable: bool = False,
) -> None:
    if val is None and nullable:
        return
    if not _is_int(val):
        errors.append(f"{where}: expected integer")
        return
    if val < lo or (hi is not None and val > hi):
        errors.append(f"{where}: integer out of range [{lo}, {hi}]")


def _check_num_range(
    val: Any,
    where: str,
    lo: float | None,
    hi: float | None,
    errors: list[str],
    *,
    nullable: bool = False,
    exclusive_min: float | None = None,
) -> None:
    if val is None and nullable:
        return
    if not _is_num(val):
        errors.append(f"{where}: expected finite number")
        return
    if lo is not None and val < lo:
        errors.append(f"{where}: must be >= {lo}")
    if exclusive_min is not None and val <= exclusive_min:
        errors.append(f"{where}: must be > {exclusive_min}")
    if hi is not None and val > hi:
        errors.append(f"{where}: must be <= {hi}")


def _check_relpath(
    val: Any,
    where: str,
    errors: list[str],
    *,
    nullable: bool = False,
    extensions: tuple[str, ...] | None = None,
) -> None:
    if val is None and nullable:
        return
    if not is_contract_relpath(val, extensions=extensions):
        errors.append(f"{where}: unsafe or invalid relative path {val!r}")


def _check_no_second_keys(obj: Any, where: str, errors: list[str]) -> None:
    if type(obj) is dict:
        for key, value in obj.items():
            if type(key) is str and (key.endswith("_s") or key.endswith("_seconds")):
                errors.append(f"{where}.{key}: forbidden seconds-based key (use integer _ms)")
            _check_no_second_keys(value, f"{where}.{key}", errors)
    elif type(obj) is list:
        for idx, item in enumerate(obj):
            _check_no_second_keys(item, f"{where}[{idx}]", errors)


# ---------------------------------------------------------------------------
# 1. music_timeline.v1 validator
# ---------------------------------------------------------------------------

def validate_music_timeline(doc: Any) -> dict[str, Any]:
    """Validate a ``music_timeline.v1`` document and all cross-field invariants."""
    errors: list[str] = []
    if not _check_obj(
        doc,
        "music_timeline",
        {
            "schema_version",
            "generator",
            "audio",
            "timing",
            "beats",
            "downbeats",
            "energy_curve",
            "sections",
            "lyrics",
        },
        set(),
        errors,
    ):
        return {"ok": False, "errors": errors}

    _check_no_second_keys(doc, "music_timeline", errors)
    if doc.get("schema_version") != MUSIC_TIMELINE_SCHEMA_VERSION:
        errors.append(
            f"schema_version: expected {MUSIC_TIMELINE_SCHEMA_VERSION!r}"
        )

    # generator
    gen = doc.get("generator")
    if _check_obj(
        gen,
        "generator",
        {"tool", "tool_version", "backend", "generated_at", "config_fingerprint", "config"},
        {"backend_version"},
        errors,
    ):
        for field in ("tool", "tool_version"):
            v = gen.get(field)
            if type(v) is not str or not (1 <= len(v) <= 64):
                errors.append(f"generator.{field}: expected 1..64 char string")
        if gen.get("backend") not in {"librosa", "avs.rhythm", "hybrid_offline"}:
            errors.append("generator.backend: invalid backend")
        if "backend_version" in gen:
            bv = gen["backend_version"]
            if type(bv) is not str or not (1 <= len(bv) <= 64):
                errors.append("generator.backend_version: expected 1..64 char string")
        if not _is_iso_dt(gen.get("generated_at")):
            errors.append("generator.generated_at: expected timezone-aware ISO-8601 datetime")
        _check_sha256(gen.get("config_fingerprint"), "generator.config_fingerprint", errors)
        cfg = gen.get("config")
        if _check_obj(
            cfg,
            "generator.config",
            {"analysis_sample_rate_hz", "hop_length", "hop_ms", "deterministic_seed"},
            {"frame_length", "bpm_hint"},
            errors,
        ):
            if cfg.get("analysis_sample_rate_hz") not in (22050, 24000, 48000) or not _is_int(
                cfg.get("analysis_sample_rate_hz")
            ):
                errors.append("generator.config.analysis_sample_rate_hz: must be 22050|24000|48000")
            _check_int_range(cfg.get("hop_length"), "generator.config.hop_length", 64, 4096, errors)
            _check_int_range(cfg.get("hop_ms"), "generator.config.hop_ms", 1, 1000, errors)
            _check_int_range(
                cfg.get("deterministic_seed"),
                "generator.config.deterministic_seed",
                0,
                2147483647,
                errors,
            )
            if "frame_length" in cfg:
                _check_int_range(
                    cfg.get("frame_length"), "generator.config.frame_length", 256, 8192, errors
                )
            if "bpm_hint" in cfg:
                _check_num_range(
                    cfg.get("bpm_hint"), "generator.config.bpm_hint", 20.0, 300.0, errors, nullable=True
                )

    # audio
    audio = doc.get("audio")
    normalized_sha = None
    duration_ms = None
    if _check_obj(
        audio,
        "audio",
        {
            "source_id",
            "source_relpath",
            "source_sha256",
            "normalized_relpath",
            "normalized_sha256",
            "sample_rate_hz",
            "channels",
            "total_samples",
            "duration_ms",
            "loudness",
        },
        set(),
        errors,
    ):
        _check_safe_id(audio.get("source_id"), "audio.source_id", errors)
        _check_relpath(audio.get("source_relpath"), "audio.source_relpath", errors)
        _check_sha256(audio.get("source_sha256"), "audio.source_sha256", errors)
        _check_relpath(audio.get("normalized_relpath"), "audio.normalized_relpath", errors)
        _check_sha256(audio.get("normalized_sha256"), "audio.normalized_sha256", errors)
        normalized_sha = audio.get("normalized_sha256")
        if not _is_int(audio.get("sample_rate_hz")) or audio.get("sample_rate_hz") != 48000:
            errors.append("audio.sample_rate_hz: must be 48000")
        _check_int_range(audio.get("channels"), "audio.channels", 1, 2, errors)
        _check_int_range(audio.get("total_samples"), "audio.total_samples", 1, 172800000, errors)
        _check_int_range(audio.get("duration_ms"), "audio.duration_ms", 1, 3600000, errors)
        if _is_int(audio.get("duration_ms")):
            duration_ms = audio["duration_ms"]
        loud = audio.get("loudness")
        if _check_obj(
            loud,
            "audio.loudness",
            {"integrated_lufs", "true_peak_dbtp", "method"},
            {"lra_lu"},
            errors,
        ):
            _check_num_range(
                loud.get("integrated_lufs"), "audio.loudness.integrated_lufs", -70.0, 0.0, errors, nullable=True
            )
            _check_num_range(
                loud.get("true_peak_dbtp"), "audio.loudness.true_peak_dbtp", -96.0, 6.0, errors, nullable=True
            )
            if "lra_lu" in loud:
                _check_num_range(
                    loud.get("lra_lu"), "audio.loudness.lra_lu", 0.0, 60.0, errors, nullable=True
                )
            if loud.get("method") not in {"ffmpeg_ebur128", "pcm_peak_fallback"}:
                errors.append("audio.loudness.method: invalid loudness method")

    # timing
    timing = doc.get("timing")
    total_frames = None
    if _check_obj(
        timing,
        "timing",
        {"fps", "total_frames", "bpm", "bpm_confidence", "time_signature"},
        {"first_beat_ms", "tempo_map"},
        errors,
    ):
        _check_int_range(timing.get("fps"), "timing.fps", 1, 120, errors)
        _check_int_range(timing.get("total_frames"), "timing.total_frames", 1, 432000, errors)
        if _is_int(timing.get("total_frames")):
            total_frames = timing["total_frames"]
        _check_num_range(timing.get("bpm"), "timing.bpm", 20.0, 300.0, errors)
        _check_num_range(timing.get("bpm_confidence"), "timing.bpm_confidence", 0.0, 1.0, errors)
        if "first_beat_ms" in timing:
            _check_int_range(
                timing.get("first_beat_ms"), "timing.first_beat_ms", 0, None, errors, nullable=True
            )
        ts = timing.get("time_signature")
        if _check_obj(ts, "timing.time_signature", {"numerator", "denominator"}, set(), errors):
            _check_int_range(ts.get("numerator"), "timing.time_signature.numerator", 1, 16, errors)
            if not _is_int(ts.get("denominator")) or ts.get("denominator") not in (2, 4, 8, 16):
                errors.append("timing.time_signature.denominator: must be 2|4|8|16")
        if "tempo_map" in timing:
            tmap = timing["tempo_map"]
            if type(tmap) is not list or len(tmap) > 128:
                errors.append("timing.tempo_map: expected list with <= 128 items")
            else:
                for i, seg in enumerate(tmap):
                    w = f"timing.tempo_map[{i}]"
                    if _check_obj(
                        seg,
                        w,
                        {"start_ms", "end_ms", "start_frame", "end_frame", "bpm", "confidence"},
                        set(),
                        errors,
                    ):
                        _check_int_range(seg.get("start_ms"), f"{w}.start_ms", 0, None, errors)
                        _check_int_range(seg.get("end_ms"), f"{w}.end_ms", 1, None, errors)
                        _check_int_range(seg.get("start_frame"), f"{w}.start_frame", 0, None, errors)
                        _check_int_range(seg.get("end_frame"), f"{w}.end_frame", 1, None, errors)
                        _check_num_range(seg.get("bpm"), f"{w}.bpm", 20.0, 300.0, errors)
                        _check_num_range(seg.get("confidence"), f"{w}.confidence", 0.0, 1.0, errors)
                        if (
                            _is_int(seg.get("start_ms"))
                            and _is_int(seg.get("end_ms"))
                            and seg["end_ms"] <= seg["start_ms"]
                        ):
                            errors.append(f"{w}: end_ms must be > start_ms")
                        if (
                            _is_int(seg.get("start_frame"))
                            and _is_int(seg.get("end_frame"))
                            and seg["end_frame"] <= seg["start_frame"]
                        ):
                            errors.append(f"{w}: end_frame must be > start_frame")

    # beats
    beats = doc.get("beats")
    beat_count = 0
    if type(beats) is not list or len(beats) > 20000:
        errors.append("beats: expected list with <= 20000 items")
    else:
        beat_count = len(beats)
        prev_ms = -1
        for i, b in enumerate(beats):
            w = f"beats[{i}]"
            if _check_obj(
                b,
                w,
                {
                    "index",
                    "time_ms",
                    "frame",
                    "bar_index",
                    "beat_in_bar",
                    "is_downbeat",
                    "strength",
                    "confidence",
                },
                set(),
                errors,
            ):
                _check_int_range(b.get("index"), f"{w}.index", 0, None, errors)
                if _is_int(b.get("index")) and b["index"] != i:
                    errors.append(f"{w}.index: expected sequential index {i}")
                _check_int_range(b.get("time_ms"), f"{w}.time_ms", 0, None, errors)
                if _is_int(b.get("time_ms")):
                    if b["time_ms"] < prev_ms:
                        errors.append(f"{w}.time_ms: must be non-decreasing")
                    prev_ms = b["time_ms"]
                _check_int_range(b.get("frame"), f"{w}.frame", 0, None, errors)
                _check_int_range(b.get("bar_index"), f"{w}.bar_index", 0, None, errors)
                _check_int_range(b.get("beat_in_bar"), f"{w}.beat_in_bar", 1, 16, errors)
                if type(b.get("is_downbeat")) is not bool:
                    errors.append(f"{w}.is_downbeat: expected boolean")
                _check_num_range(b.get("strength"), f"{w}.strength", 0.0, 1.0, errors)
                _check_num_range(b.get("confidence"), f"{w}.confidence", 0.0, 1.0, errors)

    # downbeats
    downbeats = doc.get("downbeats")
    if type(downbeats) is not list or len(downbeats) > 5000:
        errors.append("downbeats: expected list with <= 5000 items")
    else:
        prev_ms = -1
        for i, db in enumerate(downbeats):
            w = f"downbeats[{i}]"
            if _check_obj(
                db,
                w,
                {"bar_index", "beat_index", "time_ms", "frame", "confidence"},
                set(),
                errors,
            ):
                _check_int_range(db.get("bar_index"), f"{w}.bar_index", 0, None, errors)
                _check_int_range(db.get("beat_index"), f"{w}.beat_index", 0, None, errors)
                if _is_int(db.get("beat_index")) and beat_count and db["beat_index"] >= beat_count:
                    errors.append(f"{w}.beat_index: out of range for beats list")
                _check_int_range(db.get("time_ms"), f"{w}.time_ms", 0, None, errors)
                if _is_int(db.get("time_ms")):
                    if db["time_ms"] < prev_ms:
                        errors.append(f"{w}.time_ms: must be non-decreasing")
                    prev_ms = db["time_ms"]
                _check_int_range(db.get("frame"), f"{w}.frame", 0, None, errors)
                _check_num_range(db.get("confidence"), f"{w}.confidence", 0.0, 1.0, errors)

    # energy_curve
    ec = doc.get("energy_curve")
    if _check_obj(
        ec,
        "energy_curve",
        {"step_ms", "normalization", "values"},
        {"onset_strength", "band_energy"},
        errors,
    ):
        _check_int_range(ec.get("step_ms"), "energy_curve.step_ms", 1, 1000, errors)
        if ec.get("normalization") not in {"peak_0_1", "percentile99_0_1"}:
            errors.append("energy_curve.normalization: invalid enum")
        vals = ec.get("values")
        if type(vals) is not list or not (1 <= len(vals) <= 400000):
            errors.append("energy_curve.values: expected 1..400000 numbers")
        else:
            for idx, v in enumerate(vals):
                if not _is_num(v) or not (0.0 <= v <= 1.0):
                    errors.append(f"energy_curve.values[{idx}]: must be in [0, 1]")
                    break
        if "onset_strength" in ec:
            ons = ec["onset_strength"]
            if type(ons) is not list or not (1 <= len(ons) <= 400000):
                errors.append("energy_curve.onset_strength: expected 1..400000 numbers")
            else:
                for idx, v in enumerate(ons):
                    if not _is_num(v) or not (0.0 <= v <= 1.0):
                        errors.append(f"energy_curve.onset_strength[{idx}]: must be in [0, 1]")
                        break
        if "band_energy" in ec:
            be = ec["band_energy"]
            if _check_obj(be, "energy_curve.band_energy", {"low", "mid", "high"}, set(), errors):
                for band in ("low", "mid", "high"):
                    arr = be.get(band)
                    if type(arr) is not list or not arr:
                        errors.append(f"energy_curve.band_energy.{band}: expected non-empty list")
                    else:
                        for idx, v in enumerate(arr):
                            if not _is_num(v) or not (0.0 <= v <= 1.0):
                                errors.append(
                                    f"energy_curve.band_energy.{band}[{idx}]: must be in [0, 1]"
                                )
                                break

    # sections
    sections = doc.get("sections")
    section_ids: set[str] = set()
    if type(sections) is not list or not (1 <= len(sections) <= 64):
        errors.append("sections: expected 1..64 items")
    else:
        expected_start_frame = 0
        for i, sec in enumerate(sections):
            w = f"sections[{i}]"
            if _check_obj(
                sec,
                w,
                {"id", "label", "start_ms", "end_ms", "start_frame", "end_frame", "mean_energy"},
                {"peak_energy", "confidence"},
                errors,
            ):
                _check_safe_id(sec.get("id"), f"{w}.id", errors)
                if type(sec.get("id")) is str:
                    if sec["id"] in section_ids:
                        errors.append(f"{w}.id: duplicate section id {sec['id']!r}")
                    section_ids.add(sec["id"])
                if sec.get("label") not in SECTION_LABEL_SET:
                    errors.append(
                        f"{w}.label: expected one of {list(SECTION_LABELS)}, got {sec.get('label')!r}"
                    )
                _check_int_range(sec.get("start_ms"), f"{w}.start_ms", 0, None, errors)
                _check_int_range(sec.get("end_ms"), f"{w}.end_ms", 1, None, errors)
                _check_int_range(sec.get("start_frame"), f"{w}.start_frame", 0, None, errors)
                _check_int_range(sec.get("end_frame"), f"{w}.end_frame", 1, None, errors)
                _check_num_range(sec.get("mean_energy"), f"{w}.mean_energy", 0.0, 1.0, errors)
                if "peak_energy" in sec:
                    _check_num_range(sec.get("peak_energy"), f"{w}.peak_energy", 0.0, 1.0, errors)
                if "confidence" in sec:
                    _check_num_range(sec.get("confidence"), f"{w}.confidence", 0.0, 1.0, errors)
                if (
                    _is_int(sec.get("start_ms"))
                    and _is_int(sec.get("end_ms"))
                    and sec["end_ms"] <= sec["start_ms"]
                ):
                    errors.append(f"{w}: end_ms must be > start_ms")
                if _is_int(sec.get("start_frame")) and _is_int(sec.get("end_frame")):
                    if sec["end_frame"] <= sec["start_frame"]:
                        errors.append(f"{w}: end_frame must be > start_frame")
                    if sec["start_frame"] != expected_start_frame:
                        errors.append(
                            f"{w}.start_frame: sections must contiguously tile from 0 "
                            f"(expected {expected_start_frame}, got {sec['start_frame']})"
                        )
                    expected_start_frame = sec["end_frame"]
        if total_frames is not None and expected_start_frame != total_frames:
            errors.append(
                f"sections: final end_frame ({expected_start_frame}) must equal "
                f"timing.total_frames ({total_frames})"
            )

    # lyrics
    lyrics = doc.get("lyrics")
    if _check_obj(
        lyrics,
        "lyrics",
        {"aligned_audio_sha256", "source_format", "source_relpath", "source_sha256", "lines"},
        {"language"},
        errors,
    ):
        _check_sha256(lyrics.get("aligned_audio_sha256"), "lyrics.aligned_audio_sha256", errors)
        if (
            type(normalized_sha) is str
            and type(lyrics.get("aligned_audio_sha256")) is str
            and lyrics["aligned_audio_sha256"] != normalized_sha
        ):
            errors.append(
                "lyrics.aligned_audio_sha256: must equal audio.normalized_sha256"
            )
        src_fmt = lyrics.get("source_format")
        if src_fmt not in LYRIC_SOURCE_FORMATS:
            errors.append("lyrics.source_format: must be 'lrc', 'srt', or 'none'")
        if src_fmt == "none":
            if lyrics.get("source_relpath") is not None:
                errors.append("lyrics.source_relpath: must be null when source_format == 'none'")
            if lyrics.get("source_sha256") is not None:
                errors.append("lyrics.source_sha256: must be null when source_format == 'none'")
        elif src_fmt in ("lrc", "srt"):
            _check_relpath(lyrics.get("source_relpath"), "lyrics.source_relpath", errors)
            _check_sha256(lyrics.get("source_sha256"), "lyrics.source_sha256", errors)
        if "language" in lyrics and lyrics["language"] is not None:
            if type(lyrics["language"]) is not str or not _LANGUAGE_RE.fullmatch(lyrics["language"]):
                errors.append("lyrics.language: invalid BCP-47/bilingual tag")
        lines = lyrics.get("lines")
        if type(lines) is not list or len(lines) > 4096:
            errors.append("lyrics.lines: expected list with <= 4096 items")
        else:
            if src_fmt == "none" and lines:
                errors.append("lyrics.lines: must be empty when source_format == 'none'")
            seen_ids: set[str] = set()
            prev_start_ms = -1
            for i, line in enumerate(lines):
                w = f"lyrics.lines[{i}]"
                if _check_obj(
                    line,
                    w,
                    {"index", "id", "start_ms", "end_ms", "start_frame", "end_frame", "text"},
                    {"translation", "section_id", "words"},
                    errors,
                ):
                    _check_int_range(line.get("index"), f"{w}.index", 1, None, errors)
                    if _is_int(line.get("index")) and line["index"] != i + 1:
                        errors.append(f"{w}.index: expected 1-based sequential index {i + 1}")
                    _check_safe_id(line.get("id"), f"{w}.id", errors)
                    if type(line.get("id")) is str:
                        if line["id"] in seen_ids:
                            errors.append(f"{w}.id: duplicate lyric line id")
                        seen_ids.add(line["id"])
                    _check_int_range(line.get("start_ms"), f"{w}.start_ms", 0, None, errors)
                    _check_int_range(line.get("end_ms"), f"{w}.end_ms", 1, None, errors)
                    _check_int_range(line.get("start_frame"), f"{w}.start_frame", 0, None, errors)
                    _check_int_range(line.get("end_frame"), f"{w}.end_frame", 1, None, errors)
                    if _is_int(line.get("start_ms")) and _is_int(line.get("end_ms")):
                        if line["end_ms"] <= line["start_ms"]:
                            errors.append(f"{w}: end_ms must be > start_ms")
                        if line["start_ms"] < prev_start_ms:
                            errors.append(f"{w}.start_ms: lyric lines must be sorted")
                        prev_start_ms = line["start_ms"]
                    if (
                        _is_int(line.get("start_frame"))
                        and _is_int(line.get("end_frame"))
                        and line["end_frame"] <= line["start_frame"]
                    ):
                        errors.append(f"{w}: end_frame must be > start_frame")
                    txt = line.get("text")
                    if type(txt) is not str or not (1 <= len(txt) <= 512):
                        errors.append(f"{w}.text: expected 1..512 char string")
                    if "translation" in line and line["translation"] is not None:
                        tr = line["translation"]
                        if type(tr) is not str or not (1 <= len(tr) <= 512):
                            errors.append(f"{w}.translation: expected 1..512 char string or null")
                    if "section_id" in line and line["section_id"] is not None:
                        _check_safe_id(line["section_id"], f"{w}.section_id", errors)
                        if section_ids and line["section_id"] not in section_ids:
                            errors.append(f"{w}.section_id: unknown section id")
                    if "words" in line:
                        words = line["words"]
                        if type(words) is not list or len(words) > 128:
                            errors.append(f"{w}.words: expected list with <= 128 items")
                        else:
                            for wi, wd in enumerate(words):
                                ww = f"{w}.words[{wi}]"
                                if _check_obj(
                                    wd,
                                    ww,
                                    {"text", "start_ms", "end_ms", "start_frame", "end_frame"},
                                    {"confidence"},
                                    errors,
                                ):
                                    if type(wd.get("text")) is not str or not (1 <= len(wd["text"]) <= 64):
                                        errors.append(f"{ww}.text: expected 1..64 char string")
                                    _check_int_range(wd.get("start_ms"), f"{ww}.start_ms", 0, None, errors)
                                    _check_int_range(wd.get("end_ms"), f"{ww}.end_ms", 1, None, errors)
                                    _check_int_range(wd.get("start_frame"), f"{ww}.start_frame", 0, None, errors)
                                    _check_int_range(wd.get("end_frame"), f"{ww}.end_frame", 1, None, errors)
                                    if (
                                        _is_int(wd.get("start_ms"))
                                        and _is_int(wd.get("end_ms"))
                                        and wd["end_ms"] <= wd["start_ms"]
                                    ):
                                        errors.append(f"{ww}: end_ms must be > start_ms")
                                    if "confidence" in wd:
                                        _check_num_range(
                                            wd.get("confidence"), f"{ww}.confidence", 0.0, 1.0, errors
                                        )

    _ = duration_ms
    return {"ok": not errors, "errors": errors}


# ---------------------------------------------------------------------------
# 2. hybrid_render_job.v1 validator
# ---------------------------------------------------------------------------

def _validate_shot_timing(timing: Any, where: str, errors: list[str]) -> None:
    if type(timing) is not dict:
        errors.append(f"{where}: expected object")
        return
    mode = timing.get("mode")
    if mode == "frames":
        if _check_obj(timing, where, {"mode", "start_frame", "end_frame"}, set(), errors):
            _check_int_range(timing.get("start_frame"), f"{where}.start_frame", 0, 431999, errors)
            _check_int_range(timing.get("end_frame"), f"{where}.end_frame", 1, 432000, errors)
            if (
                _is_int(timing.get("start_frame"))
                and _is_int(timing.get("end_frame"))
                and timing["end_frame"] <= timing["start_frame"]
            ):
                errors.append(f"{where}: end_frame must be > start_frame")
    elif mode == "beat_range":
        if _check_obj(
            timing, where, {"mode", "start_beat", "end_beat"}, {"beat_offset_frames"}, errors
        ):
            _check_int_range(timing.get("start_beat"), f"{where}.start_beat", 0, 19999, errors)
            _check_int_range(timing.get("end_beat"), f"{where}.end_beat", 1, 20000, errors)
            if (
                _is_int(timing.get("start_beat"))
                and _is_int(timing.get("end_beat"))
                and timing["end_beat"] <= timing["start_beat"]
            ):
                errors.append(f"{where}: end_beat must be > start_beat")
            if "beat_offset_frames" in timing:
                _check_int_range(
                    timing.get("beat_offset_frames"), f"{where}.beat_offset_frames", -12, 12, errors
                )
    elif mode == "section_ref":
        if _check_obj(
            timing, where, {"mode", "section_id"}, {"sub_index", "sub_count"}, errors
        ):
            _check_safe_id(timing.get("section_id"), f"{where}.section_id", errors)
            if "sub_index" in timing:
                _check_int_range(timing.get("sub_index"), f"{where}.sub_index", 0, 63, errors)
            if "sub_count" in timing:
                _check_int_range(timing.get("sub_count"), f"{where}.sub_count", 1, 64, errors)
            if (
                _is_int(timing.get("sub_index"))
                and _is_int(timing.get("sub_count"))
                and timing["sub_index"] >= timing["sub_count"]
            ):
                errors.append(f"{where}: sub_index must be < sub_count")
    else:
        errors.append(f"{where}.mode: expected 'frames', 'beat_range', or 'section_ref'")


def _validate_transition(tr: Any, where: str, errors: list[str]) -> None:
    if _check_obj(tr, where, {"kind", "frames"}, set(), errors):
        kind = tr.get("kind")
        if kind not in TRANSITION_KINDS:
            errors.append(f"{where}.kind: invalid transition kind {kind!r}")
        _check_int_range(tr.get("frames"), f"{where}.frames", 0, 120, errors)
        if _is_int(tr.get("frames")):
            if kind == "cut" and tr["frames"] != 0:
                errors.append(f"{where}.frames: cut transition requires frames == 0")
            elif kind in TRANSITION_KINDS and kind != "cut" and tr["frames"] < 2:
                errors.append(f"{where}.frames: non-cut transition requires frames >= 2")


def validate_hybrid_render_job(doc: Any, *, allow_paid: bool = False) -> dict[str, Any]:
    """Validate a ``hybrid_render_job.v1`` document and security/offline invariants."""
    errors: list[str] = []
    if not _check_obj(
        doc,
        "hybrid_render_job",
        {
            "schema_version",
            "job_id",
            "project_id",
            "idempotency_key",
            "render_mode",
            "paid",
            "inputs",
            "output_spec",
            "assets",
            "shots",
            "qa_policy",
        },
        {"created_at", "lyrics_overlay"},
        errors,
    ):
        return {"ok": False, "errors": errors}

    _check_no_second_keys(doc, "hybrid_render_job", errors)
    if doc.get("schema_version") != HYBRID_RENDER_JOB_SCHEMA_VERSION:
        errors.append(f"schema_version: expected {HYBRID_RENDER_JOB_SCHEMA_VERSION!r}")
    _check_safe_id(doc.get("job_id"), "job_id", errors)
    _check_safe_id(doc.get("project_id"), "project_id", errors)
    ikey = doc.get("idempotency_key")
    if type(ikey) is not str or not _IDEMPOTENCY_KEY_RE.fullmatch(ikey):
        errors.append("idempotency_key: invalid format")
    render_mode = doc.get("render_mode")
    if render_mode not in RENDER_MODES:
        errors.append(f"render_mode: expected one of {sorted(RENDER_MODES)}")
    paid = doc.get("paid")
    if type(paid) is not bool:
        errors.append("paid: expected boolean")
    elif paid and not allow_paid:
        errors.append("paid: Phase 1 offline kernel forbids paid=true (paid_mode_forbidden)")
    elif paid and render_mode == "code_motion":
        errors.append("paid: render_mode=='code_motion' requires paid=false")
    if "created_at" in doc and not _is_iso_dt(doc["created_at"]):
        errors.append("created_at: expected timezone-aware ISO-8601 datetime")

    # inputs
    inputs = doc.get("inputs")
    if _check_obj(inputs, "inputs", {"audio", "music_timeline"}, set(), errors):
        aud = inputs.get("audio")
        if _check_obj(aud, "inputs.audio", {"relpath", "sha256"}, set(), errors):
            _check_relpath(
                aud.get("relpath"),
                "inputs.audio.relpath",
                errors,
                extensions=(".wav", ".flac", ".mp3"),
            )
            _check_sha256(aud.get("sha256"), "inputs.audio.sha256", errors)
        mt = inputs.get("music_timeline")
        if _check_obj(mt, "inputs.music_timeline", {"relpath", "sha256"}, set(), errors):
            _check_relpath(
                mt.get("relpath"),
                "inputs.music_timeline.relpath",
                errors,
                extensions=(".json",),
            )
            _check_sha256(mt.get("sha256"), "inputs.music_timeline.sha256", errors)

    # output_spec
    out = doc.get("output_spec")
    if _check_obj(
        out,
        "output_spec",
        {
            "aspect_preset",
            "width",
            "height",
            "fps",
            "color_space",
            "pixel_format",
            "video_codec",
            "audio_codec",
            "audio_sample_rate_hz",
            "output_relpath",
        },
        {
            "crf",
            "audio_bitrate_kbps",
            "clean_output_relpath",
            "preview_thumbnail_relpath",
            "preview_sheet_relpath",
        },
        errors,
    ):
        aspect = out.get("aspect_preset")
        if aspect not in ASPECT_DIMENSIONS:
            errors.append("output_spec.aspect_preset: expected '16:9' or '9:16'")
        else:
            exp_w, exp_h = ASPECT_DIMENSIONS[aspect]
            if not _is_int(out.get("width")) or out.get("width") != exp_w:
                errors.append(f"output_spec.width: aspect {aspect} requires width={exp_w}")
            if not _is_int(out.get("height")) or out.get("height") != exp_h:
                errors.append(f"output_spec.height: aspect {aspect} requires height={exp_h}")
        if not _is_int(out.get("fps")) or out.get("fps") not in ALLOWED_FPS:
            errors.append("output_spec.fps: must be 24 or 30")
        if out.get("color_space") != "bt709":
            errors.append("output_spec.color_space: must be 'bt709'")
        if out.get("pixel_format") != "yuv420p":
            errors.append("output_spec.pixel_format: must be 'yuv420p'")
        if out.get("video_codec") != "libx264":
            errors.append("output_spec.video_codec: must be 'libx264'")
        if out.get("audio_codec") != "aac":
            errors.append("output_spec.audio_codec: must be 'aac'")
        if not _is_int(out.get("audio_sample_rate_hz")) or out.get("audio_sample_rate_hz") != 48000:
            errors.append("output_spec.audio_sample_rate_hz: must be 48000")
        if "crf" in out:
            _check_int_range(out.get("crf"), "output_spec.crf", 12, 26, errors)
        if "audio_bitrate_kbps" in out:
            _check_int_range(
                out.get("audio_bitrate_kbps"), "output_spec.audio_bitrate_kbps", 128, 320, errors
            )
        _check_relpath(
            out.get("output_relpath"), "output_spec.output_relpath", errors, extensions=(".mp4",)
        )
        if "clean_output_relpath" in out:
            _check_relpath(
                out.get("clean_output_relpath"),
                "output_spec.clean_output_relpath",
                errors,
                nullable=True,
                extensions=(".mp4",),
            )
            if (
                type(out.get("clean_output_relpath")) is str
                and out.get("clean_output_relpath") == out.get("output_relpath")
            ):
                errors.append(
                    "output_spec.clean_output_relpath: must differ from output_relpath"
                )
        for img_field in ("preview_thumbnail_relpath", "preview_sheet_relpath"):
            if img_field in out:
                _check_relpath(
                    out.get(img_field),
                    f"output_spec.{img_field}",
                    errors,
                    nullable=True,
                    extensions=(".png", ".jpg", ".jpeg", ".webp"),
                )

    # assets
    assets = doc.get("assets")
    asset_kinds: dict[str, str] = {}
    if type(assets) is not list or len(assets) > 256:
        errors.append("assets: expected list with <= 256 entries")
    else:
        for i, entry in enumerate(assets):
            w = f"assets[{i}]"
            if type(entry) is not dict:
                errors.append(f"{w}: expected object")
                continue
            kind = entry.get("kind")
            if kind in ("image", "overlay_image"):
                if _check_obj(entry, w, {"asset_id", "kind", "relpath", "sha256"}, {"license"}, errors):
                    _check_relpath(
                        entry.get("relpath"),
                        f"{w}.relpath",
                        errors,
                        extensions=(".png", ".jpg", ".jpeg", ".webp"),
                    )
            elif kind == "font":
                if _check_obj(entry, w, {"asset_id", "kind", "relpath", "sha256"}, {"license"}, errors):
                    _check_relpath(
                        entry.get("relpath"),
                        f"{w}.relpath",
                        errors,
                        extensions=(".ttf", ".otf", ".ttc"),
                    )
            elif kind == "video":
                if _check_obj(
                    entry,
                    w,
                    {"asset_id", "kind", "relpath", "sha256"},
                    {"source_tag", "license"},
                    errors,
                ):
                    _check_relpath(
                        entry.get("relpath"), f"{w}.relpath", errors, extensions=(".mp4",)
                    )
                    if "source_tag" in entry and (
                        type(entry["source_tag"]) is not str
                        or not (1 <= len(entry["source_tag"]) <= 64)
                    ):
                        errors.append(f"{w}.source_tag: expected 1..64 char string")
            else:
                errors.append(f"{w}.kind: invalid asset kind {kind!r}")
                continue
            _check_safe_id(entry.get("asset_id"), f"{w}.asset_id", errors)
            _check_sha256(entry.get("sha256"), f"{w}.sha256", errors)
            if "license" in entry and (
                type(entry["license"]) is not str or not (1 <= len(entry["license"]) <= 128)
            ):
                errors.append(f"{w}.license: expected 1..128 char string")
            aid = entry.get("asset_id")
            if type(aid) is str:
                if aid in asset_kinds:
                    errors.append(f"{w}.asset_id: duplicate asset_id {aid!r}")
                asset_kinds[aid] = kind

    # shots
    shots = doc.get("shots")
    seen_shot_ids: set[str] = set()
    if type(shots) is not list or not (1 <= len(shots) <= 256):
        errors.append("shots: expected list with 1..256 items")
    else:
        for i, shot in enumerate(shots):
            w = f"shots[{i}]"
            if type(shot) is not dict:
                errors.append(f"{w}: expected object")
                continue
            kind = shot.get("kind")
            if kind == "template":
                if _check_obj(
                    shot,
                    w,
                    {"shot_id", "kind", "timing", "template_id", "template_version", "params"},
                    {"transition_in", "overlay_asset_ids", "intent"},
                    errors,
                ):
                    tid = shot.get("template_id")
                    if tid not in TEMPLATE_ALLOWLIST_SET:
                        errors.append(f"{w}.template_id: not in 14-template allowlist: {tid!r}")
                    tv = shot.get("template_version")
                    if type(tv) is not str or not _SEMVER_RE.fullmatch(tv):
                        errors.append(f"{w}.template_version: expected semver string")
                    elif tid in TEMPLATE_VERSIONS and tv != TEMPLATE_VERSIONS[tid]:
                        errors.append(
                            f"{w}.template_version: unsupported_template_version {tv!r} "
                            f"for {tid} (expected {TEMPLATE_VERSIONS[tid]!r})"
                        )
                    params = shot.get("params")
                    if _check_obj(
                        params,
                        f"{w}.params",
                        {"palette", "seed"},
                        {
                            "motion_intensity",
                            "density",
                            "speed",
                            "grain",
                            "vignette",
                            "audio_reactive",
                            "camera",
                            "plate_asset_id",
                            "title_text",
                            "subtitle_text",
                        },
                        errors,
                    ):
                        pal = params.get("palette")
                        if type(pal) is not list or not (1 <= len(pal) <= 6):
                            errors.append(f"{w}.params.palette: expected 1..6 hex colors")
                        else:
                            for pi, c in enumerate(pal):
                                if type(c) is not str or not _HEX_COLOR_RE.fullmatch(c):
                                    errors.append(f"{w}.params.palette[{pi}]: invalid hex color")
                        _check_int_range(params.get("seed"), f"{w}.params.seed", 0, 2147483647, errors)
                        if "motion_intensity" in params:
                            _check_num_range(
                                params["motion_intensity"], f"{w}.params.motion_intensity", 0.0, 2.0, errors
                            )
                        if "density" in params:
                            _check_num_range(params["density"], f"{w}.params.density", 0.0, 1.0, errors)
                        if "speed" in params:
                            _check_num_range(params["speed"], f"{w}.params.speed", 0.0, 4.0, errors)
                        if "grain" in params:
                            _check_num_range(params["grain"], f"{w}.params.grain", 0.0, 1.0, errors)
                        if "vignette" in params:
                            _check_num_range(params["vignette"], f"{w}.params.vignette", 0.0, 1.0, errors)
                        if "audio_reactive" in params:
                            ar = params["audio_reactive"]
                            if _check_obj(
                                ar,
                                f"{w}.params.audio_reactive",
                                {"enabled"},
                                {"source", "gain", "smoothing"},
                                errors,
                            ):
                                if type(ar.get("enabled")) is not bool:
                                    errors.append(f"{w}.params.audio_reactive.enabled: expected bool")
                                if "source" in ar and ar["source"] not in AUDIO_REACTIVE_SOURCES:
                                    errors.append(f"{w}.params.audio_reactive.source: invalid source")
                                if "gain" in ar:
                                    _check_num_range(ar["gain"], f"{w}.params.audio_reactive.gain", 0.0, 3.0, errors)
                                if "smoothing" in ar:
                                    _check_num_range(
                                        ar["smoothing"], f"{w}.params.audio_reactive.smoothing", 0.0, 0.99, errors
                                    )
                        if "camera" in params:
                            cam = params["camera"]
                            if _check_obj(cam, f"{w}.params.camera", {"motion", "amount"}, set(), errors):
                                if cam.get("motion") not in CAMERA_MOTIONS:
                                    errors.append(f"{w}.params.camera.motion: invalid motion")
                                _check_num_range(cam.get("amount"), f"{w}.params.camera.amount", 0.0, 0.5, errors)
                        if "plate_asset_id" in params and params["plate_asset_id"] is not None:
                            pid = params["plate_asset_id"]
                            _check_safe_id(pid, f"{w}.params.plate_asset_id", errors)
                            if asset_kinds.get(pid) not in ("image", "overlay_image"):
                                errors.append(
                                    f"{w}.params.plate_asset_id: must reference declared image asset"
                                )
                        if tid == "plate.ken_burns_image" and not params.get("plate_asset_id"):
                            errors.append(
                                f"{w}.params.plate_asset_id: required for plate.ken_burns_image"
                            )
                        for txt_field in ("title_text", "subtitle_text"):
                            if txt_field in params and params[txt_field] is not None:
                                tv_s = params[txt_field]
                                if type(tv_s) is not str or not _PLAIN_TEXT_RE.fullmatch(tv_s):
                                    errors.append(f"{w}.params.{txt_field}: invalid plain text")
            elif kind == "prerendered_clip":
                if render_mode == "code_motion":
                    errors.append(
                        f"{w}.kind: code_motion_forbids_prerendered_clip "
                        "(render_mode=='code_motion' allows only kind=='template')"
                    )
                if _check_obj(
                    shot,
                    w,
                    {"shot_id", "kind", "timing", "asset_id", "fit", "in_frame", "speed", "loop_policy"},
                    {"out_frame", "mute_source_audio", "color_grade", "transition_in", "overlay_asset_ids", "intent"},
                    errors,
                ):
                    aid = shot.get("asset_id")
                    _check_safe_id(aid, f"{w}.asset_id", errors)
                    if asset_kinds.get(aid) != "video":
                        errors.append(f"{w}.asset_id: must reference declared video asset")
                    if shot.get("fit") not in ("cover", "contain"):
                        errors.append(f"{w}.fit: expected 'cover' or 'contain'")
                    _check_int_range(shot.get("in_frame"), f"{w}.in_frame", 0, 2147483647, errors)
                    if "out_frame" in shot and shot["out_frame"] is not None:
                        _check_int_range(shot["out_frame"], f"{w}.out_frame", 1, 2147483647, errors)
                        if (
                            _is_int(shot.get("in_frame"))
                            and _is_int(shot["out_frame"])
                            and shot["out_frame"] <= shot["in_frame"]
                        ):
                            errors.append(f"{w}.out_frame: must be > in_frame")
                    _check_num_range(shot.get("speed"), f"{w}.speed", 0.25, 4.0, errors)
                    if shot.get("loop_policy") not in ("once", "loop", "ping_pong", "hold_last"):
                        errors.append(f"{w}.loop_policy: invalid loop policy")
                    if "mute_source_audio" in shot and type(shot["mute_source_audio"]) is not bool:
                        errors.append(f"{w}.mute_source_audio: expected bool")
                    if "color_grade" in shot:
                        cg = shot["color_grade"]
                        if _check_obj(
                            cg,
                            f"{w}.color_grade",
                            set(),
                            {"exposure_ev", "saturation", "contrast", "tint_hex"},
                            errors,
                        ):
                            if "exposure_ev" in cg:
                                _check_num_range(cg["exposure_ev"], f"{w}.color_grade.exposure_ev", -2.0, 2.0, errors)
                            if "saturation" in cg:
                                _check_num_range(cg["saturation"], f"{w}.color_grade.saturation", 0.0, 2.0, errors)
                            if "contrast" in cg:
                                _check_num_range(cg["contrast"], f"{w}.color_grade.contrast", 0.5, 2.0, errors)
                            if "tint_hex" in cg and cg["tint_hex"] is not None:
                                if type(cg["tint_hex"]) is not str or not _HEX_COLOR_RE.fullmatch(cg["tint_hex"]):
                                    errors.append(f"{w}.color_grade.tint_hex: invalid hex color")
            else:
                errors.append(f"{w}.kind: expected 'template' or 'prerendered_clip'")
                continue

            _check_shot_id(shot.get("shot_id"), f"{w}.shot_id", errors)
            sid = shot.get("shot_id")
            if type(sid) is str:
                if sid in seen_shot_ids:
                    errors.append(f"{w}.shot_id: duplicate shot_id {sid!r}")
                seen_shot_ids.add(sid)
            _validate_shot_timing(shot.get("timing"), f"{w}.timing", errors)
            if "transition_in" in shot:
                _validate_transition(shot["transition_in"], f"{w}.transition_in", errors)
            if "overlay_asset_ids" in shot:
                oids = shot["overlay_asset_ids"]
                if type(oids) is not list or len(oids) > 4:
                    errors.append(f"{w}.overlay_asset_ids: expected list with <= 4 ids")
                else:
                    if len(set(oids)) != len(oids):
                        errors.append(f"{w}.overlay_asset_ids: duplicate ids")
                    for oid in oids:
                        if asset_kinds.get(oid) not in ("image", "overlay_image"):
                            errors.append(
                                f"{w}.overlay_asset_ids: unknown or non-image asset {oid!r}"
                            )
            if "intent" in shot:
                intent = shot["intent"]
                if type(intent) is not str or not _PLAIN_TEXT_RE.fullmatch(intent):
                    errors.append(f"{w}.intent: invalid plain text")

    # lyrics_overlay (optional; omitting defaults to overlay_layer at render time)
    if "lyrics_overlay" in doc:
        lo = doc.get("lyrics_overlay")
        if _check_obj(
            lo,
            "lyrics_overlay",
            {"mode"},
            {
                "font_family",
                "font_asset_id",
                "font_size_px",
                "safe_margin_ratio",
                "position",
                "colors",
                "animation",
                "bilingual_layout",
                "translation_scale",
            },
            errors,
        ):
            mode = lo.get("mode")
            if mode not in LYRIC_MODES:
                errors.append(f"lyrics_overlay.mode: expected one of {sorted(LYRIC_MODES)}")
            if mode in ("overlay_layer", "ass_burnin"):
                for req in (
                    "font_family",
                    "font_size_px",
                    "safe_margin_ratio",
                    "position",
                    "colors",
                    "animation",
                    "bilingual_layout",
                ):
                    if req not in lo:
                        errors.append(f"lyrics_overlay.{req}: required when mode != 'none'")
            if "font_family" in lo:
                ff = lo["font_family"]
                if ff not in LYRIC_FONT_FAMILIES:
                    errors.append(f"lyrics_overlay.font_family: unsupported family {ff!r}")
                if ff == "CustomAssetFont":
                    faid = lo.get("font_asset_id")
                    if type(faid) is not str or asset_kinds.get(faid) != "font":
                        errors.append(
                            "lyrics_overlay.font_asset_id: must reference declared font asset"
                        )
            if "font_asset_id" in lo and lo["font_asset_id"] is not None:
                _check_safe_id(lo["font_asset_id"], "lyrics_overlay.font_asset_id", errors)
            if "font_size_px" in lo:
                _check_int_range(lo["font_size_px"], "lyrics_overlay.font_size_px", 16, 160, errors)
            if "safe_margin_ratio" in lo:
                smr = lo["safe_margin_ratio"]
                if _check_obj(
                    smr, "lyrics_overlay.safe_margin_ratio", {"horizontal", "vertical"}, set(), errors
                ):
                    _check_num_range(
                        smr.get("horizontal"), "lyrics_overlay.safe_margin_ratio.horizontal", 0.05, 0.25, errors
                    )
                    _check_num_range(
                        smr.get("vertical"), "lyrics_overlay.safe_margin_ratio.vertical", 0.05, 0.25, errors
                    )
            if "position" in lo and lo["position"] not in LYRIC_POSITIONS:
                errors.append("lyrics_overlay.position: invalid position")
            if "colors" in lo:
                cols = lo["colors"]
                if _check_obj(
                    cols,
                    "lyrics_overlay.colors",
                    {"primary_hex", "secondary_hex", "outline_hex", "outline_width_px"},
                    {"shadow_opacity"},
                    errors,
                ):
                    for cf in ("primary_hex", "secondary_hex", "outline_hex"):
                        if type(cols.get(cf)) is not str or not _HEX_COLOR_RE.fullmatch(cols[cf]):
                            errors.append(f"lyrics_overlay.colors.{cf}: invalid hex color")
                    _check_num_range(
                        cols.get("outline_width_px"),
                        "lyrics_overlay.colors.outline_width_px",
                        0.0,
                        12.0,
                        errors,
                    )
                    if "shadow_opacity" in cols:
                        _check_num_range(
                            cols["shadow_opacity"],
                            "lyrics_overlay.colors.shadow_opacity",
                            0.0,
                            1.0,
                            errors,
                        )
            if "animation" in lo and lo["animation"] not in LYRIC_ANIMATIONS:
                errors.append("lyrics_overlay.animation: invalid animation")
            if "bilingual_layout" in lo and lo["bilingual_layout"] not in BILINGUAL_LAYOUTS:
                errors.append("lyrics_overlay.bilingual_layout: invalid layout")
            if "translation_scale" in lo:
                _check_num_range(
                    lo["translation_scale"], "lyrics_overlay.translation_scale", 0.5, 1.0, errors
                )

    # qa_policy
    qp = doc.get("qa_policy")
    if _check_obj(
        qp,
        "qa_policy",
        {
            "max_cut_beat_offset_ms",
            "black_frame_luma_max",
            "max_consecutive_black_frames",
            "freeze_frame_mad_max",
            "max_freeze_ms",
            "silence_db_threshold",
            "max_silence_ms",
            "disk_budget_mb",
        },
        {"flash_step_mad", "require_lyric_safe_margin", "cleanup_temp_cache"},
        errors,
    ):
        _check_int_range(qp.get("max_cut_beat_offset_ms"), "qa_policy.max_cut_beat_offset_ms", 1, 500, errors)
        _check_num_range(qp.get("black_frame_luma_max"), "qa_policy.black_frame_luma_max", 0.0, 32.0, errors)
        _check_int_range(
            qp.get("max_consecutive_black_frames"),
            "qa_policy.max_consecutive_black_frames",
            0,
            240,
            errors,
        )
        _check_num_range(qp.get("freeze_frame_mad_max"), "qa_policy.freeze_frame_mad_max", 0.0, 5.0, errors)
        _check_int_range(qp.get("max_freeze_ms"), "qa_policy.max_freeze_ms", 200, 30000, errors)
        _check_num_range(
            qp.get("silence_db_threshold"), "qa_policy.silence_db_threshold", -90.0, -20.0, errors
        )
        _check_int_range(qp.get("max_silence_ms"), "qa_policy.max_silence_ms", 200, 30000, errors)
        _check_int_range(qp.get("disk_budget_mb"), "qa_policy.disk_budget_mb", 128, 524288, errors)
        if "flash_step_mad" in qp:
            _check_num_range(qp["flash_step_mad"], "qa_policy.flash_step_mad", 8.0, 128.0, errors)
        if "require_lyric_safe_margin" in qp and type(qp["require_lyric_safe_margin"]) is not bool:
            errors.append("qa_policy.require_lyric_safe_margin: expected boolean")
        if "cleanup_temp_cache" in qp and type(qp["cleanup_temp_cache"]) is not bool:
            errors.append("qa_policy.cleanup_temp_cache: expected boolean")

    return {"ok": not errors, "errors": errors}


# ---------------------------------------------------------------------------
# 3. render_artifact_receipt.v1 validator
# ---------------------------------------------------------------------------

def _check_int_pair(val: Any, where: str, errors: list[str]) -> None:
    if type(val) is not list or len(val) != 2:
        errors.append(f"{where}: expected 2-element integer array")
        return
    if not _is_int(val[0]) or val[0] < 0:
        errors.append(f"{where}[0]: expected integer >= 0")
    if not _is_int(val[1]) or val[1] < 1:
        errors.append(f"{where}[1]: expected integer >= 1")
    if _is_int(val[0]) and _is_int(val[1]) and val[1] <= val[0]:
        errors.append(f"{where}: end must be > start")


def validate_render_artifact_receipt(doc: Any) -> dict[str, Any]:
    """Validate a ``render_artifact_receipt.v1`` document and status/exit invariants."""
    errors: list[str] = []
    if not _check_obj(
        doc,
        "render_artifact_receipt",
        {
            "schema_version",
            "job_id",
            "project_id",
            "idempotency_key",
            "input_job_sha256",
            "timeline_sha256",
            "render_mode",
            "paid",
            "status",
            "exit_code",
            "started_at",
            "finished_at",
            "next_action",
            "errors",
            "artifacts",
            "media_probe",
            "qa",
            "reproducibility",
        },
        set(),
        errors,
    ):
        return {"ok": False, "errors": errors}

    _check_no_second_keys(doc, "render_artifact_receipt", errors)
    if doc.get("schema_version") != RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION:
        errors.append(f"schema_version: expected {RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION!r}")
    _check_safe_id(doc.get("job_id"), "job_id", errors)
    _check_safe_id(doc.get("project_id"), "project_id", errors)
    ikey = doc.get("idempotency_key")
    if type(ikey) is not str or not _IDEMPOTENCY_KEY_RE.fullmatch(ikey):
        errors.append("idempotency_key: invalid format")
    _check_sha256(doc.get("input_job_sha256"), "input_job_sha256", errors, nullable=True)
    _check_sha256(doc.get("timeline_sha256"), "timeline_sha256", errors, nullable=True)
    if doc.get("render_mode") not in RENDER_MODES:
        errors.append(f"render_mode: expected one of {sorted(RENDER_MODES)}")
    if type(doc.get("paid")) is not bool:
        errors.append("paid: expected boolean")
    elif doc.get("render_mode") == "code_motion" and doc.get("paid") is True:
        errors.append("paid: render_mode=='code_motion' requires paid=false")

    status = doc.get("status")
    if status not in RECEIPT_STATUS_EXIT:
        errors.append("status: expected 'ok', 'failed', or 'needs_review'")
    exit_code = doc.get("exit_code")
    if not _is_int(exit_code) or exit_code not in (0, 1, 2):
        errors.append("exit_code: expected integer 0, 1, or 2")
    elif status in RECEIPT_STATUS_EXIT and exit_code != RECEIPT_STATUS_EXIT[status]:
        errors.append(
            f"exit_code: status {status!r} requires exit_code={RECEIPT_STATUS_EXIT[status]}"
        )

    if not _is_iso_dt(doc.get("started_at")):
        errors.append("started_at: expected timezone-aware ISO-8601 datetime")
    if not _is_iso_dt(doc.get("finished_at")):
        errors.append("finished_at: expected timezone-aware ISO-8601 datetime")

    na = doc.get("next_action")
    if na is not None and (type(na) is not str or not (1 <= len(na.strip()) <= 256)):
        errors.append("next_action: expected non-empty string or null")

    # errors[]
    err_list = doc.get("errors")
    if type(err_list) is not list or len(err_list) > 256:
        errors.append("errors: expected list with <= 256 items")
    else:
        for i, item in enumerate(err_list):
            w = f"errors[{i}]"
            if _check_obj(
                item,
                w,
                {"code", "severity", "message", "retryable"},
                {"shot_id", "detail"},
                errors,
            ):
                if type(item.get("code")) is not str or not _ERROR_CODE_RE.fullmatch(item["code"]):
                    errors.append(f"{w}.code: invalid error code")
                if item.get("severity") not in ("warning", "blocker"):
                    errors.append(f"{w}.severity: expected 'warning' or 'blocker'")
                if type(item.get("message")) is not str or not (1 <= len(item["message"]) <= 1000):
                    errors.append(f"{w}.message: expected 1..1000 char string")
                if type(item.get("retryable")) is not bool:
                    errors.append(f"{w}.retryable: expected boolean")
                if "shot_id" in item:
                    _check_shot_id(item["shot_id"], f"{w}.shot_id", errors, nullable=True)
                if "detail" in item:
                    det = item["detail"]
                    if type(det) is not dict:
                        errors.append(f"{w}.detail: expected object")
                    else:
                        for dk, dv in det.items():
                            if type(dk) is not str or not _DETAIL_KEY_RE.fullmatch(dk):
                                errors.append(f"{w}.detail: invalid key {dk!r}")
                            if dv is not None and type(dv) not in (str, int, float, bool):
                                errors.append(f"{w}.detail.{dk}: expected scalar value")
                            if type(dv) is float and not math.isfinite(dv):
                                errors.append(f"{w}.detail.{dk}: non-finite float")

    # artifacts[]
    artifacts = doc.get("artifacts")
    artifact_roles: set[str] = set()
    if type(artifacts) is not list or len(artifacts) > 512:
        errors.append("artifacts: expected list with <= 512 items")
    else:
        for i, art in enumerate(artifacts):
            w = f"artifacts[{i}]"
            if _check_obj(
                art,
                w,
                {"role", "relpath", "size_bytes", "sha256"},
                {"plan_stamp", "shot_id"},
                errors,
            ):
                role = art.get("role")
                if role not in ARTIFACT_ROLES:
                    errors.append(f"{w}.role: invalid artifact role {role!r}")
                else:
                    artifact_roles.add(role)
                _check_relpath(art.get("relpath"), f"{w}.relpath", errors)
                _check_int_range(art.get("size_bytes"), f"{w}.size_bytes", 1, None, errors)
                _check_sha256(art.get("sha256"), f"{w}.sha256", errors)
                if "plan_stamp" in art and art["plan_stamp"] is not None:
                    if type(art["plan_stamp"]) is not str or not _PLAN_STAMP_RE.fullmatch(
                        art["plan_stamp"]
                    ):
                        errors.append(f"{w}.plan_stamp: invalid plan_stamp format")
                if "shot_id" in art:
                    _check_shot_id(art["shot_id"], f"{w}.shot_id", errors, nullable=True)

    # media_probe
    mp = doc.get("media_probe")
    if mp is not None:
        if _check_obj(
            mp,
            "media_probe",
            {
                "frame_count",
                "fps_int",
                "avg_fps",
                "width",
                "height",
                "duration_ms",
                "video_codec",
                "audio_codec",
                "audio_sample_rate_hz",
                "audio_channels",
                "pix_fmt",
                "color_space",
                "integrated_lufs",
                "true_peak_dbtp",
            },
            {"color_primaries", "color_transfer", "pcm_sha256"},
            errors,
        ):
            _check_int_range(mp.get("frame_count"), "media_probe.frame_count", 1, None, errors)
            _check_int_range(mp.get("fps_int"), "media_probe.fps_int", 1, 120, errors)
            _check_num_range(
                mp.get("avg_fps"), "media_probe.avg_fps", None, 240.0, errors, exclusive_min=0.0
            )
            _check_int_range(mp.get("width"), "media_probe.width", 2, 4096, errors)
            _check_int_range(mp.get("height"), "media_probe.height", 2, 4096, errors)
            if _is_int(mp.get("width")) and mp["width"] % 2 != 0:
                errors.append("media_probe.width: must be even")
            if _is_int(mp.get("height")) and mp["height"] % 2 != 0:
                errors.append("media_probe.height: must be even")
            _check_int_range(mp.get("duration_ms"), "media_probe.duration_ms", 1, None, errors)
            for sf in ("video_codec", "pix_fmt"):
                if type(mp.get(sf)) is not str or not (1 <= len(mp[sf]) <= 32):
                    errors.append(f"media_probe.{sf}: expected 1..32 char string")
            for nsf in ("audio_codec", "color_space", "color_primaries", "color_transfer"):
                if nsf in mp and mp[nsf] is not None:
                    if type(mp[nsf]) is not str or not (1 <= len(mp[nsf]) <= 32):
                        errors.append(f"media_probe.{nsf}: expected 1..32 char string or null")
            _check_int_range(
                mp.get("audio_sample_rate_hz"),
                "media_probe.audio_sample_rate_hz",
                8000,
                192000,
                errors,
                nullable=True,
            )
            _check_int_range(
                mp.get("audio_channels"),
                "media_probe.audio_channels",
                1,
                8,
                errors,
                nullable=True,
            )
            _check_num_range(
                mp.get("integrated_lufs"), "media_probe.integrated_lufs", -70.0, 0.0, errors, nullable=True
            )
            _check_num_range(
                mp.get("true_peak_dbtp"), "media_probe.true_peak_dbtp", -96.0, 6.0, errors, nullable=True
            )
            if "pcm_sha256" in mp:
                _check_sha256(mp["pcm_sha256"], "media_probe.pcm_sha256", errors, nullable=True)

    # qa
    qa = doc.get("qa")
    qa_verify_ok = False
    beat_pass = False
    rework_count = 0
    if _check_obj(
        qa,
        "qa",
        {"verify_ok", "beat_cut_sync", "anomalies", "lyric_safe_margin", "unchecked", "rework_shots"},
        set(),
        errors,
    ):
        if type(qa.get("verify_ok")) is not bool:
            errors.append("qa.verify_ok: expected boolean")
        else:
            qa_verify_ok = qa["verify_ok"]
        bcs = qa.get("beat_cut_sync")
        if _check_obj(
            bcs,
            "qa.beat_cut_sync",
            {"threshold_ms", "cuts_evaluated", "max_offset_ms", "mean_offset_ms", "pass", "outliers"},
            {"p95_offset_ms"},
            errors,
        ):
            _check_int_range(bcs.get("threshold_ms"), "qa.beat_cut_sync.threshold_ms", 1, None, errors)
            _check_int_range(bcs.get("cuts_evaluated"), "qa.beat_cut_sync.cuts_evaluated", 0, None, errors)
            _check_int_range(
                bcs.get("max_offset_ms"), "qa.beat_cut_sync.max_offset_ms", 0, None, errors, nullable=True
            )
            _check_int_range(
                bcs.get("mean_offset_ms"), "qa.beat_cut_sync.mean_offset_ms", 0, None, errors, nullable=True
            )
            if "p95_offset_ms" in bcs:
                _check_int_range(
                    bcs.get("p95_offset_ms"), "qa.beat_cut_sync.p95_offset_ms", 0, None, errors, nullable=True
                )
            if type(bcs.get("pass")) is not bool:
                errors.append("qa.beat_cut_sync.pass: expected boolean")
            else:
                beat_pass = bcs["pass"]
            outliers = bcs.get("outliers")
            if type(outliers) is not list:
                errors.append("qa.beat_cut_sync.outliers: expected list")
            else:
                for i, ol in enumerate(outliers):
                    w = f"qa.beat_cut_sync.outliers[{i}]"
                    if _check_obj(
                        ol, w, {"shot_id", "cut_frame", "nearest_beat_frame", "offset_ms"}, set(), errors
                    ):
                        _check_shot_id(ol.get("shot_id"), f"{w}.shot_id", errors)
                        _check_int_range(ol.get("cut_frame"), f"{w}.cut_frame", 0, None, errors)
                        _check_int_range(
                            ol.get("nearest_beat_frame"), f"{w}.nearest_beat_frame", 0, None, errors
                        )
                        _check_int_range(ol.get("offset_ms"), f"{w}.offset_ms", 0, None, errors)

        anom = qa.get("anomalies")
        if _check_obj(
            anom,
            "qa.anomalies",
            {"black_frames", "freeze_frames", "silence_gaps", "flash_frames"},
            set(),
            errors,
        ):
            bf = anom.get("black_frames")
            if _check_obj(
                bf, "qa.anomalies.black_frames", {"detected", "count", "max_consecutive", "ranges"}, set(), errors
            ):
                if type(bf.get("detected")) is not bool:
                    errors.append("qa.anomalies.black_frames.detected: expected bool")
                _check_int_range(bf.get("count"), "qa.anomalies.black_frames.count", 0, None, errors)
                _check_int_range(
                    bf.get("max_consecutive"), "qa.anomalies.black_frames.max_consecutive", 0, None, errors
                )
                if type(bf.get("ranges")) is not list:
                    errors.append("qa.anomalies.black_frames.ranges: expected list")
                else:
                    for i, r in enumerate(bf["ranges"]):
                        _check_int_pair(r, f"qa.anomalies.black_frames.ranges[{i}]", errors)
            ff = anom.get("freeze_frames")
            if _check_obj(
                ff, "qa.anomalies.freeze_frames", {"detected", "count", "max_duration_ms", "shot_ids"}, set(), errors
            ):
                if type(ff.get("detected")) is not bool:
                    errors.append("qa.anomalies.freeze_frames.detected: expected bool")
                _check_int_range(ff.get("count"), "qa.anomalies.freeze_frames.count", 0, None, errors)
                _check_int_range(
                    ff.get("max_duration_ms"), "qa.anomalies.freeze_frames.max_duration_ms", 0, None, errors
                )
                if type(ff.get("shot_ids")) is not list:
                    errors.append("qa.anomalies.freeze_frames.shot_ids: expected list")
                else:
                    for i, sid in enumerate(ff["shot_ids"]):
                        _check_shot_id(sid, f"qa.anomalies.freeze_frames.shot_ids[{i}]", errors)
            sg = anom.get("silence_gaps")
            if _check_obj(
                sg, "qa.anomalies.silence_gaps", {"detected", "count", "max_duration_ms", "ranges_ms"}, set(), errors
            ):
                if type(sg.get("detected")) is not bool:
                    errors.append("qa.anomalies.silence_gaps.detected: expected bool")
                _check_int_range(sg.get("count"), "qa.anomalies.silence_gaps.count", 0, None, errors)
                _check_int_range(
                    sg.get("max_duration_ms"), "qa.anomalies.silence_gaps.max_duration_ms", 0, None, errors
                )
                if type(sg.get("ranges_ms")) is not list:
                    errors.append("qa.anomalies.silence_gaps.ranges_ms: expected list")
                else:
                    for i, r in enumerate(sg["ranges_ms"]):
                        _check_int_pair(r, f"qa.anomalies.silence_gaps.ranges_ms[{i}]", errors)
            fl = anom.get("flash_frames")
            if _check_obj(
                fl, "qa.anomalies.flash_frames", {"detected", "count", "frames"}, set(), errors
            ):
                if type(fl.get("detected")) is not bool:
                    errors.append("qa.anomalies.flash_frames.detected: expected bool")
                _check_int_range(fl.get("count"), "qa.anomalies.flash_frames.count", 0, None, errors)
                if type(fl.get("frames")) is not list:
                    errors.append("qa.anomalies.flash_frames.frames: expected list")
                else:
                    for i, fr in enumerate(fl["frames"]):
                        _check_int_range(fr, f"qa.anomalies.flash_frames.frames[{i}]", 0, None, errors)

        lsm = qa.get("lyric_safe_margin")
        if _check_obj(
            lsm,
            "qa.lyric_safe_margin",
            {
                "checked",
                "mode",
                "pass",
                "min_horizontal_margin_ratio",
                "min_vertical_margin_ratio",
                "overflow_line_ids",
            },
            set(),
            errors,
        ):
            if type(lsm.get("checked")) is not bool:
                errors.append("qa.lyric_safe_margin.checked: expected bool")
            if lsm.get("mode") not in LYRIC_MODES:
                errors.append("qa.lyric_safe_margin.mode: invalid mode")
            if lsm.get("pass") is not None and type(lsm.get("pass")) is not bool:
                errors.append("qa.lyric_safe_margin.pass: expected bool or null")
            _check_num_range(
                lsm.get("min_horizontal_margin_ratio"),
                "qa.lyric_safe_margin.min_horizontal_margin_ratio",
                0.0,
                0.5,
                errors,
                nullable=True,
            )
            _check_num_range(
                lsm.get("min_vertical_margin_ratio"),
                "qa.lyric_safe_margin.min_vertical_margin_ratio",
                0.0,
                0.5,
                errors,
                nullable=True,
            )
            ol_ids = lsm.get("overflow_line_ids")
            if type(ol_ids) is not list:
                errors.append("qa.lyric_safe_margin.overflow_line_ids: expected list")
            else:
                for i, lid in enumerate(ol_ids):
                    _check_safe_id(lid, f"qa.lyric_safe_margin.overflow_line_ids[{i}]", errors)

        unch = qa.get("unchecked")
        if type(unch) is not list or len(set(unch)) != len(unch):
            errors.append("qa.unchecked: expected list of unique strings")
        else:
            for i, u in enumerate(unch):
                if type(u) is not str or not (1 <= len(u) <= 128):
                    errors.append(f"qa.unchecked[{i}]: expected 1..128 char string")

        rw = qa.get("rework_shots")
        if type(rw) is not list:
            errors.append("qa.rework_shots: expected list")
        else:
            rework_count = len(rw)
            for i, item in enumerate(rw):
                w = f"qa.rework_shots[{i}]"
                if _check_obj(
                    item, w, {"shot_id", "severity", "reasons", "frame_range", "detail"}, set(), errors
                ):
                    _check_shot_id(item.get("shot_id"), f"{w}.shot_id", errors)
                    if item.get("severity") not in ("warning", "blocker"):
                        errors.append(f"{w}.severity: expected 'warning' or 'blocker'")
                    reasons = item.get("reasons")
                    if (
                        type(reasons) is not list
                        or not reasons
                        or len(set(reasons)) != len(reasons)
                        or any(r not in REWORK_REASONS for r in reasons)
                    ):
                        errors.append(f"{w}.reasons: expected non-empty unique rework reasons")
                    _check_int_pair(item.get("frame_range"), f"{w}.frame_range", errors)
                    if type(item.get("detail")) is not str or not (1 <= len(item["detail"]) <= 512):
                        errors.append(f"{w}.detail: expected 1..512 char string")

    # reproducibility
    rep = doc.get("reproducibility")
    if _check_obj(
        rep,
        "reproducibility",
        {
            "avs_version",
            "template_catalog_version",
            "templates_used",
            "input_digests",
            "ffmpeg_version",
            "ffprobe_version",
            "python_version",
            "platform",
            "render_elapsed_ms",
            "peak_temp_disk_mb",
            "temp_cache_cleaned",
        },
        set(),
        errors,
    ):
        for sf, lim in (
            ("avs_version", 64),
            ("template_catalog_version", 64),
            ("ffmpeg_version", 64),
            ("ffprobe_version", 64),
            ("python_version", 32),
            ("platform", 64),
        ):
            v = rep.get(sf)
            if type(v) is not str or not (1 <= len(v) <= lim):
                errors.append(f"reproducibility.{sf}: expected 1..{lim} char string")
        tu = rep.get("templates_used")
        if type(tu) is not list:
            errors.append("reproducibility.templates_used: expected list")
        else:
            for i, row in enumerate(tu):
                w = f"reproducibility.templates_used[{i}]"
                if _check_obj(row, w, {"template_id", "template_version", "shot_count"}, set(), errors):
                    if type(row.get("template_id")) is not str or not (1 <= len(row["template_id"]) <= 64):
                        errors.append(f"{w}.template_id: invalid string")
                    if type(row.get("template_version")) is not str or not _SEMVER_RE.fullmatch(
                        row["template_version"]
                    ):
                        errors.append(f"{w}.template_version: expected semver")
                    _check_int_range(row.get("shot_count"), f"{w}.shot_count", 1, None, errors)
        dig = rep.get("input_digests")
        if type(dig) is not dict:
            errors.append("reproducibility.input_digests: expected object")
        else:
            for k, v in dig.items():
                if type(k) is not str or not _DIGEST_KEY_RE.fullmatch(k):
                    errors.append(f"reproducibility.input_digests: invalid key {k!r}")
                _check_sha256(v, f"reproducibility.input_digests[{k!r}]", errors)
            if not errors and isinstance(artifacts, list):
                for i, art in enumerate(artifacts):
                    if art["role"] not in ("final_mv", "clean_mv", "shot_clip"):
                        continue
                    if not (art.get("plan_stamp") or "").startswith("avs-hybrid-v1:"):
                        continue  # The frozen contract also accepts legacy avs-v1 stamps.
                    if (
                        "job" not in dig or dig["job"] != doc.get("input_job_sha256")
                        or "music_timeline" not in dig
                        or dig["music_timeline"] != doc.get("timeline_sha256")
                        or art["plan_stamp"] != hybrid_plan_stamp(art["role"], dig)
                    ):
                        errors.append(f"artifacts[{i}].plan_stamp: role or input digest mismatch")
        _check_int_range(rep.get("render_elapsed_ms"), "reproducibility.render_elapsed_ms", 0, None, errors)
        _check_num_range(rep.get("peak_temp_disk_mb"), "reproducibility.peak_temp_disk_mb", 0.0, None, errors)
        if type(rep.get("temp_cache_cleaned")) is not bool:
            errors.append("reproducibility.temp_cache_cleaned: expected boolean")

    # Cross-field status invariants
    if status == "ok":
        if type(doc.get("input_job_sha256")) is not str:
            errors.append("status=='ok': input_job_sha256 must be non-null")
        if type(doc.get("timeline_sha256")) is not str:
            errors.append("status=='ok': timeline_sha256 must be non-null")
        if type(err_list) is list and any(
            isinstance(item, dict) and item.get("severity") == "blocker" for item in err_list
        ):
            errors.append("status=='ok': errors must not contain severity=='blocker'")
        if "final_mv" not in artifact_roles:
            errors.append("status=='ok': artifacts must include role='final_mv'")
        if mp is None:
            errors.append("status=='ok': media_probe must be non-null")
        if not qa_verify_ok:
            errors.append("status=='ok': qa.verify_ok must be true")
        if not beat_pass:
            errors.append("status=='ok': qa.beat_cut_sync.pass must be true")
        if rework_count > 0:
            errors.append("status=='ok': qa.rework_shots must be empty")
    elif status == "failed":
        if not (type(na) is str and na.strip()):
            errors.append("status=='failed': next_action must be non-empty")
        if not (type(err_list) is list and len(err_list) >= 1):
            errors.append("status=='failed': errors must contain at least one entry")
    elif status == "needs_review":
        if not (type(na) is str and na.strip()):
            errors.append("status=='needs_review': next_action must be non-empty")

    return {"ok": not errors, "errors": errors}
