"""Read-only workspace preflight checks emitting an `avs.receipt.v1` receipt.

Checks performed without modifying any file or Git index:
1. Deny-list / closed-source isolation (media, subtitles, fonts, 3D binaries,
   model weights, secret-bearing filenames).
   - Default mode (`paths is None`): read-only Git view using
     `GIT_OPTIONAL_LOCKS=0 git ls-files -z --cached --others --exclude-standard -- .`,
     which covers tracked and unignored untracked files while skipping `.git/`
     and ignored directories such as `/outputs/`.
   - Explicit mode (`paths is not None`): scans the supplied root-relative paths
     as commit/export candidates, rejecting absolute paths, `..`, backslashes,
     symlinks, and Windows reparse points.
2. Secret scanning on bounded text files. Findings report rule ID, relative path,
   and 1-based line number, and never echo matched secret text.
3. Optional provenance manifest validation (`version == 1`, `assets` list with
   non-empty `path`, `source`, `license`, `sha256` matching on-disk SHA-256 and
   staying strictly inside `root` without symlinks/reparse points).
4. Disk free-space reporting and optional strict positive `budget_bytes` check.

Usage:
    python -B -m avs.preflight [ROOT] [--budget-bytes N] [--manifest FILE]
        [--strict-git|--no-strict-git] [--json] [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .receipt import (
    detect_tool_versions,
    dumps_receipt,
    is_safe_relative_path,
    loads_strict_json,
    make_receipt,
    utc_now_iso,
)

COMMAND_NAME = "avs.preflight"
MAX_SCAN_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_BYTES = 10 * 1024 * 1024
GIT_TIMEOUT_S = 30.0
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_BLEND_BACKUP_RE = re.compile(r"\.blend\d+$", re.IGNORECASE)

FORBIDDEN_SUFFIXES: frozenset[str] = frozenset(
    {
        # Video
        ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".wmv",
        # Audio
        ".wav", ".flac", ".mp3", ".ogg", ".aac", ".m4a", ".opus", ".wma",
        # Images
        ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".psd", ".exr", ".hdr",
        # Subtitles
        ".srt", ".vtt", ".ass", ".ssa", ".sub",
        # Fonts
        ".ttf", ".otf", ".woff", ".woff2", ".ttc",
        # 3D scene / binary assets
        ".blend", ".fbx", ".obj", ".glb", ".gltf", ".usd", ".usda", ".usdc", ".usdz",
        # Model weights / checkpoints
        ".safetensors", ".ckpt", ".pth", ".pt", ".onnx", ".gguf", ".weights",
        ".pb", ".h5", ".keras", ".mlmodel",
        # Keys / certificates
        ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore",
    }
)

FORBIDDEN_BASENAMES: frozenset[str] = frozenset(
    {
        ".env",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
    }
)

ALLOWED_ENV_TEMPLATES: frozenset[str] = frozenset(
    {
        ".env.example",
        ".env.sample",
        ".env.template",
    }
)

_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "example",
    "placeholder",
    "changeme",
    "change_me",
    "your_",
    "your-",
    "dummy",
    "sample",
    "redacted",
    "todo",
    "replace_me",
    "test_only",
)

# Secret regexes are intentionally built so this source file does not trigger its own rules.
_SECRET_RULES: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("aws_access_key_id", re.compile(r"\b(?:AK" + r"IA|AS" + r"IA)[0-9A-Z]{16}\b"), False),
    (
        "github_pat_classic",
        re.compile(r"\b(?:gh" + r"p|gh" + r"o|gh" + r"u|gh" + r"s|gh" + r"r)_[A-Za-z0-9]{20,255}\b"),
        False,
    ),
    (
        "github_pat_fine_grained",
        re.compile(r"\bgithub_" + r"pat_[A-Za-z0-9_]{22,255}\b"),
        False,
    ),
    (
        "slack_token",
        re.compile(r"\bxo" + r"x[baprs]-[A-Za-z0-9-]{10,120}\b"),
        False,
    ),
    (
        "google_api_key",
        re.compile(r"\bAI" + r"za[0-9A-Za-z_-]{35}\b"),
        False,
    ),
    (
        "openai_style_key",
        re.compile(r"\bsk" + r"-(?:proj-)?[A-Za-z0-9_-]{20,}\b"),
        False,
    ),
    (
        "pem_private_key",
        re.compile(r"-----" + r"BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
        False,
    ),
    (
        "generic_api_key_assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|"
            r"client[_-]?secret)\b\s*[:=]\s*[\"']([A-Za-z0-9_./+=:@-]{16,})[\"']"
        ),
        True,
    ),
)


def _is_link_or_reparse(path: Path) -> bool:
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_ATTR)


def _attach_safe_path(
    finding: dict[str, Any], rel_path: str, *, allow_dot: bool = False
) -> dict[str, Any]:
    if is_safe_relative_path(rel_path, allow_dot=allow_dot):
        finding["path"] = rel_path
    return finding


def _contains_git_segment(rel_path: str) -> bool:
    return any(part.lower() == ".git" for part in rel_path.split("/"))


def _check_safe_existing_target(
    root_resolved: Path, rel_path: str
) -> tuple[Path | None, str | None, str | None]:
    """Validate `rel_path` strictly inside `root_resolved` without symlinks/reparse points.

    Returns `(resolved_path, error_code, error_message)`.
    """
    if not is_safe_relative_path(rel_path):
        return None, "path_unsafe", f"Unsafe or non-relative path rejected: {rel_path!r}"
    if _contains_git_segment(rel_path):
        return None, "path_unsafe", "Access inside .git directory is forbidden"

    current = root_resolved
    for part in rel_path.split("/"):
        current = current / part
        try:
            if _is_link_or_reparse(current):
                return (
                    None,
                    "path_reparse_rejected",
                    f"Symlink or reparse point rejected: {rel_path}",
                )
        except FileNotFoundError:
            return None, "path_missing", f"Path does not exist: {rel_path}"
        except OSError as exc:
            return None, "path_unreadable", f"Unable to inspect path {rel_path}: {exc.strerror}"

    try:
        resolved = current.resolve(strict=True)
    except FileNotFoundError:
        return None, "path_missing", f"Path does not exist: {rel_path}"
    except OSError as exc:
        return None, "path_unreadable", f"Unable to resolve path {rel_path}: {exc.strerror}"
    if not resolved.is_relative_to(root_resolved):
        return None, "path_escape", f"Path escapes workspace root: {rel_path}"
    return resolved, None, None


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    if os.name == "nt":
        system = Path(env.setdefault("SystemRoot", r"C:\Windows")) / "System32"
        env.update(
            ComSpec=str(system / "cmd.exe"),
            PATHEXT=".COM;.EXE;.BAT;.CMD",
            PATH=str(system) + os.pathsep + env.get("PATH", ""),
        )
    return env


def _run_git(root_resolved: Path, *args: str) -> tuple[int, bytes, bytes, str | None]:
    git_bin = shutil.which("git")
    if not git_bin:
        return 127, b"", b"", "git executable not found on PATH"
    try:
        result = subprocess.run(
            [git_bin, "-c", "core.quotepath=false", *args],
            cwd=str(root_resolved),
            env=_git_env(),
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_S,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return 124, b"", b"", f"git command timed out after {GIT_TIMEOUT_S:.0f}s"
    except OSError as exc:
        return 127, b"", b"", f"git execution failed: {exc.strerror or type(exc).__name__}"
    return result.returncode, result.stdout, result.stderr, None


def _probe_git_repo(root_resolved: Path) -> tuple[bool, str]:
    rc, stdout, stderr, err = _run_git(root_resolved, "rev-parse", "--is-inside-work-tree")
    if err:
        return False, err
    if rc != 0:
        msg = stderr.decode("utf-8", "replace").strip() or "not a git repository"
        return False, msg
    if stdout.decode("utf-8", "replace").strip() != "true":
        return False, "root is not inside a git work tree"
    return True, ""


def _list_git_candidates(
    root_resolved: Path,
) -> tuple[list[str], list[dict[str, Any]], str | None]:
    rc, stdout, stderr, err = _run_git(
        root_resolved, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."
    )
    if err:
        return [], [], err
    if rc != 0:
        msg = stderr.decode("utf-8", "replace").strip() or f"git ls-files exited {rc}"
        return [], [], msg
    candidates: list[str] = []
    findings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in stdout.split(b"\x00"):
        if not raw:
            continue
        try:
            rel = raw.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(
                {
                    "code": "path_encoding_invalid",
                    "severity": "blocker",
                    "message": "Git candidate path is not valid UTF-8",
                }
            )
            continue
        if rel not in seen:
            seen.add(rel)
            candidates.append(rel)
    candidates.sort()
    return candidates, findings, None


def _expand_explicit_paths(
    root_resolved: Path,
    paths: Iterable[str],
) -> tuple[list[tuple[str, Path]], list[dict[str, Any]]]:
    entries: dict[str, Path] = {}
    findings: list[dict[str, Any]] = []
    for raw_item in paths:
        if not isinstance(raw_item, str):
            findings.append(
                {
                    "code": "path_unsafe",
                    "severity": "blocker",
                    "message": "Explicit path entry must be a string",
                }
            )
            continue
        resolved, err_code, err_msg = _check_safe_existing_target(root_resolved, raw_item)
        if err_code or resolved is None:
            finding: dict[str, Any] = {
                "code": err_code or "path_unsafe",
                "severity": "blocker",
                "message": err_msg or "Invalid explicit path",
            }
            if is_safe_relative_path(raw_item):
                finding["path"] = raw_item
            findings.append(finding)
            continue
        try:
            st = os.lstat(resolved)
        except OSError as exc:
            findings.append(
                {
                    "code": "path_unreadable",
                    "severity": "blocker",
                    "path": raw_item,
                    "message": f"Unable to stat {raw_item}: {exc.strerror}",
                }
            )
            continue
        if stat.S_ISREG(st.st_mode):
            entries[raw_item] = resolved
        elif stat.S_ISDIR(st.st_mode):
            for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
                current_dir = Path(dirpath)
                kept_dirs: list[str] = []
                for dname in sorted(dirnames):
                    if dname.lower() == ".git":
                        continue
                    sub = current_dir / dname
                    rel_sub = sub.relative_to(root_resolved).as_posix()
                    try:
                        if _is_link_or_reparse(sub):
                            findings.append(
                                _attach_safe_path(
                                    {
                                        "code": "path_reparse_rejected",
                                        "severity": "blocker",
                                        "message": f"Symlink or reparse directory rejected: {rel_sub}",
                                    },
                                    rel_sub,
                                )
                            )
                            continue
                    except OSError as exc:
                        findings.append(
                            _attach_safe_path(
                                {
                                    "code": "path_unreadable",
                                    "severity": "blocker",
                                    "message": f"Unable to inspect directory {rel_sub}: {exc.strerror}",
                                },
                                rel_sub,
                            )
                        )
                        continue
                    kept_dirs.append(dname)
                dirnames[:] = kept_dirs
                for fname in sorted(filenames):
                    fpath = current_dir / fname
                    rel_file = fpath.relative_to(root_resolved).as_posix()
                    try:
                        if _is_link_or_reparse(fpath):
                            findings.append(
                                _attach_safe_path(
                                    {
                                        "code": "path_reparse_rejected",
                                        "severity": "blocker",
                                        "message": f"Symlink or reparse file rejected: {rel_file}",
                                    },
                                    rel_file,
                                )
                            )
                            continue
                    except OSError as exc:
                        findings.append(
                            _attach_safe_path(
                                {
                                    "code": "path_unreadable",
                                    "severity": "blocker",
                                    "message": f"Unable to inspect file {rel_file}: {exc.strerror}",
                                },
                                rel_file,
                            )
                        )
                        continue
                    entries[rel_file] = fpath
        else:
            findings.append(
                {
                    "code": "path_unsupported_type",
                    "severity": "blocker",
                    "path": raw_item,
                    "message": f"Unsupported non-regular path type: {raw_item}",
                }
            )
    return sorted(entries.items()), findings


def _check_denylist(rel_path: str) -> dict[str, Any] | None:
    name = rel_path.rsplit("/", 1)[-1]
    lower_name = name.lower()
    display = rel_path if is_safe_relative_path(rel_path) else repr(rel_path)
    if lower_name in FORBIDDEN_BASENAMES:
        return _attach_safe_path(
            {
                "code": "forbidden_filename",
                "severity": "blocker",
                "rule_id": "denylist.filename",
                "message": f"Forbidden sensitive filename in candidate set: {display}",
            },
            rel_path,
        )
    if lower_name.startswith(".env.") and lower_name not in ALLOWED_ENV_TEMPLATES:
        return _attach_safe_path(
            {
                "code": "forbidden_filename",
                "severity": "blocker",
                "rule_id": "denylist.env_file",
                "message": f"Forbidden local environment file in candidate set: {display}",
            },
            rel_path,
        )
    suffix = Path(name).suffix.lower()
    if suffix in FORBIDDEN_SUFFIXES or _BLEND_BACKUP_RE.search(lower_name):
        return _attach_safe_path(
            {
                "code": "forbidden_suffix",
                "severity": "blocker",
                "rule_id": "denylist.suffix",
                "message": f"Forbidden media/font/subtitle/binary suffix in candidate set: {display}",
            },
            rel_path,
        )
    return None


def _looks_like_placeholder(value: str) -> bool:
    lower = value.lower()
    if lower.startswith(("<", "$", "{")):
        return True
    if any(marker in lower for marker in _PLACEHOLDER_MARKERS):
        return True
    return len(set(lower)) < 6


def _scan_secrets_in_file(
    rel_path: str,
    full_path: Path,
    max_file_bytes: int,
) -> tuple[list[dict[str, Any]], list[str], str]:
    """Scan one regular file for secret patterns without returning secret text.

    Returns `(findings, warnings, status)` where status is `"scanned"`,
    `"skipped_binary"`, `"skipped_large"`, or `"skipped_unreadable"`.
    """
    try:
        st = os.lstat(full_path)
    except OSError:
        return [], [], "skipped_unreadable"
    if not stat.S_ISREG(st.st_mode):
        return [], [], "skipped_unreadable"
    if st.st_size > max_file_bytes:
        msg = f"Skipped secret scan for oversized file ({st.st_size} bytes): {rel_path}"
        return (
            [
                _attach_safe_path(
                    {
                        "code": "secret_scan_skipped_large",
                        "severity": "warning",
                        "message": msg,
                    },
                    rel_path,
                )
            ],
            [msg],
            "skipped_large",
        )
    try:
        with full_path.open("rb") as stream:
            data = stream.read(max_file_bytes + 1)
    except OSError:
        return [], [], "skipped_unreadable"
    if len(data) > max_file_bytes:
        msg = f"Skipped secret scan for oversized file: {rel_path}"
        return (
            [
                _attach_safe_path(
                    {
                        "code": "secret_scan_skipped_large",
                        "severity": "warning",
                        "message": msg,
                    },
                    rel_path,
                )
            ],
            [msg],
            "skipped_large",
        )
    if b"\x00" in data[:8192]:
        return [], [], "skipped_binary"

    text = data.decode("utf-8", "replace")
    findings: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for rule_id, pattern, check_placeholder in _SECRET_RULES:
            matched = False
            for match in pattern.finditer(line):
                if check_placeholder:
                    candidate = match.group(1) if match.lastindex else match.group(0)
                    if _looks_like_placeholder(candidate):
                        continue
                matched = True
                break
            if matched:
                findings.append(
                    _attach_safe_path(
                        {
                            "code": "secret_detected",
                            "severity": "blocker",
                            "rule_id": f"secret.{rule_id}",
                            "line": line_no,
                            "message": (
                                f"Potential secret matched rule {rule_id} at {rel_path}:{line_no} "
                                "(content redacted)"
                            ),
                            "evidence": "[REDACTED]",
                        },
                        rel_path,
                    )
                )
    return findings, [], "scanned"


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _validate_provenance_manifest(
    root_resolved: Path,
    manifest_arg: str | Path,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, int]:
    """Validate a provenance JSON manifest and return `(findings, input_ref, checked_count)`."""
    findings: list[dict[str, Any]] = []
    manifest_path = Path(manifest_arg)
    try:
        resolved_manifest = manifest_path.resolve(strict=False)
        if resolved_manifest.is_relative_to(root_resolved):
            raw_label = resolved_manifest.relative_to(root_resolved).as_posix()
        else:
            raw_label = manifest_path.name
    except OSError:
        raw_label = manifest_path.name
    safe_label = raw_label if is_safe_relative_path(raw_label, allow_dot=True) else ""

    try:
        if _is_link_or_reparse(manifest_path):
            findings.append(
                _attach_safe_path(
                    {
                        "code": "provenance_unsafe_path",
                        "severity": "blocker",
                        "message": "Provenance manifest cannot be a symlink or reparse point",
                    },
                    safe_label,
                    allow_dot=True,
                )
            )
            return findings, None, 0
    except FileNotFoundError:
        findings.append(
            _attach_safe_path(
                {
                    "code": "provenance_missing",
                    "severity": "blocker",
                    "message": "Provenance manifest file does not exist",
                },
                safe_label,
                allow_dot=True,
            )
        )
        return findings, None, 0
    except OSError as exc:
        findings.append(
            _attach_safe_path(
                {
                    "code": "provenance_unreadable",
                    "severity": "blocker",
                    "message": f"Unable to inspect provenance manifest: {exc.strerror}",
                },
                safe_label,
                allow_dot=True,
            )
        )
        return findings, None, 0

    try:
        st_manifest = os.lstat(manifest_path)
        if stat.S_ISLNK(st_manifest.st_mode) or bool(
            getattr(st_manifest, "st_file_attributes", 0) & _REPARSE_ATTR
        ):
            findings.append(
                _attach_safe_path(
                    {
                        "code": "provenance_unsafe_path",
                        "severity": "blocker",
                        "message": "Provenance manifest cannot be a symlink or reparse point",
                    },
                    safe_label,
                    allow_dot=True,
                )
            )
            return findings, None, 0
        if not stat.S_ISREG(st_manifest.st_mode):
            raise ValueError("Provenance manifest must be a regular file")
        if st_manifest.st_size > MAX_MANIFEST_BYTES:
            raise ValueError(f"JSON file exceeds {MAX_MANIFEST_BYTES} bytes")
        with manifest_path.open("rb") as stream:
            manifest_bytes = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(manifest_bytes) > MAX_MANIFEST_BYTES:
            raise ValueError(f"JSON file exceeds {MAX_MANIFEST_BYTES} bytes")
        manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
        doc = loads_strict_json(manifest_bytes, max_bytes=MAX_MANIFEST_BYTES)
    except (OSError, ValueError) as exc:
        findings.append(
            _attach_safe_path(
                {
                    "code": "provenance_invalid",
                    "severity": "blocker",
                    "message": f"Invalid provenance manifest JSON: {exc}",
                },
                safe_label,
                allow_dot=True,
            )
        )
        return findings, None, 0

    input_ref: dict[str, Any] = {
        "role": "provenance_manifest",
        "sha256": manifest_digest,
    }
    if safe_label:
        input_ref["path"] = safe_label

    if type(doc) is not dict:
        findings.append(
            _attach_safe_path(
                {
                    "code": "provenance_invalid",
                    "severity": "blocker",
                    "message": "Provenance manifest root must be a JSON object",
                },
                safe_label,
                allow_dot=True,
            )
        )
        return findings, input_ref, 0

    version = doc.get("version")
    if type(version) is not int or version != 1:
        findings.append(
            _attach_safe_path(
                {
                    "code": "provenance_invalid",
                    "severity": "blocker",
                    "message": "Provenance manifest requires integer version == 1",
                },
                safe_label,
                allow_dot=True,
            )
        )

    assets = doc.get("assets")
    if type(assets) is not list:
        findings.append(
            _attach_safe_path(
                {
                    "code": "provenance_invalid",
                    "severity": "blocker",
                    "message": "Provenance manifest requires an 'assets' list",
                },
                safe_label,
                allow_dot=True,
            )
        )
        return findings, input_ref, 0

    checked = 0
    for index, item in enumerate(assets):
        checked += 1
        if type(item) is not dict:
            findings.append(
                {
                    "code": "provenance_invalid_asset",
                    "severity": "blocker",
                    "message": f"Provenance asset[{index}] must be a JSON object",
                }
            )
            continue

        field_ok = True
        for key in ("path", "source", "license", "sha256"):
            val = item.get(key)
            if not isinstance(val, str) or not val.strip():
                findings.append(
                    {
                        "code": "provenance_missing_field",
                        "severity": "blocker",
                        "message": f"Provenance asset[{index}] missing non-empty '{key}'",
                    }
                )
                field_ok = False
        if not field_ok:
            continue

        rel_asset = item["path"]
        expected_sha = item["sha256"]
        if not _SHA256_RE.fullmatch(expected_sha):
            finding_bad_sha: dict[str, Any] = {
                "code": "provenance_invalid_sha256",
                "severity": "blocker",
                "message": f"Provenance asset[{index}] sha256 must be 64 hex characters",
            }
            if is_safe_relative_path(rel_asset):
                finding_bad_sha["path"] = rel_asset
            findings.append(finding_bad_sha)
            continue

        resolved, err_code, err_msg = _check_safe_existing_target(root_resolved, rel_asset)
        if err_code or resolved is None:
            finding_path: dict[str, Any] = {
                "code": f"provenance_{err_code or 'path_unsafe'}",
                "severity": "blocker",
                "message": f"Provenance asset[{index}]: {err_msg}",
            }
            if is_safe_relative_path(rel_asset):
                finding_path["path"] = rel_asset
            findings.append(finding_path)
            continue

        try:
            st = os.lstat(resolved)
        except OSError as exc:
            findings.append(
                {
                    "code": "provenance_unreadable",
                    "severity": "blocker",
                    "path": rel_asset,
                    "message": f"Provenance asset[{index}] unreadable: {exc.strerror}",
                }
            )
            continue
        if not stat.S_ISREG(st.st_mode):
            findings.append(
                {
                    "code": "provenance_not_file",
                    "severity": "blocker",
                    "path": rel_asset,
                    "message": f"Provenance asset[{index}] must be a regular file: {rel_asset}",
                }
            )
            continue

        try:
            actual_sha = _sha256_file(resolved)
        except OSError as exc:
            findings.append(
                {
                    "code": "provenance_unreadable",
                    "severity": "blocker",
                    "path": rel_asset,
                    "message": f"Provenance asset[{index}] hash failed: {exc.strerror}",
                }
            )
            continue

        if actual_sha.lower() != expected_sha.lower():
            findings.append(
                {
                    "code": "provenance_sha256_mismatch",
                    "severity": "blocker",
                    "path": rel_asset,
                    "message": f"Provenance asset[{index}] SHA-256 mismatch for {rel_asset}",
                }
            )

    return findings, input_ref, checked


def _build_receipt(
    *,
    started_at: str,
    start_perf: float,
    status: str,
    tool_versions: dict[str, str],
    inputs: list[dict[str, Any]],
    metrics: dict[str, Any],
    findings: list[dict[str, Any]],
    warnings: list[str],
    error: dict[str, Any] | None,
) -> dict[str, Any]:
    elapsed = round(max(0.0, time.perf_counter() - start_perf), 6)
    return make_receipt(
        COMMAND_NAME,
        status,
        started_at=started_at,
        elapsed_s=elapsed,
        tool_versions=tool_versions,
        inputs=inputs,
        artifacts=[],
        metrics=metrics,
        findings=findings,
        warnings=warnings,
        error=error,
    )


def run_preflight(
    root: str | Path = ".",
    *,
    budget_bytes: int | None = None,
    paths: Iterable[str] | None = None,
    strict_git: bool = True,
    provenance_manifest: str | Path | None = None,
) -> dict[str, Any]:
    """Run read-only preflight checks and return a validated `avs.receipt.v1` dict."""
    started_at = utc_now_iso()
    start_perf = time.perf_counter()
    tool_versions = detect_tool_versions()
    findings: list[dict[str, Any]] = []
    warnings: list[str] = []
    inputs: list[dict[str, Any]] = [
        {
            "role": "root",
            "path": ".",
            "mode": "explicit_paths" if paths is not None else "git_view",
        }
    ]
    metrics: dict[str, Any] = {
        "mode": "explicit_paths" if paths is not None else "git_view",
        "strict_git": bool(strict_git),
        "candidates_total": 0,
        "files_secret_scanned": 0,
        "files_skipped_binary": 0,
        "files_skipped_large": 0,
        "files_skipped_unreadable": 0,
        "provenance_assets_checked": 0,
        "blocker_count": 0,
        "warning_count": 0,
    }

    if type(strict_git) is not bool:
        findings.append(
            {
                "code": "invalid_strict_git",
                "severity": "blocker",
                "message": "strict_git must be a boolean",
            }
        )
        metrics["blocker_count"] = 1
        return _build_receipt(
            started_at=started_at,
            start_perf=start_perf,
            status="failed",
            tool_versions=tool_versions,
            inputs=inputs,
            metrics=metrics,
            findings=findings,
            warnings=warnings,
            error={
                "code": "invalid_argument",
                "message": "strict_git must be a boolean",
                "retryable": False,
            },
        )

    if budget_bytes is not None and (type(budget_bytes) is not int or budget_bytes <= 0):
        findings.append(
            {
                "code": "invalid_budget_bytes",
                "severity": "blocker",
                "message": "budget_bytes must be a positive integer (booleans rejected)",
            }
        )
        metrics["blocker_count"] = 1
        return _build_receipt(
            started_at=started_at,
            start_perf=start_perf,
            status="failed",
            tool_versions=tool_versions,
            inputs=inputs,
            metrics=metrics,
            findings=findings,
            warnings=warnings,
            error={
                "code": "invalid_budget_bytes",
                "message": "budget_bytes must be a strictly positive integer",
                "retryable": False,
            },
        )

    if paths is not None and isinstance(paths, (str, bytes)):
        findings.append(
            {
                "code": "invalid_paths",
                "severity": "blocker",
                "message": "paths must be an iterable of relative path strings, not a bare string",
            }
        )
        metrics["blocker_count"] = 1
        return _build_receipt(
            started_at=started_at,
            start_perf=start_perf,
            status="failed",
            tool_versions=tool_versions,
            inputs=inputs,
            metrics=metrics,
            findings=findings,
            warnings=warnings,
            error={
                "code": "invalid_paths",
                "message": "paths must be an iterable of strings, not a single str or bytes",
                "retryable": False,
            },
        )

    try:
        root_resolved = Path(root).resolve(strict=True)
    except OSError:
        findings.append(
            {
                "code": "invalid_root",
                "severity": "blocker",
                "message": "Preflight root directory does not exist or cannot be resolved",
            }
        )
        metrics["blocker_count"] = 1
        return _build_receipt(
            started_at=started_at,
            start_perf=start_perf,
            status="failed",
            tool_versions=tool_versions,
            inputs=inputs,
            metrics=metrics,
            findings=findings,
            warnings=warnings,
            error={
                "code": "invalid_root",
                "message": "Preflight root directory does not exist",
                "retryable": False,
            },
        )

    if not root_resolved.is_dir():
        findings.append(
            {
                "code": "invalid_root",
                "severity": "blocker",
                "message": "Preflight root must be a directory",
            }
        )
        metrics["blocker_count"] = 1
        return _build_receipt(
            started_at=started_at,
            start_perf=start_perf,
            status="failed",
            tool_versions=tool_versions,
            inputs=inputs,
            metrics=metrics,
            findings=findings,
            warnings=warnings,
            error={
                "code": "invalid_root",
                "message": "Preflight root must be a directory",
                "retryable": False,
            },
        )

    # 1. Disk budget check
    try:
        usage = shutil.disk_usage(root_resolved)
    except OSError as exc:
        findings.append(
            {
                "code": "disk_usage_failed",
                "severity": "blocker",
                "message": f"Unable to read disk free space: {exc.strerror}",
            }
        )
    else:
        metrics["disk_total_bytes"] = usage.total
        metrics["disk_used_bytes"] = usage.used
        metrics["disk_free_bytes"] = usage.free
        if budget_bytes is not None:
            metrics["disk_budget_bytes"] = budget_bytes
            if usage.free < budget_bytes:
                findings.append(
                    {
                        "code": "disk_budget_insufficient",
                        "severity": "blocker",
                        "rule_id": "disk.budget",
                        "message": (
                            f"Insufficient free disk space: {usage.free} bytes available, "
                            f"{budget_bytes} bytes required"
                        ),
                    }
                )

    # 2. Git availability check & candidate discovery
    git_available = False
    git_view_skipped = False
    if strict_git or paths is None:
        git_available, git_reason = _probe_git_repo(root_resolved)
        if not git_available:
            if strict_git:
                findings.append(
                    {
                        "code": "git_unavailable",
                        "severity": "blocker",
                        "rule_id": "git.required",
                        "message": f"Strict Git check failed: {git_reason}",
                    }
                )
            elif paths is None:
                git_view_skipped = True
                msg = f"Git view unavailable with strict_git=False ({git_reason}); skipped file scan"
                warnings.append(msg)
                findings.append(
                    {
                        "code": "git_view_skipped",
                        "severity": "warning",
                        "message": msg,
                    }
                )

    candidates: list[tuple[str, Path | None]] = []
    if paths is not None:
        expanded, path_findings = _expand_explicit_paths(root_resolved, paths)
        findings.extend(path_findings)
        candidates = [(rel, full) for rel, full in expanded]
    elif git_available:
        git_paths, git_findings, git_err = _list_git_candidates(root_resolved)
        findings.extend(git_findings)
        if git_err:
            findings.append(
                {
                    "code": "git_ls_files_failed",
                    "severity": "blocker",
                    "rule_id": "git.ls_files",
                    "message": f"Unable to list Git candidate files: {git_err}",
                }
            )
        else:
            for rel in git_paths:
                if _contains_git_segment(rel):
                    findings.append(
                        {
                            "code": "path_unsafe",
                            "severity": "blocker",
                            "message": "Git entry inside .git directory rejected",
                        }
                    )
                    continue
                if not is_safe_relative_path(rel):
                    findings.append(
                        {
                            "code": "path_unsafe",
                            "severity": "blocker",
                            "message": f"Unsafe or non-relative Git path rejected: {rel!r}",
                        }
                    )
                    candidates.append((rel, None))
                    continue
                resolved, err_code, err_msg = _check_safe_existing_target(root_resolved, rel)
                if err_code is not None or resolved is None:
                    if err_code == "path_missing":
                        candidates.append((rel, None))
                    else:
                        findings.append(
                            _attach_safe_path(
                                {
                                    "code": err_code or "path_unsafe",
                                    "severity": "blocker",
                                    "message": err_msg or f"Unsafe Git candidate path: {rel!r}",
                                },
                                rel,
                            )
                        )
                        candidates.append((rel, None))
                    continue
                candidates.append((rel, resolved))

    metrics["candidates_total"] = len(candidates)

    # 3. Deny-list & secret scans
    for rel_path, full_path in candidates:
        deny = _check_denylist(rel_path)
        if deny is not None:
            findings.append(deny)
        if full_path is None:
            continue
        secret_findings, secret_warnings, scan_status = _scan_secrets_in_file(
            rel_path, full_path, MAX_SCAN_BYTES
        )
        findings.extend(secret_findings)
        warnings.extend(secret_warnings)
        if scan_status == "scanned":
            metrics["files_secret_scanned"] += 1
        elif scan_status == "skipped_binary":
            metrics["files_skipped_binary"] += 1
        elif scan_status == "skipped_large":
            metrics["files_skipped_large"] += 1
        else:
            metrics["files_skipped_unreadable"] += 1

    # 4. Optional provenance manifest check
    if provenance_manifest is not None:
        if not isinstance(provenance_manifest, (str, Path)):
            findings.append(
                {
                    "code": "provenance_invalid_arg",
                    "severity": "blocker",
                    "message": "provenance_manifest must be a path string or Path",
                }
            )
        else:
            prov_findings, prov_ref, prov_count = _validate_provenance_manifest(
                root_resolved, provenance_manifest
            )
            findings.extend(prov_findings)
            if prov_ref is not None:
                inputs.append(prov_ref)
            metrics["provenance_assets_checked"] = prov_count

    blockers = [item for item in findings if item.get("severity") == "blocker"]
    warn_items = [item for item in findings if item.get("severity") == "warning"]
    metrics["blocker_count"] = len(blockers)
    metrics["warning_count"] = len(warn_items)

    if blockers:
        status = "failed"
        error: dict[str, Any] | None = {
            "code": "preflight_blocked",
            "message": f"Preflight detected {len(blockers)} blocker finding(s)",
            "retryable": False,
        }
    elif git_view_skipped:
        status = "abstain"
        error = {
            "code": "git_view_skipped",
            "message": "Git view unavailable and no explicit paths provided; file scan was skipped",
            "retryable": False,
        }
    else:
        status = "ok"
        error = None

    return _build_receipt(
        started_at=started_at,
        start_perf=start_perf,
        status=status,
        tool_versions=tool_versions,
        inputs=inputs,
        metrics=metrics,
        findings=findings,
        warnings=warnings,
        error=error,
    )


def _write_stdout_utf8(text: str) -> None:
    payload = (text + "\n").encode("utf-8")
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()
    else:
        sys.stdout.write(text + "\n")


def _parse_budget_arg(raw: str) -> int:
    if not re.fullmatch(r"[0-9]+", raw):
        raise ValueError(f"invalid --budget-bytes value: {raw!r} (expected positive integer)")
    value = int(raw, 10)
    if value <= 0:
        raise ValueError("--budget-bytes must be greater than zero")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -B -m avs.preflight",
        description="Read-only preflight checks producing an avs.receipt.v1 JSON receipt.",
    )
    parser.add_argument("root", nargs="?", default=".", help="Workspace root directory (default: .)")
    parser.add_argument(
        "--budget-bytes",
        dest="budget_bytes",
        default=None,
        help="Required free disk bytes (strictly positive integer)",
    )
    parser.add_argument(
        "--manifest",
        dest="manifest",
        default=None,
        help="Optional provenance manifest JSON file to verify",
    )
    parser.add_argument(
        "--strict-git",
        dest="strict_git",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Require a valid Git work tree (default: --strict-git)",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit JSON receipt to stdout (default format)",
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Explicitly run in read-only mode (preflight never writes files)",
    )
    args = parser.parse_args(argv)

    budget: int | None = None
    if args.budget_bytes is not None:
        try:
            budget = _parse_budget_arg(args.budget_bytes)
        except ValueError as exc:
            receipt = make_receipt(
                COMMAND_NAME,
                "failed",
                tool_versions=detect_tool_versions(),
                inputs=[{"role": "root", "path": ".", "mode": "git_view"}],
                metrics={"blocker_count": 1, "warning_count": 0},
                findings=[
                    {
                        "code": "invalid_budget_bytes",
                        "severity": "blocker",
                        "message": str(exc),
                    }
                ],
                error={
                    "code": "invalid_budget_bytes",
                    "message": str(exc),
                    "retryable": False,
                },
            )
            _write_stdout_utf8(dumps_receipt(receipt, indent=None if args.json_output else 2))
            return receipt["exit_code"]

    receipt = run_preflight(
        args.root,
        budget_bytes=budget,
        strict_git=args.strict_git,
        provenance_manifest=args.manifest,
    )
    _write_stdout_utf8(dumps_receipt(receipt, indent=None if args.json_output else 2))
    return receipt["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
