"""Machine-readable receipt support for AVS CLI commands (`avs.receipt.v1`)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .receipt import (
    EXIT_CODES,
    default_next_action,
    detect_tool_versions,
    dumps_receipt,
    is_safe_relative_path,
    make_receipt,
    utc_now_iso,
    validate_receipt,
)

_MAX_HASH_BYTES = 64 * 1024 * 1024


class ReceiptWriteError(OSError):
    """Raised when a requested receipt file cannot be written safely."""


class ReceiptTimer:
    """Record a UTC start time and elapsed seconds for one CLI invocation."""

    def __init__(self) -> None:
        self.started_at = utc_now_iso()
        self._started = time.monotonic()

    def elapsed(self) -> float:
        return round(max(0.0, time.monotonic() - self._started), 6)


def _resolve(path: Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _path_identity(path: Any) -> str:
    resolved = Path(path).expanduser().resolve(strict=False)
    text = os.path.normpath(os.fspath(resolved))
    # Windows ignores trailing dots and spaces in path components. Keep the
    # identity check consistent with the filesystem's normalized spelling.
    if os.name == "nt":
        trimmed = text.rstrip(" .")
        if trimmed:
            text = trimmed
    return os.path.normcase(text)


def _same_path(left: Any, right: Any) -> bool:
    left_path = Path(left).expanduser()
    right_path = Path(right).expanduser()
    if _path_identity(left_path) == _path_identity(right_path):
        return True
    try:
        return os.path.samefile(left_path, right_path)
    except OSError:
        return False


def ensure_distinct_receipt_path(
    receipt_path: Path,
    protected_paths: Iterable[Any] = (),
) -> Path:
    """Reject a receipt destination that aliases any protected input/output path."""
    target = Path(receipt_path).expanduser()
    for item in protected_paths:
        if item is None:
            continue
        if isinstance(item, tuple) and len(item) == 2:
            label, raw = item
        else:
            label, raw = None, item
        if raw is None:
            continue
        if _same_path(target, raw):
            prefix = f"{label} " if label else ""
            raise ReceiptWriteError(
                f"receipt path conflicts with protected {prefix}path: "
                f"{Path(raw).expanduser()}"
            )
    return target


def _path_is_within(path: Any, root: Any) -> bool:
    child = _path_identity(path)
    parent = _path_identity(root)
    try:
        return os.path.commonpath((child, parent)) == parent
    except ValueError:
        return False


def ensure_receipt_outside_owned_paths(
    receipt_path: Path,
    owned_directories: Iterable[Any] = (),
    protected_paths: Iterable[Any] = (),
) -> Path:
    """Reject a receipt placed inside a directory or tree the command will own."""
    target = ensure_distinct_receipt_path(receipt_path, protected_paths)
    for item in owned_directories:
        if item is None:
            continue
        if isinstance(item, tuple) and len(item) == 2:
            label, raw = item
        else:
            label, raw = None, item
        if raw is None:
            continue
        # A receipt is a file. It must neither land inside an output tree nor
        # occupy a path that would prevent that tree from being created.
        if _path_is_within(target, raw) or _path_is_within(raw, target):
            prefix = f"{label} " if label else ""
            raise ReceiptWriteError(
                f"receipt path overlaps protected {prefix}output tree: "
                f"{Path(raw).expanduser()}"
            )
    return target


def _relative_to_cwd(path: Path) -> str | None:
    try:
        relative = _resolve(path).relative_to(Path.cwd().resolve())
    except (OSError, ValueError):
        return None
    value = relative.as_posix()
    return value if is_safe_relative_path(value, allow_dot=True) else None


def _file_details(path: Path) -> tuple[str | None, int | None]:
    """Return optional SHA-256 and size for a regular file, never failing a command."""
    try:
        target = Path(path).resolve(strict=True)
        if not target.is_file():
            return None, None
        size = target.stat().st_size
        if size > _MAX_HASH_BYTES:
            return None, size
        with target.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        return digest, size
    except OSError:
        return None, None


def describe_path(
    path: Any,
    *,
    role: str,
    root: Path | None = None,
    hash_file: bool = False,
    label: str | None = None,
) -> dict[str, Any] | None:
    """Describe an input or artifact without leaking unsafe absolute paths."""
    if path is None:
        return None
    raw = Path(path)
    candidate = raw if raw.is_absolute() else (Path(root) / raw if root is not None else raw)
    resolved = _resolve(candidate)
    name = label or raw.name or resolved.name or "path"
    relative = _relative_to_cwd(candidate)
    if relative is None and root is not None:
        try:
            value = resolved.relative_to(Path(root).resolve()).as_posix()
            if is_safe_relative_path(value, allow_dot=True):
                relative = value
        except (OSError, ValueError):
            pass
    item: dict[str, Any] = {"role": role, "name": name}
    if relative is not None:
        item["path"] = relative
    if hash_file:
        digest, size = _file_details(resolved)
        if digest is not None:
            item["sha256"] = digest
        if size is not None:
            item["size"] = size
    return item


def _add_unique(items: list[dict[str, Any]], item: dict[str, Any] | None) -> None:
    if item is None:
        return
    key = (item.get("role"), item.get("path"), item.get("name"), item.get("sha256"))
    for existing in items:
        existing_key = (
            existing.get("role"), existing.get("path"),
            existing.get("name"), existing.get("sha256"),
        )
        if key == existing_key:
            return
    items.append(item)


def add_input(
    inputs: list[dict[str, Any]],
    path: Any,
    role: str,
    *,
    root: Path | None = None,
    hash_file: bool = True,
    label: str | None = None,
) -> None:
    """Append one input descriptor when the path was supplied."""
    _add_unique(
        inputs,
        describe_path(path, role=role, root=root, hash_file=hash_file, label=label),
    )


def _project_asset_entries(project: Any) -> list[tuple[str, str, Path, Path]]:
    try:
        project_path = Path(project).expanduser().resolve(strict=True)
        doc = json.loads(project_path.read_bytes().decode("utf-8-sig"))
        assets = doc.get("assets", {})
        if not isinstance(assets, dict):
            return []
        entries: list[tuple[str, str, Path, Path]] = []
        for key, item in sorted(assets.items()):
            if not isinstance(item, dict):
                continue
            rel = item.get("path")
            if not is_safe_relative_path(rel):
                continue
            entries.append((str(key), rel, project_path.parent / rel, project_path.parent))
        return entries
    except (OSError, ValueError, TypeError, AttributeError, UnicodeDecodeError):
        return []


def project_asset_paths(project: Any) -> list[Path]:
    """Return normalized paths for assets declared by a project JSON file."""
    return [path for _, _, path, _ in _project_asset_entries(project)]


def add_project_assets(inputs: list[dict[str, Any]], project: Any) -> None:
    """Best-effort input hashes for assets declared by a project JSON file."""
    for key, rel, asset_path, root in _project_asset_entries(project):
        _add_unique(
            inputs,
            describe_path(
                asset_path,
                role=f"asset:{key}",
                root=root,
                hash_file=True,
                label=rel,
            ),
        )


def _catalog_asset_entries(catalog: Any) -> list[tuple[str, str, Path, Path]]:
    try:
        catalog_path = Path(catalog).expanduser().resolve(strict=True)
        doc = json.loads(catalog_path.read_bytes().decode("utf-8-sig"))
        components = doc.get("components", {})
        entries: list[tuple[str, str, Path, Path]] = []
        if isinstance(components, dict):
            for key, item in sorted(components.items()):
                if not isinstance(item, dict):
                    continue
                rel = item.get("path")
                if not is_safe_relative_path(rel):
                    continue
                entries.append(
                    (f"component:{key}", rel, catalog_path.parent / rel, catalog_path.parent)
                )
        audio = doc.get("audio")
        if is_safe_relative_path(audio):
            entries.append(("catalog_audio", audio, catalog_path.parent / audio, catalog_path.parent))
        return entries
    except (OSError, ValueError, TypeError, AttributeError, UnicodeDecodeError):
        return []


def catalog_asset_paths(catalog: Any) -> list[Path]:
    """Return normalized paths for media declared by a catalog JSON file."""
    return [path for _, _, path, _ in _catalog_asset_entries(catalog)]


def add_catalog_assets(inputs: list[dict[str, Any]], catalog: Any) -> None:
    """Best-effort input hashes for media declared by a catalog JSON file."""
    for role, rel, asset_path, root in _catalog_asset_entries(catalog):
        _add_unique(
            inputs,
            describe_path(
                asset_path,
                role=role,
                root=root,
                hash_file=True,
                label=rel,
            ),
        )


def _review_findings(result: dict[str, Any], *, prefix: str = "") -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for raw in result.get("findings", []):
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind", "unknown"))
        code = f"{prefix}{kind}"
        shots = raw.get("shots", [])
        detail: dict[str, Any] = {"kind": kind}
        if "start" in raw:
            detail["start"] = raw["start"]
        if "end" in raw:
            detail["end"] = raw["end"]
        if shots:
            detail["shots"] = shots
        message = f"{kind} detected"
        if "start" in raw and "end" in raw:
            message += f" from {raw['start']}s to {raw['end']}s"
        if shots:
            message += f" in shots {', '.join(map(str, shots))}"
        findings.append({
            "code": code,
            "severity": "warning",
            "message": message,
            "dimension": "quality",
            "evidence": dict(detail),
        })
    return findings


def _inspect_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    findings = _review_findings(report.get("review", {}), prefix="inspect.")
    findings.append({
        "code": "inspect.creative_review_pending",
        "severity": "info",
        "message": "creative review is pending; technical evidence is not approval",
        "dimension": "review",
        "evidence": {"creative_review": report.get("creative_review", "pending")},
    })
    for row in report.get("motion", []):
        if row.get("low_motion"):
            findings.append({
                "code": "inspect.low_motion",
                "severity": "info",
                "message": f"low motion in shot {row.get('shot')}",
                "dimension": "motion",
                "evidence": {
                    "shot": row.get("shot"),
                    "mean_mad": row.get("mean_mad"),
                    "peak_mad": row.get("peak_mad"),
                },
            })
        for flash in row.get("flashes", []):
            findings.append({
                "code": "inspect.flash",
                "severity": "warning",
                "message": f"possible flash at frame {flash.get('frame')} in shot {row.get('shot')}",
                "dimension": "motion",
                "evidence": {"shot": row.get("shot"), **flash},
            })
    for row in report.get("text", []):
        if row.get("flags"):
            findings.append({
                "code": "inspect.text",
                "severity": "warning",
                "message": f"text box flags in shot {row.get('shot')}: {', '.join(row['flags'])}",
                "dimension": "text",
                "evidence": {
                    "shot": row.get("shot"),
                    "kind": row.get("kind"),
                    "flags": row.get("flags"),
                    "start": row.get("start"),
                    "end": row.get("end"),
                },
            })
    seam = report.get("loop")
    if isinstance(seam, dict) and seam.get("flagged"):
        findings.append({
            "code": "inspect.loop",
            "severity": "warning",
            "message": "loop seam differs from adjacent frame steps",
            "dimension": "loop",
            "evidence": dict(seam),
        })
    audio = report.get("audio")
    if isinstance(audio, dict):
        if audio.get("off_target"):
            findings.append({
                "code": "inspect.loudness",
                "severity": "warning",
                "message": "integrated loudness is off target",
                "dimension": "audio",
                "evidence": dict(audio),
            })
        if audio.get("high_peak"):
            findings.append({
                "code": "inspect.true_peak",
                "severity": "warning",
                "message": "true peak exceeds threshold",
                "dimension": "audio",
                "evidence": dict(audio),
            })
    return findings


def _metrics(command: str, result: Any) -> tuple[dict[str, Any], list[str]]:
    metrics: dict[str, Any] = {}
    warnings: list[str] = []
    if not isinstance(result, dict):
        return {"result_type": type(result).__name__}, warnings
    if command == "plan":
        for key in ("frames", "fps", "width", "height", "audio", "shots"):
            if key in result:
                metrics[key] = result[key]
        metrics["shot_count"] = len(result.get("shots", []))
    elif command == "status":
        for key in ("frames", "shots", "final"):
            if key in result:
                metrics[key] = result[key]
        shots = result.get("shots", [])
        metrics["hit_count"] = sum(1 for s in shots if isinstance(s, dict) and s.get("state") == "hit")
        metrics["miss_count"] = sum(1 for s in shots if isinstance(s, dict) and s.get("state") == "miss")
        final = result.get("final", {})
        if isinstance(final, dict):
            metrics["final_state"] = final.get("state")
    elif command in ("render", "verify", "review"):
        for key in ("frames", "fps", "width", "height", "codecs", "plan", "assets"):
            if key in result:
                metrics[key] = result[key]
        metrics["asset_count"] = len(result.get("assets", {}))
        if command == "review":
            metrics["finding_count"] = len(result.get("findings", []))
    elif command == "build":
        for key in ("frames", "fps", "width", "height", "codecs", "plan", "shots",
                    "final", "seconds"):
            if key in result:
                metrics[key] = result[key]
        warnings.extend(str(w) for w in result.get("warnings", []) if str(w).strip())
        metrics["warning_count"] = len(warnings)
    elif command == "direct":
        for key in ("title", "width", "height", "fps", "frames", "fingerprint",
                    "unresolved"):
            if key in result:
                metrics[key] = result[key]
        shots = result.get("shots", [])
        metrics["shot_count"] = len(shots)
        metrics["unresolved_count"] = len(result.get("unresolved", []))
        metrics["routes"] = {
            str(shot.get("id")): shot.get("route")
            for shot in shots
            if isinstance(shot, dict)
        }
    elif command == "cast":
        metrics["shot_count"] = len(result)
        metrics["shot_ids"] = sorted(map(str, result.keys()))
    elif command == "inspect_take":
        for key in ("sha256", "creative_review", "unchecked", "thresholds",
                    "audio", "loop", "feed", "text", "motion"):
            if key in result:
                metrics[key] = result[key]
        metrics["finding_count"] = len(_inspect_findings(result))
        if result.get("creative_review") == "pending":
            metrics["creative_review_pending"] = True
    elif command in ("produce", "editorial"):
        for key in ("state", "reason", "fingerprint", "take"):
            if key in result:
                metrics[key] = result[key]
        metrics["round_count"] = len(result.get("rounds", []))
        if "error" in result:
            metrics["stage_error"] = result["error"]
        if "failure" in result:
            metrics["stage_failure"] = result["failure"]
    elif command == "chapters":
        for key in ("frames", "fps", "width", "height", "codecs", "plan", "sha256",
                    "pcm_samples", "audio"):
            if key in result:
                metrics[key] = result[key]
        metrics["chapter_count"] = len(result.get("chapters", []))
        metrics["seam_count"] = len(result.get("seams", []))
    elif command == "gallery":
        for key in ("count", "frames"):
            if key in result:
                metrics[key] = result[key]
        if result.get("directory"):
            metrics["directory_name"] = Path(result["directory"]).name
    elif command == "register":
        for key in ("id", "title", "category"):
            if key in result:
                metrics[key] = result[key]
    return metrics, warnings


def _status_for(command: str, result: Any, *, explicit_exit: int | None = None) -> tuple[str, int, list[dict[str, Any]], list[str], dict[str, Any] | None]:
    findings: list[dict[str, Any]] = []
    warnings: list[str] = []
    error: dict[str, Any] | None = None
    if not isinstance(result, dict):
        return "ok", 0, findings, warnings, error
    if command in ("produce", "editorial") and result.get("state") == "needs_review":
        status = "needs_review"
    elif command == "review" and result.get("findings"):
        status = "needs_review"
        findings = _review_findings(result, prefix="review.")
    elif command == "inspect_take":
        findings = _inspect_findings(result)
        status = "needs_review"
        warnings.append("creative review is pending; technical evidence is not approval")
    elif command == "direct" and result.get("unresolved"):
        status = "needs_review"
        findings = [
            {
                "code": "direct.unresolved",
                "severity": "warning",
                "message": f"shot {shot} needs a selection decision",
                "dimension": "selection",
                "evidence": {"shot": shot},
            }
            for shot in result.get("unresolved", [])
        ]
    else:
        status = "ok"
    if explicit_exit is not None and explicit_exit != EXIT_CODES[status]:
        if explicit_exit == 2 and status == "ok":
            status = "needs_review"
        elif explicit_exit == 1:
            status = "failed"
            error = {
                "code": f"{command}.failed",
                "message": result.get("reason") or f"{command} failed",
                "retryable": False,
            }
    return status, EXIT_CODES[status], findings, warnings, error


def _artifacts(
    command: str,
    result: Any,
    *,
    output_dir: Path | None,
    output_file: Path | None,
    cache_dir: Path | None,
    report: Path | None,
) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    if output_file is not None:
        _add_unique(artifacts, describe_path(output_file, role="output", hash_file=True))
    if output_dir is not None and output_dir.exists():
        _add_unique(artifacts, describe_path(output_dir, role="output", hash_file=False))
    if command in ("build", "status") and cache_dir is not None and cache_dir.exists():
        _add_unique(artifacts, describe_path(cache_dir, role="cache", hash_file=False))
    if isinstance(result, dict):
        for key in ("journal",):
            if result.get(key):
                _add_unique(artifacts, describe_path(result[key], role=key, hash_file=True))
    if command in ("render", "verify", "review") and output_file is not None:
        _add_unique(artifacts, describe_path(output_file, role="media", hash_file=True))
    if command == "inspect_take" and output_dir is not None:
        for name in ("feed.jpg", "report.json", "critique.template.json"):
            _add_unique(artifacts, describe_path(output_dir / name, role="inspect", hash_file=True))
    if command == "chapters" and output_dir is not None:
        for name in ("video.mp4", "report.json", "chapters.json"):
            _add_unique(artifacts, describe_path(output_dir / name, role="chapter", hash_file=True))
        if isinstance(result, dict):
            for row in result.get("chapters", []):
                if isinstance(row, dict) and row.get("take"):
                    _add_unique(
                        artifacts,
                        describe_path(output_dir / row["take"], role="chapter", hash_file=True),
                    )
    if command == "gallery" and output_dir is not None:
        for name in ("index.html", "catalog.json", "project.json", "reel.mp4"):
            _add_unique(artifacts, describe_path(output_dir / name, role="gallery", hash_file=True))
    if command in ("produce", "editorial") and output_dir is not None:
        for name in ("storyboard.json", "report.json", "editorial.json"):
            path = output_dir / name
            if path.exists():
                _add_unique(artifacts, describe_path(path, role=command, hash_file=True))
        if command == "produce":
            for take in sorted(output_dir.glob("round-*"))[:16]:
                for name in ("project.json", "video.mp4", "review.json"):
                    path = take / name
                    if path.exists():
                        _add_unique(artifacts, describe_path(path, role="produce", hash_file=True))
        if command == "editorial":
            for take in sorted(output_dir.glob("round-*"))[:16]:
                for name in ("video.mp4", "evidence/report.json", "evidence/request.json"):
                    path = take / name
                    if path.exists():
                        _add_unique(artifacts, describe_path(path, role="editorial", hash_file=True))
    if report is not None:
        _add_unique(artifacts, describe_path(report, role="receipt", hash_file=False))
    return artifacts


def _failure_code(exc: BaseException) -> str:
    if isinstance(exc, ReceiptWriteError):
        return "receipt_unwritable"
    if isinstance(exc, FileNotFoundError):
        return "missing_input"
    if isinstance(exc, FileExistsError):
        return "output_exists"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    if isinstance(exc, IsADirectoryError):
        return "invalid_path"
    if isinstance(exc, ValueError):
        return "invalid_input"
    return "command_failed"


def build_receipt(
    *,
    command: str,
    timer: ReceiptTimer,
    result: Any = None,
    inputs: list[dict[str, Any]] | None = None,
    output_dir: Path | None = None,
    output_file: Path | None = None,
    cache_dir: Path | None = None,
    report: Path | None = None,
    explicit_exit: int | None = None,
    error: BaseException | None = None,
) -> tuple[dict[str, Any], int]:
    """Create a validated receipt and the exact exit code it declares."""
    tool_versions = detect_tool_versions()
    if error is not None:
        status = "failed"
        code = _failure_code(error)
        raw_message = str(error) or type(error).__name__
        message = raw_message[:4000]
        err = {
            "code": code,
            "message": message,
            "retryable": isinstance(error, (PermissionError, TimeoutError)),
        }
        doc = make_receipt(
            f"avs.{command}",
            status,
            started_at=timer.started_at,
            elapsed_s=timer.elapsed(),
            tool_versions=tool_versions,
            inputs=[item for item in (inputs or []) if isinstance(item, dict)],
            artifacts=[],
            metrics={},
            findings=[],
            warnings=[],
            error=err,
            next_action=default_next_action(status, err),
        )
        return doc, EXIT_CODES[status]
    status, code, findings, warnings, explicit_error = _status_for(
        command, result, explicit_exit=explicit_exit
    )
    metrics, result_warnings = _metrics(command, result)
    warnings.extend(result_warnings)
    error_doc = explicit_error
    if status == "failed" and error_doc is None:
        error_doc = {
            "code": f"{command}.failed",
            "message": f"{command} failed",
            "retryable": False,
        }
    next_action = (
        None
        if status == "ok"
        else default_next_action(status, error_doc)
    )
    doc = make_receipt(
        f"avs.{command}",
        status,
        exit_code=code,
        started_at=timer.started_at,
        elapsed_s=timer.elapsed(),
        tool_versions=tool_versions,
        inputs=inputs or [],
        artifacts=_artifacts(
            command,
            result,
            output_dir=output_dir,
            output_file=output_file,
            cache_dir=cache_dir,
            report=report,
        ),
        metrics=metrics,
        findings=findings,
        warnings=warnings,
        error=error_doc,
        next_action=next_action,
    )
    return doc, code


def preflight_target(
    path: Path,
    *,
    protected_paths: Iterable[Any] = (),
    owned_directories: Iterable[Any] = (),
) -> Path:
    """Validate a requested receipt destination before running the command."""
    target = ensure_receipt_outside_owned_paths(
        Path(path).expanduser(), owned_directories, protected_paths
    )
    if not str(target):
        raise ReceiptWriteError("receipt path is empty")
    if target.exists() and target.is_dir():
        raise ReceiptWriteError(f"receipt path is a directory: {target}")
    parent = target.parent
    if not parent.is_dir():
        raise ReceiptWriteError(f"receipt parent directory does not exist: {parent}")
    if target.exists() and not target.is_file():
        raise ReceiptWriteError(f"receipt path is not a regular file: {target}")
    if target.exists():
        try:
            with target.open("r+b"):
                pass
        except OSError as exc:
            raise ReceiptWriteError(f"receipt path is not writable: {target}") from exc
    probe: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=parent, prefix=".receipt-check-", delete=False
        ) as stream:
            probe = stream.name
            stream.write("")
    except OSError as exc:
        raise ReceiptWriteError(f"receipt directory is not writable: {parent}") from exc
    finally:
        if probe:
            try:
                os.unlink(probe)
            except OSError:
                pass
    return target


def write_receipt(
    path: Path,
    doc: dict[str, Any],
    *,
    protected_paths: Iterable[Any] = (),
    owned_directories: Iterable[Any] = (),
) -> None:
    """Validate and atomically publish a receipt JSON file."""
    check = validate_receipt(doc)
    if not check["ok"]:
        raise ReceiptWriteError("invalid receipt: " + "; ".join(check["errors"]))
    target = ensure_receipt_outside_owned_paths(
        Path(path).expanduser(), owned_directories, protected_paths
    )
    parent = target.parent
    if not parent.is_dir():
        raise ReceiptWriteError(f"receipt parent directory does not exist: {parent}")
    if target.exists() and target.is_dir():
        raise ReceiptWriteError(f"receipt path is a directory: {target}")
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=parent, prefix=".receipt-", suffix=".tmp", delete=False
        ) as stream:
            tmp_name = stream.name
            stream.write(dumps_receipt(doc) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
    except OSError as exc:
        raise ReceiptWriteError(f"cannot write receipt {target}: {exc}") from exc
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def receipt_after_error(
    *,
    command: str,
    timer: ReceiptTimer,
    path: Path,
    inputs: list[dict[str, Any]] | None = None,
    protected_paths: Iterable[Any] = (),
    owned_directories: Iterable[Any] = (),
) -> None:
    """Best-effort failed receipt for argparse failures; never masks the exit."""
    try:
        doc, _ = build_receipt(
            command=command,
            timer=timer,
            inputs=inputs or [],
            error=ValueError("invalid command line arguments"),
        )
        write_receipt(
            path,
            doc,
            protected_paths=protected_paths,
            owned_directories=owned_directories,
        )
    except OSError:
        pass
