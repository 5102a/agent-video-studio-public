"""Blind review packing and receipt verification for AVS.

The packer is deliberately independent from generation and inspection code:

- input is a JSON request from the generation side (including the editorial
  request shape with `movie`, `sha256`, `fingerprint`, `title`, `shots`, and
  component/candidate metadata);
- output is a fresh reviewer directory containing only `manifest.json` and a
  copied anonymous media file under `media/`;
- the mapping from `blind_id` to the original request/media paths is written
  to a separate private sibling directory by default (or to an explicit
  `mapping_path`/`mapping_dir` outside the pack);
- no media decoder, renderer, model, network call, or subprocess is invoked.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .eval_schema import (
    DIMENSIONS,
    REQUIRED_GATE_IDS,
    RUBRIC_VERSION,
    SCHEMA_VERSION,
    EvalSchemaError,
    evaluate_hard_gates,
    format_timestamp,
    loads_eval_json,
    parse_timestamp,
    utc_now,
    validate_eval_schema,
)

BLIND_MANIFEST_VERSION = "avs.blind_manifest.v1"
BLIND_MAPPING_VERSION = "avs.blind_mapping.v1"
MAX_REQUEST_BYTES = 1024 * 1024
COPY_CHUNK_BYTES = 1024 * 1024
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_RUBRIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_SAFE_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9]{1,8}$")

# Parent directories such as Temp, Users, AppData, and workspace names are
# too generic to scan as standalone identifiers: for example, "Temp" is a
# substring of the manifest's "spatiotemporal_consistency".  Keep private
# or distinctive path segments (such as a workspace folder or an encoded
# asset directory), while omitting generic platform/container names.
_GENERIC_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "agent",
        "aesthetic",
        "appdata",
        "assets",
        "audio",
        "av",
        "avs",
        "av_sync",
        "blind",
        "blind_id",
        "bytes",
        "cache",
        "clips",
        "code",
        "created",
        "created_at",
        "data",
        "desktop",
        "documents",
        "docs",
        "downloads",
        "end",
        "eval",
        "files",
        "fingerprint",
        "fps",
        "frame",
        "frames",
        "gates",
        "hard",
        "home",
        "images",
        "index",
        "integrity",
        "integrity_sha256",
        "local",
        "manifest",
        "mapping_sha256",
        "media",
        "media_path",
        "media_sha256",
        "music",
        "narrative",
        "onedrive",
        "output",
        "outputs",
        "path",
        "paths",
        "program",
        "programdata",
        "project",
        "projects",
        "repo",
        "repos",
        "required",
        "required_dimensions",
        "required_hard_gates",
        "request",
        "review",
        "renders",
        "root",
        "rubric",
        "rubric_version",
        "schema",
        "schema_version",
        "score",
        "scores",
        "sha",
        "sha256",
        "size",
        "size_bytes",
        "spatiotemporal_consistency",
        "start",
        "src",
        "sync",
        "system",
        "temp",
        "test",
        "tests",
        "technical",
        "technical_hard",
        "time",
        "timeline",
        "tmp",
        "tools",
        "users",
        "version",
        "video",
        "videos",
        "windows",
        "work",
        "workspace",
        "workspaces",
    }
)

MANIFEST_FIELDS: frozenset[str] = frozenset(
    {
        "schema_version",
        "blind_id",
        "fingerprint",
        "media_sha256",
        "rubric_version",
        "media_path",
        "media",
        "timeline",
        "fps",
        "files",
        "created_at",
        "required_dimensions",
        "required_hard_gates",
        "mapping_sha256",
        "integrity_sha256",
    }
)
MANIFEST_REQUIRED_FIELDS: frozenset[str] = frozenset(
    {
        "schema_version",
        "blind_id",
        "fingerprint",
        "media_sha256",
        "rubric_version",
        "media_path",
        "media",
        "timeline",
        "files",
        "created_at",
        "required_dimensions",
        "required_hard_gates",
        "mapping_sha256",
        "integrity_sha256",
    }
)


class BlindReviewError(ValueError):
    """Raised when a request, path, or output cannot be packed safely."""


def _is_sha256(value: Any) -> bool:
    return type(value) is str and _SHA256_RE.fullmatch(value) is not None


def _is_nonempty_text(value: Any) -> bool:
    return type(value) is str and bool(value.strip()) and "\x00" not in value


def _is_finite_number(value: Any) -> bool:
    return (type(value) is int) or (type(value) is float and math.isfinite(value))


def _has_parent_traversal(path: Path) -> bool:
    return any(part == ".." for part in path.parts)


def _is_link_or_reparse(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_ATTR)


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


def _reject_link_chain(path: Path, *, label: str, include_missing: bool = False) -> None:
    """Reject a symlink/reparse point at `path` or any existing ancestor."""
    current = path
    seen: set[str] = set()
    while True:
        key = os.path.normcase(os.path.abspath(os.fspath(current)))
        if key in seen:
            break
        seen.add(key)
        if os.path.lexists(current):
            if _is_link_or_reparse(current) and not _is_macos_system_alias(current):
                raise BlindReviewError(f"{label} is a symlink or reparse point")
        elif include_missing:
            # A missing leaf is acceptable for a fresh output path, but its
            # existing ancestors still must not be redirects.
            pass
        parent = current.parent
        if parent == current:
            break
        current = parent


def _require_regular_file(path: Path, *, label: str) -> None:
    _reject_link_chain(path, label=label)
    if not os.path.lexists(path):
        raise BlindReviewError(f"{label} does not exist")
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise BlindReviewError(f"{label} cannot be inspected: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise BlindReviewError(f"{label} must be a regular file")


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _load_request(request_path: Path) -> tuple[dict[str, Any], bytes, str]:
    _require_regular_file(request_path, label="request")
    if _has_parent_traversal(request_path):
        raise BlindReviewError("request path must not contain '..'")
    try:
        with request_path.open("rb") as stream:
            raw = stream.read(MAX_REQUEST_BYTES + 1)
    except OSError as exc:
        raise BlindReviewError(f"request cannot be read: {exc}") from exc
    if len(raw) > MAX_REQUEST_BYTES:
        raise BlindReviewError(f"request exceeds {MAX_REQUEST_BYTES} bytes")
    try:
        doc = loads_eval_json(raw, max_bytes=MAX_REQUEST_BYTES)
    except (EvalSchemaError, TypeError, ValueError) as exc:
        raise BlindReviewError(f"request JSON is invalid: {exc}") from exc
    if type(doc) is not dict:
        raise BlindReviewError("request JSON must be an object")
    return doc, raw, hashlib.sha256(raw).hexdigest()


def _extract_media_value(request: dict[str, Any]) -> str:
    keys = (
        "movie",
        "media_path",
        "media",
        "video_path",
        "video",
        "output",
        "artifact_path",
    )
    found: list[tuple[str, Any]] = []
    for key in keys:
        if key in request:
            found.append((key, request[key]))
    if not found:
        raise BlindReviewError("request is missing a media path")
    values: list[str] = []
    for key, value in found:
        if type(value) is str:
            values.append(value)
        elif type(value) is dict and type(value.get("path")) is str:
            values.append(value["path"])
        else:
            raise BlindReviewError(f"request field {key!r} is not a media path")
    if len(set(values)) != 1:
        raise BlindReviewError("request contains conflicting media paths")
    return values[0]


def _validate_request_media_path(raw_value: str, request_path: Path) -> Path:
    if not _is_nonempty_text(raw_value):
        raise BlindReviewError("media path must be non-empty text")
    raw_path = Path(raw_value)
    if _has_parent_traversal(raw_path):
        raise BlindReviewError("media path traversal is not allowed")
    looks_absolute = (
        raw_path.is_absolute()
        or raw_value.startswith(("/", "\\\\", "//"))
        or re.match(r"^[A-Za-z]:[\\/]", raw_value) is not None
    )
    if looks_absolute:
        # Generation-side editorial requests store the movie as an absolute
        # path. Accept that local compatibility shape only when it stays near
        # the request (the request's own directory or its parent project
        # directory), never an arbitrary filesystem path.
        candidate = raw_path
        _reject_link_chain(candidate, label="media path")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise BlindReviewError(f"media path cannot be resolved: {exc}") from exc
        allowed_roots = {
            request_path.resolve().parent,
            request_path.resolve().parent.parent,
        }
        if not any(_path_is_within(resolved, root) for root in allowed_roots):
            raise BlindReviewError("absolute media path escapes the request scope")
        return resolved
    if "\\" in raw_value or ":" in raw_value:
        raise BlindReviewError("media path must use portable relative separators")
    candidate = request_path.parent / raw_path
    _reject_link_chain(candidate, label="media path")
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise BlindReviewError(f"media path cannot be resolved: {exc}") from exc
    if not _path_is_within(resolved, request_path.parent.resolve()):
        raise BlindReviewError("media path escapes the request directory")
    return resolved


def _declared_media_hashes(request: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    for key in ("sha256", "media_sha256", "media_hash"):
        if key in request:
            value = request[key]
            if not _is_sha256(value):
                raise BlindReviewError(f"request {key} must be 64 lowercase hex characters")
            values.add(value)
    if len(values) > 1:
        raise BlindReviewError("request contains conflicting media SHA-256 values")
    return values


def _declared_fingerprint(request: dict[str, Any], fallback: str) -> str:
    if "fingerprint" not in request:
        return fallback
    value = request["fingerprint"]
    if not _is_sha256(value):
        raise BlindReviewError("request fingerprint must be 64 lowercase hex characters")
    return value


def _safe_suffix(media_path: Path) -> str:
    suffix = media_path.suffix
    if _SAFE_SUFFIX_RE.fullmatch(suffix):
        return suffix.lower()
    return ".bin"


def _normalise_timeline(request: dict[str, Any]) -> list[dict[str, int]]:
    shots = request.get("shots")
    if shots is None:
        return []
    if type(shots) is not list:
        raise BlindReviewError("request shots must be a list")
    timeline: list[dict[str, int]] = []
    for index, shot in enumerate(shots, start=1):
        if type(shot) is not dict:
            raise BlindReviewError(f"request shot {index} must be an object")
        start = shot.get("start")
        end = shot.get("end")
        frames = shot.get("frames")
        if type(start) is not int or type(end) is not int:
            if type(frames) is int and frames > 0:
                start = 0 if index == 1 else timeline[-1]["end_frame"]
                end = start + frames
            else:
                raise BlindReviewError(f"request shot {index} needs integer frame ranges")
        if start < 0 or end <= start:
            raise BlindReviewError(f"request shot {index} has an invalid frame range")
        if frames is not None and (type(frames) is not int or frames != end - start):
            raise BlindReviewError(f"request shot {index} frames disagree with its range")
        timeline.append(
            {
                "index": index,
                "start_frame": start,
                "end_frame": end,
                "frames": end - start,
            }
        )
    return timeline


def _copy_media_readonly(source: Path, destination: Path) -> tuple[str, int]:
    """Copy a regular file in binary mode and return its SHA-256 and byte size."""
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as src, destination.open("xb") as dst:
        while True:
            chunk = src.read(COPY_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            dst.write(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(COPY_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _blind_id(salt: str | bytes, request_digest: str, media_digest: str) -> str:
    if type(salt) is str:
        salt_bytes = salt.encode("utf-8")
    elif type(salt) is bytes:
        salt_bytes = salt
    else:
        raise BlindReviewError("salt must be str or bytes")
    if not salt_bytes:
        raise BlindReviewError("salt must not be empty")
    nonce = secrets.token_bytes(16)
    message = b"\0".join(
        (nonce, bytes.fromhex(request_digest), bytes.fromhex(media_digest))
    )
    return hmac.new(salt_bytes, message, hashlib.sha256).hexdigest()


def _collect_sensitive_tokens(request: dict[str, Any], request_path: Path, media_path: Path) -> list[str]:
    tokens: set[str] = set()
    for value in (
        str(request_path),
        str(request_path.resolve()),
        str(media_path),
        str(media_path.resolve()),
    ):
        if value:
            _add_path_tokens(value, tokens)
    identity_keys = (
        "title",
        "description",
        "project_description",
        "fragment",
        "prompt",
        "model",
        "model_name",
        "model_id",
        "generator",
        "generator_id",
        "generator_name",
        "component",
        "component_id",
        "candidates",
        "candidate_sources",
        "priority",
        "sheet",
        "sheet_path",
        "report",
        "report_path",
    )
    for key in identity_keys:
        value = request.get(key)
        if _is_nonempty_text(value):
            tokens.add(value.strip())
    for key in ("components", "shots", "beats", "candidates"):
        value = request.get(key)
        if type(value) is dict:
            if key in {"components", "candidates"}:
                tokens.update(str(k) for k in value if _is_nonempty_text(str(k)))
            for item in value.values():
                _collect_nested_tokens(item, tokens)
        elif type(value) is list:
            for item in value:
                _collect_nested_tokens(item, tokens)
        elif _is_nonempty_text(value):
            tokens.add(value.strip())
    # Also collect nested path-like values and metadata anywhere in the
    # request (for example component source paths or candidate origins).
    _collect_nested_tokens(request, tokens)
    # Explicit identity fields may be short (for example "UniqueTitleXYZ"
    # or a short title); keep every non-empty identity token at least two
    # characters, while generic 1-character values would be unusable.
    return sorted(
        (token for token in tokens if len(token.strip()) >= 2),
        key=len,
        reverse=True,
    )


_SENSITIVE_NESTED_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "name",
        "description",
        "intent",
        "prompt",
        "path",
        "source",
        "sources",
        "model",
        "model_name",
        "model_id",
        "generator",
        "generator_id",
        "generator_name",
        "title",
        "component",
        "component_id",
        "component_name",
        "candidates",
        "candidate",
        "candidate_sources",
        "source_candidates",
        "candidate_source",
        "origin",
        "origin_id",
        "asset_id",
        "asset_name",
        "project_id",
        "project_name",
        "clip_id",
        "clip_name",
        "priority",
        "movie",
        "media",
        "media_path",
        "video",
        "video_path",
        "output",
        "artifact_path",
        "sheet",
        "sheet_path",
        "report",
        "report_path",
    }
)


_IDENTIFIER_MAP_KEYS: frozenset[str] = frozenset(
    {
        "assets",
        "beats",
        "candidates",
        "candidate_sources",
        "choices",
        "components",
        "shots",
        "source_candidates",
    }
)


def _is_identifier_map_key(key: str) -> bool:
    lowered = key.casefold()
    return lowered in _IDENTIFIER_MAP_KEYS or lowered.endswith(
        ("_candidates", "_components", "_choices")
    )


def _add_path_tokens(value: str, tokens: set[str]) -> None:
    stripped = value.strip()
    if not stripped:
        return
    tokens.add(stripped)
    portable = stripped.replace("\\", "/")
    base = Path(portable).name
    if _is_nonempty_text(base):
        tokens.add(base)
        stem = Path(base).stem
        if _is_nonempty_text(stem):
            tokens.add(stem)
    # Collect every meaningful path segment, not only the final basename.
    # This catches private parent/workspace directories copied into media
    # metadata or file contents.  Drive prefixes such as "C:" and dot
    # traversal segments are structural and are skipped.
    for part in portable.split("/"):
        segment = part.strip()
        if (
            segment
            and segment not in {".", ".."}
            and not re.fullmatch(r"[A-Za-z]:", segment)
            and len(segment) >= 3
            and segment.casefold() not in _GENERIC_PATH_SEGMENTS
        ):
            tokens.add(segment)


def _collect_nested_tokens(
    value: Any,
    tokens: set[str],
    *,
    sensitive: bool = False,
) -> None:
    if _is_nonempty_text(value):
        if sensitive:
            _add_path_tokens(value, tokens)
        return
    if type(value) is list:
        for item in value:
            _collect_nested_tokens(item, tokens, sensitive=sensitive)
        return
    if type(value) is dict:
        for key, item in value.items():
            key_text = str(key) if _is_nonempty_text(str(key)) else ""
            if _is_identifier_map_key(key_text) and type(item) is dict:
                for nested_key in item:
                    nested_text = str(nested_key)
                    if _is_nonempty_text(nested_text):
                        _add_path_tokens(nested_text, tokens)
            child_sensitive = sensitive or key in _SENSITIVE_NESTED_KEYS
            _collect_nested_tokens(item, tokens, sensitive=child_sensitive)


def _token_byte_patterns(tokens: list[str]) -> list[tuple[str, bytes]]:
    """Return case-insensitive byte patterns for UTF-8 and ASCII tokens."""
    patterns: list[tuple[str, bytes]] = []
    seen: set[bytes] = set()
    for token in tokens:
        raw = token.encode("utf-8", "ignore")
        if not raw:
            continue
        # Encode both original and case-folded ASCII variants.  For UTF-8
        # identifiers, casefold is still useful for ASCII-heavy names.
        variants = {raw, token.casefold().encode("utf-8", "ignore")}
        for encoded in variants:
            if not encoded or encoded in seen:
                continue
            seen.add(encoded)
            patterns.append((token, encoded))
    return patterns


def _contains_token(text: str, token: str) -> bool:
    """Case-insensitive match with word boundaries for short tokens.

    Two-character identifiers such as "Id" or "is" are common legitimate
    metadata values and would otherwise collide with structural manifest
    text like ``blind_id`` or ``spatiotemporal_consistency``.  They are
    still scanned, but only as whole identifier tokens.  Tokens of three or
    more characters keep direct substring matching to catch identifiers
    embedded inside binary payloads.
    """
    needle = token.casefold()
    if not needle:
        return False
    haystack = text.casefold()
    if len(needle) >= 3:
        return needle in haystack
    return re.search(
        rf"(?<![a-z0-9_]){re.escape(needle)}(?![a-z0-9_])",
        haystack,
    ) is not None


def _contains_token_bytes(data: bytes, encoded: bytes) -> bool:
    """Byte-level variant of :func:`_contains_token` for streamed media."""
    if not encoded:
        return False
    if len(encoded) >= 3:
        return encoded in data or encoded.lower() in data.lower()
    return re.search(
        rb"(?<![A-Za-z0-9_])" + re.escape(encoded) + rb"(?![A-Za-z0-9_])",
        data,
        flags=re.IGNORECASE,
    ) is not None


def _assert_no_leaks(files: dict[str, bytes], tokens: list[str]) -> None:
    fixed_manifest_tokens = {
        "aesthetic",
        "narrative",
        "spatiotemporal_consistency",
        "av_sync",
        "technical_hard",
        "manifest",
        "media",
        "files",
        "timeline",
        "created_at",
        "schema_version",
        "blind_id",
        "fingerprint",
        "media_sha256",
        "rubric_version",
        "media_path",
        "size_bytes",
        "required_dimensions",
        "required_hard_gates",
        "mapping_sha256",
        "integrity_sha256",
        "index",
        "start_frame",
        "end_frame",
        "frames",
        "fps",
    }
    patterns = _token_byte_patterns(tokens)
    for name, data in files.items():
        for token in tokens:
            if token.casefold() in fixed_manifest_tokens:
                continue
            if _contains_token(name, token):
                raise BlindReviewError(
                    f"mapping/source identifier leaked into pack file name {name!r}"
                )
        try:
            decoded_data = data.decode("utf-8")
        except UnicodeDecodeError:
            decoded_data = None
        for token in tokens:
            if name == "manifest.json" and token.casefold() in fixed_manifest_tokens:
                continue
            # Check both the decoded text and raw bytes.  A token can occur
            # inside binary media data even when the file happens to be valid
            # UTF-8 (for example a JSON or text sidecar copy), and short
            # tokens need boundary matching in both representations.
            if decoded_data is not None and _contains_token(decoded_data, token):
                raise BlindReviewError(
                    f"mapping/source identifier leaked into pack file {name!r}"
                )
        for token, encoded in patterns:
            if name == "manifest.json" and token.casefold() in fixed_manifest_tokens:
                continue
            if _contains_token_bytes(data, encoded):
                raise BlindReviewError(
                    f"mapping/source identifier leaked into pack file {name!r}"
                )


def _assert_file_no_leaks(path: Path, tokens: list[str]) -> None:
    """Stream-scan a copied media file for sensitive request identifiers."""
    encoded_tokens = _token_byte_patterns(tokens)
    if not encoded_tokens:
        return
    overlap = max(len(encoded) for _, encoded in encoded_tokens) - 1
    tail = b""
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(COPY_CHUNK_BYTES)
            if not chunk:
                break
            window = tail + chunk
            for token, encoded in encoded_tokens:
                if _contains_token_bytes(window, encoded):
                    raise BlindReviewError(
                        f"mapping/source identifier leaked into pack media: {token!r}"
                    )
            tail = window[-overlap:] if overlap > 0 else b""


def _manifest_integrity(manifest: dict[str, Any]) -> str:
    body = {key: value for key, value in manifest.items() if key != "integrity_sha256"}
    encoded = json.dumps(
        body,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def mapping_sha256(mapping: dict[str, Any]) -> str:
    """Return the canonical SHA-256 digest of a private mapping document."""
    if type(mapping) is not dict:
        raise BlindReviewError("mapping: expected a JSON object")
    try:
        encoded = json.dumps(
            mapping,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise BlindReviewError(f"mapping cannot be canonicalized: {exc}") from exc
    return hashlib.sha256(encoded).hexdigest()


def _mapping_binding_sha256(mapping: dict[str, Any]) -> str:
    """Digest mapping provenance fields without the circular manifest digest."""
    if type(mapping) is not dict:
        raise BlindReviewError("mapping: expected a JSON object")
    body = {key: value for key, value in mapping.items() if key != "manifest_sha256"}
    try:
        encoded = json.dumps(
            body,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise BlindReviewError(f"mapping cannot be canonicalized: {exc}") from exc
    return hashlib.sha256(encoded).hexdigest()


def _validate_manifest_dict(manifest: Any) -> tuple[list[str], dict[str, Any] | None]:
    errors: list[str] = []
    if type(manifest) is not dict:
        return ["manifest: expected a JSON object"], None
    keys = set(manifest)
    missing = sorted(MANIFEST_REQUIRED_FIELDS - keys)
    unknown = sorted(k for k in keys - MANIFEST_FIELDS if type(k) is str)
    if missing:
        errors.append(f"manifest: missing required fields {missing}")
    if unknown:
        errors.append(f"manifest: unknown fields {unknown}")
    if manifest.get("schema_version") != BLIND_MANIFEST_VERSION:
        errors.append(f"manifest.schema_version: expected {BLIND_MANIFEST_VERSION!r}")
    blind_id = manifest.get("blind_id")
    if type(blind_id) is not str or not _SAFE_ID_RE.fullmatch(blind_id):
        errors.append("manifest.blind_id: expected a safe non-empty identifier")
    for field in ("fingerprint", "media_sha256", "mapping_sha256"):
        if not _is_sha256(manifest.get(field)):
            errors.append(f"manifest.{field}: expected 64 lowercase hex characters")
    rubric = manifest.get("rubric_version")
    if type(rubric) is not str or not _SAFE_RUBRIC_RE.fullmatch(rubric):
        errors.append("manifest.rubric_version: expected a safe non-empty identifier")
    media_path = manifest.get("media_path")
    if (
        type(media_path) is not str
        or not media_path
        or media_path.startswith("/")
        or "\\" in media_path
        or ":" in media_path
        or any(part in ("", ".", "..") for part in media_path.split("/"))
    ):
        errors.append("manifest.media_path: expected a safe relative path")
    media = manifest.get("media")
    if type(media) is not dict:
        errors.append("manifest.media: expected an object")
    else:
        media_unknown = sorted(
            key
            for key in media
            if type(key) is str and key not in {"path", "sha256", "size_bytes"}
        )
        if media_unknown:
            errors.append(f"manifest.media: unknown fields {media_unknown}")
        media_missing = sorted(
            key
            for key in ("path", "sha256", "size_bytes")
            if key not in media
        )
        if media_missing:
            errors.append(f"manifest.media: missing required fields {media_missing}")
        if media.get("path") != media_path:
            errors.append("manifest.media.path: must match media_path")
        if media.get("sha256") != manifest.get("media_sha256"):
            errors.append("manifest.media.sha256: must match media_sha256")
        if type(media.get("size_bytes")) is not int or media["size_bytes"] < 0:
            errors.append("manifest.media.size_bytes: expected a non-negative integer")
    timeline = manifest.get("timeline")
    if type(timeline) is not list:
        errors.append("manifest.timeline: expected a list")
    else:
        for index, item in enumerate(timeline):
            where = f"manifest.timeline[{index}]"
            if type(item) is not dict or set(item) != {
                "index",
                "start_frame",
                "end_frame",
                "frames",
            }:
                errors.append(f"{where}: expected an anonymous frame range object")
                continue
            if any(type(item[key]) is not int for key in item):
                errors.append(f"{where}: all fields must be integers")
            elif item["index"] < 1 or item["start_frame"] < 0 or item["end_frame"] <= item["start_frame"]:
                errors.append(f"{where}: invalid frame range")
            elif item["frames"] != item["end_frame"] - item["start_frame"]:
                errors.append(f"{where}: frames must equal end_frame - start_frame")
    if "fps" in manifest and (not _is_finite_number(manifest["fps"]) or manifest["fps"] <= 0):
        errors.append("manifest.fps: expected a positive finite number")
    files = manifest.get("files")
    if type(files) is not list or not files or any(
        not isinstance(item, str) or not item for item in files
    ):
        errors.append("manifest.files: expected a non-empty list of relative paths")
    else:
        if len(set(files)) != len(files):
            errors.append("manifest.files: duplicate paths are not allowed")
        for item in files:
            if (
                item.startswith("/")
                or "\\" in item
                or ":" in item
                or any(part in ("", ".", "..") for part in item.split("/"))
            ):
                errors.append(f"manifest.files: unsafe relative path {item!r}")
        if media_path not in files or "manifest.json" not in files:
            errors.append("manifest.files: must list manifest.json and the media path")
    created = manifest.get("created_at")
    if parse_timestamp(created) is None:
        errors.append("manifest.created_at: expected a timezone-aware ISO-8601 timestamp")
    if manifest.get("required_dimensions") != list(DIMENSIONS):
        errors.append("manifest.required_dimensions: must match the five fixed dimensions")
    if manifest.get("required_hard_gates") != sorted(REQUIRED_GATE_IDS):
        errors.append("manifest.required_hard_gates: must match required hard gates")
    integrity = manifest.get("integrity_sha256")
    if not _is_sha256(integrity):
        errors.append("manifest.integrity_sha256: expected 64 lowercase hex characters")
    elif integrity != _manifest_integrity(manifest):
        errors.append("manifest.integrity_sha256: manifest integrity check failed")
    return errors, manifest


def validate_blind_manifest(
    manifest: Any,
    *,
    pack_dir: str | Path | None = None,
    now: datetime | None = None,
    max_age_seconds: float | None = None,
) -> dict[str, Any]:
    """Validate a blind manifest and, when given, the pack files on disk."""
    errors, parsed = _validate_manifest_dict(manifest)
    if max_age_seconds is not None and (
        not _is_finite_number(max_age_seconds) or max_age_seconds < 0
    ):
        errors.append("max_age_seconds: expected a non-negative finite number")
    if parsed is not None and max_age_seconds is not None:
        created = parse_timestamp(parsed.get("created_at"))
        if created is not None:
            reference = utc_now() if now is None else now
            if reference.tzinfo is None:
                errors.append("now: expected a timezone-aware datetime")
            elif (reference - created).total_seconds() > max_age_seconds:
                errors.append("manifest: stale (created_at exceeds max_age_seconds)")
    if parsed is not None and pack_dir is not None:
        root = Path(pack_dir)
        try:
            _reject_link_chain(root, label="pack directory")
            resolved_root = root.resolve(strict=True)
        except (OSError, BlindReviewError) as exc:
            errors.append(f"pack_dir: {exc}")
            resolved_root = None
        if resolved_root is not None:
            if not resolved_root.is_dir():
                errors.append("pack_dir: expected a directory")
            else:
                actual_files: set[str] = set()
                for child in resolved_root.rglob("*"):
                    rel_child = child.relative_to(resolved_root).as_posix()
                    if child.name == "mapping.json":
                        errors.append("pack_dir: private mapping.json must not be inside pack")
                    if _is_link_or_reparse(child):
                        errors.append(f"pack_dir: link or reparse point {child.name!r} rejected")
                    if child.is_file():
                        actual_files.add(rel_child)
                declared_files = set(parsed.get("files") or [])
                extra = sorted(actual_files - declared_files)
                missing_files = sorted(declared_files - actual_files)
                if extra:
                    errors.append(f"pack_dir: unexpected files {extra}")
                if missing_files:
                    errors.append(f"pack_dir: missing files {missing_files}")
                media_rel = parsed.get("media_path")
                if isinstance(media_rel, str):
                    media_file = resolved_root / media_rel
                    try:
                        _reject_link_chain(media_file, label="pack media")
                        if not media_file.is_file():
                            errors.append("pack_dir: media file is missing")
                        else:
                            actual = _sha256_file(media_file)
                            if actual != parsed.get("media_sha256"):
                                errors.append("pack_dir: media SHA-256 does not match manifest")
                            if media_file.stat().st_size != parsed.get("media", {}).get(
                                "size_bytes"
                            ):
                                errors.append("pack_dir: media size does not match manifest")
                    except (OSError, BlindReviewError) as exc:
                        errors.append(f"pack_dir: media cannot be verified: {exc}")
    return {"ok": not errors, "errors": errors}


def default_mapping_dir(out_dir: str | Path) -> Path:
    """Return the default private sibling mapping directory for `out_dir`."""
    target = Path(out_dir)
    return target.parent / f"{target.name}.mapping"


def default_mapping_path(out_dir: str | Path) -> Path:
    """Return the default private `mapping.json` path for `out_dir`."""
    return default_mapping_dir(out_dir) / "mapping.json"


def _resolve_mapping_target(
    out_dir: Path,
    *,
    mapping_path: str | Path | None,
    mapping_dir: str | Path | None,
) -> Path:
    if mapping_path is not None and mapping_dir is not None:
        raise BlindReviewError("pass either mapping_path or mapping_dir, not both")
    if mapping_path is not None:
        target = Path(mapping_path)
        if _has_parent_traversal(target):
            raise BlindReviewError("mapping_path must not contain '..'")
        if target.exists() or os.path.lexists(target):
            raise BlindReviewError("mapping_path already exists; refusing to overwrite")
        return target
    if mapping_dir is not None:
        target = Path(mapping_dir) / "mapping.json"
        if _has_parent_traversal(target):
            raise BlindReviewError("mapping_dir must not contain '..'")
        if target.exists() or os.path.lexists(target):
            raise BlindReviewError("mapping_dir already contains mapping.json")
        return target
    target = default_mapping_path(out_dir)
    if target.exists() or os.path.lexists(target):
        raise BlindReviewError("default mapping directory already exists; refusing to overwrite")
    return target


def _ensure_private_mapping_outside_pack(out_dir: Path, mapping_file: Path) -> None:
    out_resolved = out_dir.resolve(strict=False)
    mapping_resolved = mapping_file.resolve(strict=False)
    if _path_is_within(mapping_resolved, out_resolved) or _path_is_within(
        out_resolved, mapping_resolved
    ):
        raise BlindReviewError("mapping file must be outside the reviewer pack directory")


def _create_safe_directory(path: Path, *, label: str, private: bool = False) -> None:
    _reject_link_chain(path, label=label, include_missing=True)
    if os.path.lexists(path):
        if not path.is_dir():
            raise BlindReviewError(f"{label} exists and is not a directory")
        return
    path.mkdir(parents=True, exist_ok=False)
    if private:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _write_file_exclusive(path: Path, data: bytes, *, private: bool = False) -> None:
    with path.open("xb") as stream:
        stream.write(data)
    if private:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def pack_blind_review(
    request_path: str | Path,
    out_dir: str | Path,
    *,
    salt: str | bytes,
    mapping_path: str | Path | None = None,
    mapping_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Create a fresh blind review pack and a separate private mapping file.

    The returned manifest is the reviewer-readable manifest.  The private
    mapping path is intentionally not included in it.
    """
    request_file = Path(request_path)
    out = Path(out_dir)
    if _has_parent_traversal(out):
        raise BlindReviewError("output directory must not contain '..'")
    if os.path.lexists(out):
        raise BlindReviewError("output directory already exists; choose a fresh directory")
    _reject_link_chain(out, label="output directory", include_missing=True)
    mapping_file = _resolve_mapping_target(
        out, mapping_path=mapping_path, mapping_dir=mapping_dir
    )
    _ensure_private_mapping_outside_pack(out, mapping_file)
    _reject_link_chain(mapping_file, label="mapping path", include_missing=True)

    request, _raw_request, request_digest = _load_request(request_file)
    media_value = _extract_media_value(request)
    media_source = _validate_request_media_path(media_value, request_file)
    _require_regular_file(media_source, label="media file")
    declared_hashes = _declared_media_hashes(request)
    timeline = _normalise_timeline(request)
    if "fps" in request and (
        not _is_finite_number(request["fps"]) or request["fps"] <= 0
    ):
        raise BlindReviewError("request fps must be a positive finite number")
    rubric_version = request.get("rubric_version", RUBRIC_VERSION)
    if type(rubric_version) is not str or not _SAFE_RUBRIC_RE.fullmatch(rubric_version):
        raise BlindReviewError("request rubric_version is invalid")

    # Validate salt and generate the irreversible, salt-bound identifier
    # before touching the filesystem.  The media digest is verified against
    # the declared digest after the safe read-only copy.
    preview_id = _blind_id(salt, request_digest, "0" * 64)
    suffix = _safe_suffix(media_source)

    parent = out.parent
    _create_safe_directory(parent, label="output parent")
    mapping_parent = mapping_file.parent
    mapping_parent_existed = os.path.lexists(mapping_parent)
    _create_safe_directory(mapping_parent, label="mapping parent", private=True)

    stage_root = Path(
        tempfile.mkdtemp(prefix=f".{out.name}.stage-", dir=str(parent))
    )
    stage_pack = stage_root / "pack"
    stage_pack.mkdir()
    stage_mapping = mapping_file.parent / f".{mapping_file.name}.{secrets.token_hex(8)}.tmp"
    try:
        media_rel = f"media/{preview_id}{suffix}"
        # The final blind_id depends on the copied media digest.  If the
        # digest differs from the preview id, rename the staged media before
        # writing the manifest.
        temp_media = stage_pack / "media" / f"{preview_id}{suffix}"
        temp_media.parent.mkdir()
        actual_digest, size_bytes = _copy_media_readonly(media_source, temp_media)
        if declared_hashes and actual_digest not in declared_hashes:
            raise BlindReviewError("request media SHA-256 does not match copied media")
        blind_id = _blind_id(salt, request_digest, actual_digest)
        final_media = stage_pack / "media" / f"{blind_id}{suffix}"
        if final_media != temp_media:
            temp_media.rename(final_media)
        media_rel = f"media/{blind_id}{suffix}"
        fingerprint = _declared_fingerprint(
            request,
            hashlib.sha256(
                bytes.fromhex(actual_digest) + bytes.fromhex(request_digest)
            ).hexdigest(),
        )
        created_at = format_timestamp(utc_now())
        manifest: dict[str, Any] = {
            "schema_version": BLIND_MANIFEST_VERSION,
            "blind_id": blind_id,
            "fingerprint": fingerprint,
            "media_sha256": actual_digest,
            "rubric_version": rubric_version,
            "media_path": media_rel,
            "media": {
                "path": media_rel,
                "sha256": actual_digest,
                "size_bytes": size_bytes,
            },
            "timeline": timeline,
            "files": ["manifest.json", media_rel],
            "created_at": created_at,
            "required_dimensions": list(DIMENSIONS),
            "required_hard_gates": sorted(REQUIRED_GATE_IDS),
        }
        if "fps" in request:
            manifest["fps"] = request["fps"]
        mapping_doc: dict[str, Any] = {
            "schema_version": BLIND_MAPPING_VERSION,
            "blind_id": blind_id,
            "request_path": str(request_file.resolve()),
            "media_path": str(media_source.resolve()),
            "request_sha256": request_digest,
            "media_sha256": actual_digest,
            "fingerprint": fingerprint,
            "created_at": created_at,
            "original_identifiers": {
                key: request[key]
                for key in (
                    "title",
                    "description",
                    "project_description",
                    "fragment",
                    "component",
                    "components",
                    "priority",
                    "candidates",
                    "candidate_sources",
                    "model",
                    "model_name",
                    "model_id",
                    "generator",
                    "generator_id",
                    "generator_name",
                )
                if key in request
            },
        }
        manifest["mapping_sha256"] = _mapping_binding_sha256(mapping_doc)
        manifest["integrity_sha256"] = _manifest_integrity(manifest)
        manifest_bytes = (
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            + "\n"
        ).encode("utf-8")
        files_for_leak_scan = {
            "manifest.json": manifest_bytes,
        }
        sensitive_tokens = _collect_sensitive_tokens(request, request_file, media_source)
        _assert_no_leaks(files_for_leak_scan, sensitive_tokens)
        _assert_file_no_leaks(final_media, sensitive_tokens)
        _write_file_exclusive(stage_pack / "manifest.json", manifest_bytes)
        validation = validate_blind_manifest(manifest, pack_dir=stage_pack)
        if not validation["ok"]:
            raise BlindReviewError("invalid generated manifest: " + "; ".join(validation["errors"]))

        mapping_doc["manifest_sha256"] = manifest["integrity_sha256"]
        mapping_bytes = (
            json.dumps(mapping_doc, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            + "\n"
        ).encode("utf-8")
        _write_file_exclusive(stage_mapping, mapping_bytes, private=True)
        if os.path.lexists(out):
            raise BlindReviewError("output directory appeared during packing")
        if os.path.lexists(mapping_file):
            raise BlindReviewError("mapping file appeared during packing")
        stage_pack.rename(out)
        try:
            stage_mapping.rename(mapping_file)
        except OSError:
            # If the private mapping cannot be committed, remove the fresh
            # pack only if it was just created by this call.
            try:
                if os.path.lexists(out) and out.is_dir() and not _is_link_or_reparse(out):
                    shutil.rmtree(out)
            except OSError:
                pass
            raise
        return manifest
    except Exception:
        if stage_mapping.exists():
            try:
                stage_mapping.unlink()
            except OSError:
                pass
        raise
    finally:
        try:
            if stage_pack.exists():
                for child in sorted(stage_pack.rglob("*"), reverse=True):
                    if child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        child.rmdir()
                stage_pack.rmdir()
            if stage_root.exists():
                stage_root.rmdir()
        except OSError:
            pass
        if not mapping_parent_existed:
            try:
                if mapping_parent.is_dir() and not any(mapping_parent.iterdir()):
                    mapping_parent.rmdir()
            except OSError:
                pass


def _load_manifest_for_validation(blind_manifest: Any) -> tuple[dict[str, Any] | None, list[str], Path | None]:
    errors: list[str] = []
    pack_dir: Path | None = None
    if isinstance(blind_manifest, (str, Path)):
        manifest_path = Path(blind_manifest)
        try:
            if _has_parent_traversal(manifest_path):
                raise BlindReviewError("manifest path must not contain '..'")
            _require_regular_file(manifest_path, label="manifest")
            with manifest_path.open("rb") as stream:
                raw = stream.read(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES:
                return None, ["manifest exceeds size limit"], None
            parsed = loads_eval_json(raw, max_bytes=MAX_REQUEST_BYTES)
        except (OSError, BlindReviewError, EvalSchemaError, TypeError, ValueError) as exc:
            return None, [f"manifest: {exc}"], None
        pack_dir = manifest_path.parent
    else:
        parsed = blind_manifest
    validation = validate_blind_manifest(parsed, pack_dir=pack_dir)
    if not validation["ok"]:
        errors.extend(validation["errors"])
    return (parsed if type(parsed) is dict else None), errors, pack_dir


def _load_mapping_for_validation(
    mapping: Any,
) -> tuple[dict[str, Any] | None, list[str], bool]:
    """Load and structurally validate the private mapping document."""
    errors: list[str] = []
    parsed: Any = mapping
    is_file = False
    if isinstance(mapping, (str, Path)):
        mapping_path = Path(mapping)
        try:
            if _has_parent_traversal(mapping_path):
                raise BlindReviewError("mapping path must not contain '..'")
            _require_regular_file(mapping_path, label="mapping")
            with mapping_path.open("rb") as stream:
                raw = stream.read(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES:
                return None, ["mapping exceeds size limit"], True
            parsed = loads_eval_json(raw, max_bytes=MAX_REQUEST_BYTES)
        except (OSError, BlindReviewError, EvalSchemaError, TypeError, ValueError) as exc:
            return None, [f"mapping: {exc}"], True
        is_file = True
    if type(parsed) is not dict:
        return None, ["mapping: expected a JSON object"], is_file
    mapping_keys = set(parsed)
    mapping_required = {
        "schema_version",
        "blind_id",
        "request_path",
        "media_path",
        "request_sha256",
        "media_sha256",
        "fingerprint",
        "created_at",
        "manifest_sha256",
        "original_identifiers",
    }
    missing = sorted(mapping_required - mapping_keys)
    unknown = sorted(
        key for key in mapping_keys - mapping_required if type(key) is str
    )
    if missing:
        errors.append(f"mapping: missing required fields {missing}")
    if unknown:
        errors.append(f"mapping: unknown fields {unknown}")
    if parsed.get("schema_version") != BLIND_MAPPING_VERSION:
        errors.append(
            f"mapping.schema_version: expected {BLIND_MAPPING_VERSION!r}"
        )
    if type(parsed.get("blind_id")) is not str or not _SAFE_ID_RE.fullmatch(
        parsed.get("blind_id")
    ):
        errors.append("mapping.blind_id: expected a safe non-empty identifier")
    for field in (
        "fingerprint",
        "media_sha256",
        "manifest_sha256",
        "request_sha256",
    ):
        if not _is_sha256(parsed.get(field)):
            errors.append(f"mapping.{field}: expected 64 lowercase hex characters")
    if not _is_nonempty_text(parsed.get("request_path")):
        errors.append("mapping.request_path: expected a non-empty path")
    if not _is_nonempty_text(parsed.get("media_path")):
        errors.append("mapping.media_path: expected a non-empty path")
    if parse_timestamp(parsed.get("created_at")) is None:
        errors.append(
            "mapping.created_at: expected a timezone-aware ISO-8601 timestamp"
        )
    if type(parsed.get("original_identifiers")) is not dict:
        errors.append("mapping.original_identifiers: expected an object")
    return parsed, errors, is_file


def _mapping_digest_binding_errors(
    manifest: dict[str, Any],
    mapping: dict[str, Any],
    *,
    manifest_path: Path | None = None,
    trusted_manifest_sha256: str | None = None,
    trusted_mapping_sha256: str | None = None,
) -> list[str]:
    """Verify the private mapping's immutable binding to the manifest."""
    errors: list[str] = []
    for field in ("blind_id", "fingerprint", "media_sha256"):
        if mapping.get(field) != manifest.get(field):
            errors.append(f"mapping.{field}: does not match blind manifest")
    expected_mapping_sha = manifest.get("mapping_sha256")
    if not _is_sha256(expected_mapping_sha):
        errors.append(
            "manifest.mapping_sha256: expected 64 lowercase hex characters"
        )
    else:
        try:
            actual_mapping_sha = _mapping_binding_sha256(mapping)
        except BlindReviewError as exc:
            errors.append(f"manifest.mapping_sha256: {exc}")
        else:
            if actual_mapping_sha != expected_mapping_sha:
                errors.append(
                    "manifest.mapping_sha256: mapping metadata does not match manifest"
                )
    mapping_manifest_sha = mapping.get("manifest_sha256")
    if not _is_sha256(mapping_manifest_sha):
        errors.append("mapping.manifest_sha256: expected 64 lowercase hex characters")
    else:
        canonical_integrity = _manifest_integrity(manifest)
        if mapping_manifest_sha != manifest.get("integrity_sha256"):
            errors.append(
                "mapping.manifest_sha256: does not match manifest integrity_sha256"
            )
        if manifest.get("integrity_sha256") != canonical_integrity:
            errors.append(
                "manifest.integrity_sha256: does not match canonical manifest content"
            )
    if trusted_manifest_sha256 is not None:
        if not _is_sha256(trusted_manifest_sha256):
            errors.append(
                "trusted_manifest_sha256: expected 64 lowercase hex characters"
            )
        else:
            if trusted_manifest_sha256 != manifest.get("integrity_sha256"):
                errors.append(
                    "trusted_manifest_sha256: does not match manifest integrity_sha256"
                )
            if trusted_manifest_sha256 != mapping.get("manifest_sha256"):
                errors.append(
                    "trusted_manifest_sha256: does not match mapping manifest_sha256"
                )
    if trusted_mapping_sha256 is not None:
        if not _is_sha256(trusted_mapping_sha256):
            errors.append(
                "trusted_mapping_sha256: expected 64 lowercase hex characters"
            )
        else:
            try:
                actual_mapping_sha = mapping_sha256(mapping)
            except BlindReviewError as exc:
                errors.append(f"trusted_mapping_sha256: {exc}")
            else:
                if trusted_mapping_sha256 != actual_mapping_sha:
                    errors.append(
                        "trusted_mapping_sha256: does not match canonical mapping digest"
                    )
    return errors


def validate_eval_receipt(
    doc: Any,
    blind_manifest: Any,
    *,
    mapping: Any = None,
    mapping_path: str | Path | None = None,
    trusted_mapping_sha256: str | None = None,
    trusted_manifest_sha256: str | None = None,
    require_mapping: bool = True,
    forbidden_terms: tuple[str, ...] | list[str] = (),
    now: datetime | None = None,
    max_age_seconds: float | None = None,
) -> dict[str, Any]:
    """Validate a five-dimension receipt against its blind pack manifest.

    `blind_manifest` may be a parsed manifest dict or a path to
    `manifest.json`.  When a path is supplied, the copied media file and the
    pack directory are re-verified (including SHA-256 and mapping isolation).
    A private mapping is always required.  With a manifest path, the sibling
    mapping is loaded by default, and an explicit `mapping_path` must also
    point to a regular file outside the reviewer pack.  A parsed mapping dict
    is never a trust anchor by itself: callers using a parsed manifest dict
    must also provide `mapping_path`, or an externally held
    `trusted_manifest_sha256` / `trusted_mapping_sha256` anchor.  The
    mapping's `manifest_sha256`, `blind_id`, `fingerprint`, and `media_sha256`
    must bind to the reviewer manifest; a missing, unanchored, or mismatched
    mapping is rejected so a re-signed tampered manifest cannot pass.
    """
    if mapping is not None and mapping_path is not None:
        return {
            "ok": False,
            "errors": ["mapping: pass either mapping or mapping_path, not both"],
        }
    manifest, manifest_errors, pack_dir = _load_manifest_for_validation(blind_manifest)
    errors: list[str] = list(manifest_errors)
    if manifest is None:
        return {"ok": False, "errors": errors}
    manifest_path = (
        Path(blind_manifest)
        if isinstance(blind_manifest, (str, Path))
        else None
    )
    explicit_mapping_path = mapping_path if mapping_path is not None else mapping
    mapping_source: Any = explicit_mapping_path
    if mapping_source is None and pack_dir is not None:
        mapping_source = default_mapping_path(pack_dir)
    mapping_doc: dict[str, Any] | None = None
    mapping_is_file = False
    if mapping_source is None:
        errors.append(
            "mapping: parsed manifest requires mapping_path or a trusted digest anchor"
        )
    if mapping_source is not None:
        mapping_doc, mapping_errors, mapping_is_file = _load_mapping_for_validation(
            mapping_source
        )
        errors.extend(mapping_errors)
        if mapping_doc is not None:
            if not mapping_is_file and trusted_mapping_sha256 is None and trusted_manifest_sha256 is None:
                errors.append(
                    "mapping: parsed mapping dict requires mapping_path or a trusted digest anchor"
                )
            errors.extend(
                _mapping_digest_binding_errors(
                    manifest,
                    mapping_doc,
                    manifest_path=manifest_path,
                    trusted_manifest_sha256=trusted_manifest_sha256,
                    trusted_mapping_sha256=trusted_mapping_sha256,
                )
            )
            if pack_dir is not None:
                try:
                    mapping_file = (
                        Path(mapping_source)
                        if isinstance(mapping_source, (str, Path))
                        else None
                    )
                    if mapping_file is not None and _path_is_within(
                        mapping_file.resolve(strict=False),
                        pack_dir.resolve(strict=True),
                    ):
                        errors.append(
                            "mapping: private mapping must be outside the reviewer pack"
                        )
                except OSError as exc:
                    errors.append(f"mapping: cannot resolve path: {exc}")
    elif trusted_manifest_sha256 is not None or trusted_mapping_sha256 is not None:
        errors.append("mapping: trusted digest anchor requires a private mapping")
    if max_age_seconds is not None:
        manifest_age = validate_blind_manifest(
            manifest, pack_dir=pack_dir, now=now, max_age_seconds=max_age_seconds
        )
        errors.extend(err for err in manifest_age["errors"] if err not in errors)
    receipt_validation = validate_eval_schema(doc, forbidden_terms=forbidden_terms)
    errors.extend(receipt_validation["errors"])
    evaluation = evaluate_hard_gates(doc)
    if type(doc) is dict:
        for field in ("blind_id", "fingerprint", "media_sha256", "rubric_version"):
            if doc.get(field) != manifest.get(field):
                errors.append(
                    f"{field}: receipt value does not match blind manifest"
                )
        if doc.get("schema_version") != SCHEMA_VERSION:
            errors.append(f"schema_version: expected {SCHEMA_VERSION!r}")
        # A private mapping is mandatory for both path and parsed-dict
        # manifests.  Keep `require_mapping` in the signature for caller
        # compatibility, but never let it disable the binding.
        if mapping_doc is None:
            errors.append("mapping: private mapping is required for receipt validation")
        if type(doc.get("unchecked")) is not list:
            errors.append("unchecked: receipt must explicitly list unchecked items")
        if evaluation["status"] != "pass" and doc.get("verdict") == "pass":
            errors.append("verdict: hard gate failure/unmeasured cannot be hidden by scores")
        hard_gates = doc.get("hard_gates")
        if type(hard_gates) is dict and hard_gates.get("status") != evaluation["status"]:
            errors.append("hard_gates.status: declared status disagrees with gate evaluation")
        for name in DIMENSIONS:
            row = doc.get("dimensions", {}).get(name) if type(doc.get("dimensions")) is dict else None
            if type(row) is not dict:
                errors.append(f"dimensions.{name}: missing from receipt")
    else:
        errors.append("receipt: expected a JSON object")
    return {"ok": not errors, "errors": errors, "hard_gates": evaluation}


def _write_json_stdout(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -B -m avs.blind_review",
        description="Pack and validate blind review bundles.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    pack_parser = subparsers.add_parser("pack", help="create a fresh blind review pack")
    pack_parser.add_argument("request", type=Path)
    pack_parser.add_argument("out_dir", type=Path)
    pack_parser.add_argument("--salt", required=True)
    pack_parser.add_argument("--mapping-path", type=Path)
    pack_parser.add_argument("--mapping-dir", type=Path)
    validate_parser = subparsers.add_parser(
        "validate", help="validate a receipt against a blind manifest"
    )
    validate_parser.add_argument("receipt", type=Path)
    validate_parser.add_argument("manifest", type=Path)
    validate_parser.add_argument("--mapping", type=Path)
    validate_parser.add_argument("--mapping-path", type=Path)
    validate_parser.add_argument("--require-mapping", action="store_true")
    validate_parser.add_argument("--forbidden-term", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        if args.command == "pack":
            manifest = pack_blind_review(
                args.request,
                args.out_dir,
                salt=args.salt,
                mapping_path=args.mapping_path,
                mapping_dir=args.mapping_dir,
            )
            _write_json_stdout({"ok": True, "manifest": manifest})
            return 0
        with args.receipt.open("rb") as stream:
            raw = stream.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise BlindReviewError("receipt exceeds size limit")
        receipt = loads_eval_json(raw, max_bytes=MAX_REQUEST_BYTES)
        result = validate_eval_receipt(
            receipt,
            args.manifest,
            mapping=args.mapping,
            mapping_path=args.mapping_path,
            require_mapping=args.require_mapping,
            forbidden_terms=args.forbidden_term,
        )
        _write_json_stdout(result)
        return 0 if result["ok"] else 1
    except (OSError, BlindReviewError, EvalSchemaError, TypeError, ValueError) as exc:
        _write_json_stdout({"ok": False, "errors": [str(exc)]})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
