#!/usr/bin/env python3
"""Local, layered CI runner for Agent Video Studio (stdlib only, no network)."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "avs.local_ci.v1"
TOOL_VERSION = "0.1.0"
REPO_ROOT = Path(__file__).resolve().parents[1]
TIERS = ("fast", "smoke", "regression")
PREFLIGHT_STEP_NAME = "preflight"
PREFLIGHT_TIMEOUT_S = 60.0
PREFLIGHT_MAX_STDOUT_BYTES = 2 * 1024 * 1024

# Selected pure-logic / lightweight suites. Media encoding/decoding and heavy
# end-to-end tests live in smoke/regression (the full suite remains available
# with `python -B -m unittest discover -s tests -v`).
FAST_TEST_MODULES = [
    "test_director",
    "test_queueing",
    "test_shot_advisory",
    "test_skill_timing",
    "test_beacon",
    "test_cast",
    "test_client",
    "test_mcp",
    "test_motion_plan",
    "test_stage",
    "test_harness_check",
    "test_local_ci",
]

SECRET_PATTERNS = (
    (re.compile(r"(?i)(api[_-]?key|token|secret|password|authorization)\s*[:=]\s*\S+"),
     r"\1=[redacted]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [redacted]"),
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _sanitize(value: str, limit: int = 4000) -> str:
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    # Do not leak long environment dumps or user home paths in reports.
    text = text.replace(str(Path.home()), "~")
    if len(text) > limit:
        text = text[:limit] + f"\n...[truncated {len(text) - limit} chars]"
    return text


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    root = str(REPO_ROOT)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = root + (os.pathsep + existing if existing else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _command_display(argv: list[str]) -> str:
    return " ".join(argv)


def _preflight_manifest_path(path: Path | None) -> Path | None:
    if path is None:
        return None
    candidate = path if path.is_absolute() else (Path.cwd() / path)
    return candidate.resolve()


def _preflight_command(manifest: Path | None, root: Path = REPO_ROOT) -> list[str]:
    argv = [
        sys.executable, "-B", "-m", "avs.preflight",
        str(root), "--dry-run", "--json",
    ]
    if manifest is not None:
        argv.extend(["--manifest", str(manifest)])
    return argv


def _preflight_error_summary(finding: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in ("code", "severity", "rule_id", "path", "line", "message", "evidence"):
        if key in finding and finding[key] is not None:
            value = finding[key]
            summary[key] = _sanitize(value, 500) if isinstance(value, str) else value
    return summary


def _parse_preflight_receipt(
    stdout: str,
) -> tuple[dict[str, Any] | None, str | None]:
    text = stdout.strip()
    if not text:
        return None, "preflight produced no JSON receipt"
    try:
        receipt = json.loads(text)
    except ValueError as exc:
        return None, f"preflight produced invalid JSON receipt: {exc}"
    if not isinstance(receipt, dict):
        return None, "preflight JSON receipt must be an object"
    if receipt.get("command") != "avs.preflight":
        return None, "preflight JSON receipt has unexpected command"
    if receipt.get("schema_version") != "avs.receipt.v1":
        return None, "preflight JSON receipt has unexpected schema_version"
    metrics = receipt.get("metrics")
    findings = receipt.get("findings")
    warnings = receipt.get("warnings")
    if not isinstance(metrics, dict) or not isinstance(findings, list) or not isinstance(warnings, list):
        return None, "preflight JSON receipt is missing metrics/findings/warnings"
    return receipt, None


def _attach_preflight_summary(
    step: dict[str, Any],
    receipt: dict[str, Any] | None,
    *,
    parse_error: str | None = None,
) -> dict[str, Any]:
    if receipt is None:
        failure_code = _preflight_failure_code(
            " ".join(
                part
                for part in (
                    parse_error or "",
                    step.get("stderr_summary") or "",
                    step.get("stdout_summary") or "",
                )
                if part
            )
        )
        step.update({
            "preflight_status": None,
            "preflight_failure_code": failure_code,
            "findings_count": None,
            "blocker_count": None,
            "warning_count": None,
            "warning_messages": [],
            "findings": [],
            "findings_truncated": False,
            "metrics": {},
            "inputs": [],
            "provenance_assets_checked": None,
            "preflight_schema_version": None,
            "preflight_tool_versions": {},
            "preflight_artifacts": [],
        })
        step["preflight_error"] = _sanitize(parse_error or "preflight receipt unavailable")
        return step

    metrics = receipt.get("metrics") if isinstance(receipt.get("metrics"), dict) else {}
    findings = receipt.get("findings") if isinstance(receipt.get("findings"), list) else []
    receipt_warnings = receipt.get("warnings") if isinstance(receipt.get("warnings"), list) else []
    blocker_count = metrics.get("blocker_count")
    if not isinstance(blocker_count, int) or isinstance(blocker_count, bool):
        blocker_count = sum(
            1 for finding in findings
            if isinstance(finding, dict) and finding.get("severity") == "blocker"
        )
    warning_count = metrics.get("warning_count")
    if not isinstance(warning_count, int) or isinstance(warning_count, bool):
        warning_count = sum(
            1 for finding in findings
            if isinstance(finding, dict) and finding.get("severity") == "warning"
        )
    finding_summaries = [
        _preflight_error_summary(finding)
        for finding in findings[:50]
        if isinstance(finding, dict)
    ]
    safe_warnings = [_sanitize(str(item), 500) for item in receipt_warnings[:50]]
    error = receipt.get("error")
    safe_error: dict[str, Any] | None = None
    if isinstance(error, dict):
        safe_error = {
            key: _sanitize(value, 500) if isinstance(value, str) else value
            for key, value in error.items()
            if key in ("code", "message", "retryable")
        }
    artifact_refs: list[dict[str, Any]] = []
    artifacts = receipt.get("artifacts")
    if isinstance(artifacts, list):
        for item in artifacts[:20]:
            if not isinstance(item, dict):
                continue
            artifact_refs.append({
                key: _sanitize(value, 1000) if isinstance(value, str) else value
                for key, value in item.items()
                if key in ("path", "role", "sha256", "size_bytes")
            })
    step.update({
        "preflight_status": receipt.get("status"),
        "preflight_failure_code": None,
        "findings_count": len(findings),
        "blocker_count": blocker_count,
        "warning_count": warning_count,
        "warning_messages": safe_warnings,
        "findings": finding_summaries,
        "findings_truncated": len(findings) > len(finding_summaries),
        "metrics": {
            key: value for key, value in metrics.items()
            if key in (
                "mode", "strict_git", "candidates_total", "files_secret_scanned",
                "files_skipped_binary", "files_skipped_large", "files_skipped_unreadable",
                "provenance_assets_checked", "blocker_count", "warning_count",
                "disk_total_bytes", "disk_used_bytes", "disk_free_bytes",
            )
        },
        "inputs": receipt.get("inputs") if isinstance(receipt.get("inputs"), list) else [],
        "provenance_assets_checked": metrics.get("provenance_assets_checked"),
        "preflight_schema_version": receipt.get("schema_version"),
        "preflight_tool_versions": receipt.get("tool_versions")
        if isinstance(receipt.get("tool_versions"), dict) else {},
        "preflight_error": safe_error,
        "preflight_artifacts": artifact_refs,
    })
    return step


def _preflight_failure_code(parse_error: str | None) -> str:
    """Map execution/parse failures to a stable machine-readable code."""
    if not parse_error:
        return "preflight_unavailable"
    lower = parse_error.lower()
    if (
        "no module named" in lower
        or "module not found" in lower
        or "not a valid module name" in lower
    ):
        return "preflight_unavailable"
    if "timed out" in lower:
        return "preflight_timeout"
    if "command not found" in lower:
        return "preflight_command_not_found"
    if "exceeds bounded output" in lower:
        return "preflight_output_too_large"
    if "invalid json" in lower:
        return "preflight_invalid_json"
    if "despite exit 0" in lower:
        return "preflight_receipt_inconsistent"
    if "missing metrics" in lower or "must be an object" in lower or "unexpected" in lower:
        return "preflight_invalid_receipt"
    if "failed to start" in lower or "unexpected preflight execution" in lower:
        return "preflight_execution_error"
    return "preflight_receipt_unavailable"


def preflight_step(
    manifest: Path | None = None,
    *,
    root: Path = REPO_ROOT,
    timeout: float = PREFLIGHT_TIMEOUT_S,
) -> dict[str, Any]:
    """Run read-only preflight and return a required, sanitized step receipt."""
    argv = _preflight_command(manifest, root)
    description = "Read-only security/closed-source/provenance/disk preflight gate"
    started = time.monotonic()
    start_iso = _now_iso()
    timed_out = False
    returncode: int | None = None
    stdout = stderr = ""
    receipt: dict[str, Any] | None = None
    parse_error: str | None = None
    try:
        proc = subprocess.run(
            argv,
            cwd=str(root),
            env=_subprocess_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        returncode = proc.returncode
        stdout, stderr = proc.stdout or "", proc.stderr or ""
        if len(stdout.encode("utf-8", "replace")) > PREFLIGHT_MAX_STDOUT_BYTES:
            parse_error = "preflight JSON receipt exceeds bounded output size"
        else:
            receipt, parse_error = _parse_preflight_receipt(stdout)
    except FileNotFoundError as exc:
        stderr = f"preflight command not found: {argv[0]} ({exc})"
        returncode = 127
        parse_error = "preflight command not found"
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = 124
        out = exc.stdout
        err = exc.stderr
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        stdout = out or ""
        stderr = (err or "") + f"\nTIMEOUT after {timeout}s"
        parse_error = "preflight timed out"
    except OSError as exc:
        stderr = f"failed to start preflight: {exc}"
        returncode = 126
        parse_error = "failed to start preflight"
    except Exception as exc:  # noqa: BLE001 - fail closed on any preflight error
        stderr = f"unexpected preflight execution error: {exc}"
        returncode = 126
        parse_error = "unexpected preflight execution error"

    elapsed = round(time.monotonic() - started, 4)
    if returncode is None:
        returncode = 126
    if receipt is None and parse_error is None:
        parse_error = "preflight receipt unavailable"
    if receipt is None and returncode == 0:
        # Fail closed: a zero exit without a valid receipt is never a pass.
        returncode = 125
    if receipt is not None:
        metric_blockers = receipt.get("metrics", {}).get("blocker_count")
        if isinstance(metric_blockers, int) and metric_blockers > 0 and returncode == 0:
            parse_error = "preflight reported blockers despite exit 0"
            receipt = None
            returncode = 125
        elif returncode == 0 and receipt.get("status") != "ok":
            parse_error = "preflight reported non-ok status despite exit 0"
            receipt = None
            returncode = 125
        elif returncode != 0 and receipt.get("status") == "ok":
            parse_error = "preflight exited non-zero despite ok status"
            receipt = None
            if returncode == 0:
                returncode = 125
    status = "passed" if returncode == 0 and receipt is not None else (
        "timed_out" if timed_out else "failed"
    )
    step: dict[str, Any] = {
        "name": PREFLIGHT_STEP_NAME,
        "description": description,
        "required": True,
        "argv": argv,
        "command": _command_display(argv),
        "cwd": str(root),
        "started_at": start_iso,
        "elapsed_s": elapsed,
        "exit_code": returncode,
        "status": status,
        "stdout_summary": _sanitize(
            receipt.get("status", "") if receipt is not None else stdout,
            1000,
        ),
        "stderr_summary": _sanitize(stderr),
    }
    if manifest is not None:
        step["provenance_manifest"] = str(_preflight_manifest_path(manifest))
    if root.resolve() != REPO_ROOT.resolve():
        step["root"] = str(root)
    _attach_preflight_summary(step, receipt, parse_error=parse_error)
    return step


def run_step(
    name: str,
    argv: list[str],
    *,
    cwd: Path = REPO_ROOT,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    required: bool = True,
    description: str | None = None,
    capture_artifacts: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one command with bounded output and return a JSON-safe receipt."""
    started = time.monotonic()
    start_iso = _now_iso()
    timed_out = False
    returncode: int | None = None
    stdout = stderr = ""
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            env=env or _subprocess_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        returncode = proc.returncode
        stdout, stderr = proc.stdout or "", proc.stderr or ""
    except FileNotFoundError as exc:
        stderr = f"command not found: {argv[0]} ({exc})"
        returncode = 127
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = 124
        out = exc.stdout
        err = exc.stderr
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        stdout = out or ""
        stderr = (err or "") + (f"\nTIMEOUT after {timeout}s" if timeout else "\nTIMEOUT")
    except OSError as exc:
        stderr = f"failed to start command: {exc}"
        returncode = 126
    elapsed = round(time.monotonic() - started, 4)
    status = "passed" if returncode == 0 else ("timed_out" if timed_out else "failed")
    step: dict[str, Any] = {
        "name": name,
        "description": description or name,
        "required": required,
        "argv": argv,
        "command": _command_display(argv),
        "cwd": str(cwd),
        "started_at": start_iso,
        "elapsed_s": elapsed,
        "exit_code": returncode,
        "status": status,
        "stdout_summary": _sanitize(stdout),
        "stderr_summary": _sanitize(stderr),
    }
    if capture_artifacts is not None:
        try:
            step["artifacts"] = capture_artifacts()
        except Exception as exc:  # noqa: BLE001 - preserve step receipt on artifact error
            step["artifacts_error"] = _sanitize(str(exc))
    return step


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def _timed_function(fn: Callable[[], dict[str, Any]]) -> tuple[dict[str, Any], float]:
    start = time.monotonic()
    value = fn()
    return value, round(time.monotonic() - start, 4)


def _find_command(name: str) -> str | None:
    return shutil.which(name)


def _tool_versions() -> dict[str, Any]:
    def version_of(argv: list[str]) -> str | None:
        try:
            proc = subprocess.run(
                argv, cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=10, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return _sanitize((proc.stdout or proc.stderr or "").strip().splitlines()[0]
                         if (proc.stdout or proc.stderr or "").strip() else None, 300)

    return {
        "local_ci": TOOL_VERSION,
        "python": sys.version.split()[0],
        "ffmpeg": version_of(["ffmpeg", "-version"]) if _find_command("ffmpeg") else None,
        "ffprobe": version_of(["ffprobe", "-version"]) if _find_command("ffprobe") else None,
        "ruff": version_of([_find_command("ruff"), "--version"]) if _find_command("ruff") else None,
    }


def validate_out_dir(out: Path) -> None:
    """Refuse to overwrite an existing non-empty directory or existing report."""
    if out.exists():
        if not out.is_dir():
            raise ValueError(f"--out exists and is not a directory: {out}")
        if any(out.iterdir()):
            raise FileExistsError(f"--out must be a fresh empty directory: {out}")
    if (out / "ci_report.json").exists() or (out / "ci_report.md").exists():
        raise FileExistsError(f"--out already contains CI reports: {out}")


def prepare_out_dir(out: Path) -> Path:
    validate_out_dir(out)
    out.mkdir(parents=True, exist_ok=True)
    return out


def _syntax_ast_step() -> dict[str, Any]:
    """Parse every Python source under avs/tools/tests without writing .pyc."""
    started = time.monotonic()
    files: list[Path] = []
    for folder in ("avs", "tools", "tests"):
        base = REPO_ROOT / folder
        if base.is_dir():
            files.extend(sorted(base.rglob("*.py")))
    errors: list[dict[str, Any]] = []
    for path in files:
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            compile(tree, filename=str(path), mode="exec")
        except SyntaxError as exc:
            errors.append({
                "file": path.relative_to(REPO_ROOT).as_posix(),
                "line": exc.lineno or 1,
                "message": exc.msg,
            })
        except (OSError, UnicodeError) as exc:
            errors.append({
                "file": path.relative_to(REPO_ROOT).as_posix(),
                "line": 1,
                "message": str(exc),
            })
    elapsed = round(time.monotonic() - started, 4)
    return {
        "name": "syntax-ast",
        "description": "AST-parse avs/, tools/, tests/ .py files (no bytecode written)",
        "required": True,
        "argv": [sys.executable, "-B", "-c", "ast-parse avs tools tests"],
        "command": "in-process ast.parse(avs/, tools/, tests/)",
        "started_at": _now_iso(),
        "elapsed_s": elapsed,
        "exit_code": 0 if not errors else 1,
        "status": "passed" if not errors else "failed",
        "files_checked": len(files),
        "stdout_summary": f"checked {len(files)} python files",
        "stderr_summary": json.dumps(errors, ensure_ascii=False) if errors else "",
        "errors": errors,
    }


def fast_layer(manifest: Path | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    started = time.monotonic()

    steps.append(_syntax_ast_step())

    steps.append(run_step(
        "harness-check",
        [sys.executable, "-B", str(REPO_ROOT / "tools" / "harness_check.py"), "--json"],
        description="Read-only source/docs/skills drift check",
        timeout=60,
    ))

    preflight = preflight_step(manifest)
    steps.append(preflight)

    ruff = _find_command("ruff")
    if ruff:
        steps.append(run_step(
            "ruff-check",
            [ruff, "check", "avs", "tools", "tests"],
            description="Ruff static check when installed (no installation attempted)",
            timeout=60,
            required=True,
        ))
    else:
        steps.append({
            "name": "ruff-check",
            "description": "Ruff static check when installed",
            "required": False,
            "argv": ["ruff", "check", "avs", "tools", "tests"],
            "command": "ruff check avs tools tests",
            "started_at": _now_iso(),
            "elapsed_s": 0.0,
            "exit_code": None,
            "status": "skipped",
            "stdout_summary": "",
            "stderr_summary": (
                "ruff not found on PATH; check skipped because the capability is unavailable "
                "(not installed)"
            ),
        })

    # Run selected unittest modules in one interpreter so imports are shared.
    modules = [m for m in FAST_TEST_MODULES if (REPO_ROOT / "tests" / f"{m}.py").is_file()]
    excluded_tests = sorted(
        p.stem for p in (REPO_ROOT / "tests").glob("test_*.py")
        if p.stem not in modules
    )
    # Load directly from REPO_ROOT/tests so a site-packages `tests` package cannot shadow it.
    runner_code = (
        "import pathlib, sys, unittest; "
        "root = pathlib.Path(sys.argv[1]); "
        "mods = sys.argv[2:]; "
        "loader = unittest.TestLoader(); "
        "suite = unittest.TestSuite(); "
        "tests_dir = str(root / 'tests'); "
        "[suite.addTests(loader.discover(tests_dir, pattern=f'{m}.py')) for m in mods]; "
        "res = unittest.TextTestRunner(verbosity=2).run(suite); "
        "raise SystemExit(0 if res.wasSuccessful() else 1)"
    )
    steps.append(run_step(
        "fast-unit-tests",
        [sys.executable, "-B", "-c", runner_code, str(REPO_ROOT), *modules],
        env=_subprocess_env(),
        description="Selected pure-logic/lightweight unit tests (direct tests/ discovery)",
        timeout=120,
    ))
    steps[-1]["modules"] = modules
    steps[-1]["excluded"] = excluded_tests
    steps[-1]["excluded_reason"] = (
        "Heavy FFmpeg/render/integration tests are covered by smoke/regression "
        "or remain in the full `unittest discover` suite; no passing test was mocked out."
    )
    wall = round(time.monotonic() - started, 4)
    metadata = {
        "target_wall_s": 120,
        "wall_s": wall,
        "excluded": excluded_tests,
        "excluded_reason": steps[-1]["excluded_reason"],
        "future_workflow_step_mapping": [
            "syntax-ast -> Verify Python and test discovery",
            "harness-check -> source/docs drift gate",
            "preflight -> read-only security/closed-source/provenance/disk gate",
            "ruff-check -> static lint when installed",
            "fast-unit-tests -> fast logical test subset",
            "smoke -> Test real video output (local replacement)",
        ],
    }
    metadata["preflight"] = {
        key: preflight.get(key)
        for key in (
            "status", "exit_code", "elapsed_s", "findings_count", "blocker_count",
            "warning_count", "provenance_assets_checked", "preflight_status",
            "preflight_failure_code", "preflight_error", "metrics",
        )
    }
    return steps, metadata


def _write_synthetic_project(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    project = {
        "version": 1,
        "width": 64,
        "height": 64,
        "fps": 12,
        "shots": [
            {"id": "red", "frames": 6, "color": "#ff0000", "caption": "smoke"},
            {"id": "blue", "frames": 6, "color": "#0000ff"},
        ],
    }
    project_path = directory / "project.json"
    project_path.write_text(json.dumps(project, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    return project_path


def _run_cli_stage(
    name: str,
    action: str,
    args: list[str],
    *,
    timeout: float = 120,
    artifacts: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return run_step(
        name,
        [sys.executable, "-B", "-m", "avs", action, *args],
        env=_subprocess_env(),
        timeout=timeout,
        description=f"Real CLI stage: avs {action}",
        capture_artifacts=artifacts,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_from_stdout(step: dict[str, Any]) -> dict[str, Any] | None:
    text = step.get("stdout_summary", "")
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except ValueError:
        return None


def _program_version_check(step: dict[str, Any]) -> dict[str, Any]:
    """Attach a lightweight parsed summary without trusting a zero exit alone."""
    result = _json_from_stdout(step)
    if result is not None:
        step["result_summary"] = {
            "frames": result.get("frames"),
            "fps": result.get("fps"),
            "width": result.get("width"),
            "height": result.get("height"),
            "output": result.get("output"),
            "sha256": result.get("final", {}).get("sha256")
            if isinstance(result.get("final"), dict) else result.get("sha256"),
        }
    return step


def smoke_workflow(
    work_root: Path,
    *,
    keep: bool = True,
    manifest: Path | None = None,
    include_preflight: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Generate synthetic inputs under work_root and run the real AVS CLI."""
    started = time.monotonic()
    work_root.mkdir(parents=True, exist_ok=True)
    inputs_dir = work_root / "input"
    artifacts_dir = work_root / "artifacts"
    cache_dir = work_root / "cache"
    review_dir = work_root / "review"
    inspect_dir = work_root / "inspect"
    for path in (inputs_dir, artifacts_dir, cache_dir):
        path.mkdir(parents=True, exist_ok=True)
    project = _write_synthetic_project(inputs_dir)
    movie = artifacts_dir / "smoke.mp4"
    steps: list[dict[str, Any]] = []
    if include_preflight:
        steps.append(preflight_step(manifest))

    plan = _run_cli_stage("plan", "plan", [str(project)], timeout=60)
    _program_version_check(plan)
    steps.append(plan)
    if plan["exit_code"] != 0:
        return steps, {"phase": "plan", "project": str(project), "wall_s": round(time.monotonic() - started, 4)}

    missing_tools = [tool for tool in ("ffmpeg", "ffprobe") if _find_command(tool) is None]
    if missing_tools:
        steps.append({
            "name": "media-tools-check",
            "description": "Verify ffmpeg and ffprobe are available on PATH",
            "required": True,
            "argv": missing_tools,
            "command": f"which {' '.join(missing_tools)}",
            "cwd": str(REPO_ROOT),
            "started_at": _now_iso(),
            "elapsed_s": 0.0,
            "exit_code": 127,
            "status": "failed",
            "stdout_summary": "",
            "stderr_summary": f"missing required media tool(s) on PATH: {', '.join(missing_tools)}",
        })
        return steps, {"phase": "media-tools-check", "project": str(project),
                       "missing_tools": missing_tools, "wall_s": round(time.monotonic() - started, 4)}

    built = _run_cli_stage(
        "build", "build", [str(project), str(movie), "--cache", str(cache_dir), "--jobs", "1"],
        timeout=180,
        artifacts=lambda: {
            "movie_path": str(movie),
            "exists": movie.is_file(),
            "size_bytes": movie.stat().st_size if movie.is_file() else None,
            "sha256": _sha256(movie) if movie.is_file() else None,
        },
    )
    _program_version_check(built)
    steps.append(built)
    if built["exit_code"] != 0 or not movie.is_file():
        return steps, {"phase": "build", "project": str(project), "movie": str(movie),
                       "wall_s": round(time.monotonic() - started, 4)}

    verify = _run_cli_stage("verify", "verify", [str(project), str(movie)], timeout=120,
                            artifacts=lambda: {"movie_exists": movie.is_file(),
                                               "sha256": _sha256(movie) if movie.is_file() else None})
    _program_version_check(verify)
    steps.append(verify)

    review = _run_cli_stage("review", "review", [str(project), str(movie)], timeout=180)
    _program_version_check(review)
    steps.append(review)

    inspect_report_path = inspect_dir / "report.json"
    inspect = run_step(
        "inspect_take",
        [sys.executable, "-B", "-m", "avs.inspect_take",
         str(project), str(movie), str(inspect_dir), "--loop"],
        env=_subprocess_env(),
        timeout=180,
        description="Real CLI module stage: python -B -m avs.inspect_take",
        capture_artifacts=lambda: {
            "report_exists": inspect_report_path.is_file(),
            "feed_exists": (inspect_dir / "feed.jpg").is_file(),
            "report_sha256": _sha256(inspect_report_path)
            if inspect_report_path.is_file() else None,
        },
    )
    report: dict[str, Any] | None = None
    if inspect_report_path.is_file():
        try:
            loaded = json.loads(inspect_report_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                report = loaded
        except (OSError, ValueError):
            report = None
    if report is None:
        report = _json_from_stdout(inspect)
    if report is not None:
        inspect["result_summary"] = {
            "sha256": report.get("sha256"),
            "motion_shots": len(report.get("motion", [])) if isinstance(report.get("motion"), list) else None,
            "has_feed": isinstance(report.get("feed"), dict),
            "creative_review": report.get("creative_review"),
        }
    steps.append(inspect)

    metadata = {
        "project": str(project),
        "movie": str(movie),
        "review_output": str(review_dir),
        "inspect_output": str(inspect_dir),
        "cache": str(cache_dir),
        "wall_s": round(time.monotonic() - started, 4),
        "artifacts_retained": keep,
    }
    preflight_steps = [step for step in steps if step.get("name") == PREFLIGHT_STEP_NAME]
    if preflight_steps:
        preflight = preflight_steps[-1]
        metadata["preflight"] = {
            key: preflight.get(key)
            for key in (
                "status", "exit_code", "elapsed_s", "findings_count", "blocker_count",
                "warning_count", "provenance_assets_checked", "preflight_status",
                "preflight_failure_code", "preflight_error", "metrics",
            )
        }
    return steps, metadata


def _bench_availability() -> dict[str, Any]:
    bench = REPO_ROOT / "avs" / "bench.py"
    if not bench.is_file():
        return {"available": False, "module": "avs.bench", "status": "unmeasured",
                "reason": "avs/bench.py is not present in this checkout"}
    # Inspect source before invoking an optional concurrent worker module.
    try:
        text = bench.read_text(encoding="utf-8")
        ast.parse(text, filename=str(bench))
    except (OSError, SyntaxError) as exc:
        return {"available": False, "module": "avs.bench", "status": "unmeasured",
                "reason": f"bench module unreadable/invalid: {exc}"}
    return {"available": True, "module": "avs.bench", "status": "available"}


def _default_regression_profile() -> dict[str, Any]:
    return {
        "elapsed_ratio_max": 1.50,
        "sha256_must_match": True,
        "max_seconds_increase": 10.0,
    }


def _extract_baseline_metrics(baseline: dict[str, Any]) -> dict[str, Any]:
    """Support both flat metric dicts and prior local_ci regression reports."""
    metrics: dict[str, Any] = {}
    for key in ("wall_s", "elapsed_s", "smoke_wall_s", "movie_sha256"):
        if key in baseline:
            metrics[key] = baseline[key]
    meta = baseline.get("metadata")
    if isinstance(meta, dict):
        if "smoke_wall_s" not in metrics and isinstance(meta.get("smoke_wall_s"), (int, float)):
            metrics["smoke_wall_s"] = meta["smoke_wall_s"]
        det = meta.get("determinism")
        if "movie_sha256" not in metrics and isinstance(det, dict):
            hashes = det.get("hashes")
            if det.get("deterministic") and isinstance(hashes, list) and hashes and isinstance(hashes[0], str):
                metrics["movie_sha256"] = hashes[0]
    return metrics


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _valid_baseline_metric(key: str, value: Any) -> bool:
    if key == "movie_sha256":
        return isinstance(value, str) and bool(value)
    return _is_number(value)


def _incompatible_baseline(
    current: dict[str, Any],
    *,
    current_tier: str,
    baseline_tier: Any,
    reason: str,
) -> dict[str, Any]:
    """Mark a cross-tier/unidentifiable baseline as unmeasured and non-gating."""
    warning = {
        "kind": "baseline-incompatible",
        "message": reason,
        "current_tier": current_tier,
        "baseline_tier": baseline_tier,
    }
    return {
        "available": True,
        "status": "unmeasured",
        "compatible": False,
        "incompatible": True,
        "ok": None,
        "current_tier": current_tier,
        "baseline_tier": baseline_tier,
        "reason": reason,
        "thresholds": _default_regression_profile(),
        "baseline_metrics": {},
        "current": current,
        "deltas": {},
        "missing_fields": [],
        "invalid_fields": [],
        "warnings": [warning],
        "findings": [],
    }


def _compare_baseline(
    current: dict[str, Any],
    baseline: dict[str, Any],
    *,
    current_tier: str | None = None,
) -> dict[str, Any]:
    """Compare only same-tier measured fields and report missing/invalid fields."""
    profile = _default_regression_profile()
    inferred_tier = current_tier or current.get("tier")
    tier = inferred_tier if isinstance(inferred_tier, str) and inferred_tier else "regression"
    base_metrics = _extract_baseline_metrics(baseline)
    baseline_tier = baseline.get("tier")
    if not isinstance(baseline_tier, str) or not baseline_tier.strip():
        return _incompatible_baseline(
            current,
            current_tier=tier,
            baseline_tier=baseline_tier,
            reason=(
                "baseline report is missing tier metadata; cannot verify workload compatibility"
            ),
        )
    if baseline_tier != tier:
        return _incompatible_baseline(
            current,
            current_tier=tier,
            baseline_tier=baseline_tier,
            reason=(
                f"baseline tier {baseline_tier!r} is incompatible with current tier {tier!r}; "
                "workload metrics were not compared"
            ),
        )

    expected_fields = [
        key for key in ("wall_s", "smoke_wall_s", "movie_sha256", "elapsed_s")
        if current.get(key) is not None
    ]
    missing_fields = [
        key for key in expected_fields if base_metrics.get(key) is None
    ]
    invalid_fields = [
        key for key in expected_fields
        if base_metrics.get(key) is not None
        and not _valid_baseline_metric(key, base_metrics[key])
    ]
    warnings: list[dict[str, Any]] = []
    for key in missing_fields:
        warnings.append({
            "kind": "baseline-field-missing",
            "metric": key,
            "message": f"baseline report has no measured {key}; field not compared",
        })
    for key in invalid_fields:
        warnings.append({
            "kind": "baseline-field-invalid",
            "metric": key,
            "message": f"baseline report has an invalid {key} value; field not compared",
        })

    findings: list[dict[str, Any]] = []
    deltas: dict[str, Any] = {}
    for key in ("wall_s", "elapsed_s", "smoke_wall_s"):
        if (
            _is_number(current.get(key))
            and _is_number(base_metrics.get(key))
        ):
            old = float(base_metrics[key])
            new = float(current[key])
            deltas[key] = {"baseline": old, "current": new, "delta": round(new - old, 4)}
            if old > 0 and new > old * profile["elapsed_ratio_max"] and new - old > profile["max_seconds_increase"]:
                findings.append({
                    "kind": "regression", "metric": key, "baseline": old, "current": new,
                    "message": f"{key} exceeded {profile['elapsed_ratio_max']}x and +{profile['max_seconds_increase']}s",
                })
    if (
        isinstance(current.get("movie_sha256"), str)
        and current.get("movie_sha256")
        and isinstance(base_metrics.get("movie_sha256"), str)
        and base_metrics.get("movie_sha256")
    ):
        deltas["movie_sha256"] = {
            "baseline": base_metrics["movie_sha256"], "current": current["movie_sha256"],
            "match": current["movie_sha256"] == base_metrics["movie_sha256"],
        }
        if profile["sha256_must_match"] and current["movie_sha256"] != base_metrics["movie_sha256"]:
            findings.append({
                "kind": "nondeterministic", "metric": "movie_sha256",
                "message": "movie SHA-256 differs from baseline",
            })
    if not deltas:
        findings.append({
            "kind": "baseline-missing-fields",
            "message": (
                "baseline has no comparable valid wall_s/elapsed_s/smoke_wall_s/"
                "movie_sha256 fields"
            ),
            "missing_fields": missing_fields,
            "invalid_fields": invalid_fields,
        })
    return {
        "available": True,
        "status": "measured" if deltas else "unmeasured",
        "compatible": True,
        "incompatible": False,
        "ok": None if not deltas else not findings,
        "current_tier": tier,
        "baseline_tier": baseline_tier,
        "thresholds": profile,
        "baseline_metrics": base_metrics,
        "current": current,
        "deltas": deltas,
        "missing_fields": missing_fields,
        "invalid_fields": invalid_fields,
        "warnings": warnings,
        "findings": findings,
    }


def regression_layer(
    out: Path,
    baseline_report: Path | None = None,
    manifest: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run two independent synthetic smoke pipelines, compare outputs, bench/baseline."""
    steps: list[dict[str, Any]] = []
    started = time.monotonic()
    steps.append(preflight_step(manifest))
    runs: list[dict[str, Any]] = []
    for index in (1, 2):
        run_dir = out / f"run-{index:02d}"
        if run_dir.exists() and any(run_dir.iterdir()):
            raise FileExistsError(f"regression run directory is not empty: {run_dir}")
        run_dir.mkdir(parents=True, exist_ok=True)
        run_steps, meta = smoke_workflow(
            run_dir, manifest=manifest, include_preflight=False
        )
        for step in run_steps:
            step = dict(step)
            step["name"] = f"run-{index:02d}:{step['name']}"
            steps.append(step)
        movie = Path(meta["movie"]) if meta.get("movie") else None
        runs.append({
            "run": index,
            "wall_s": meta.get("wall_s"),
            "movie": str(movie) if movie else None,
            "movie_sha256": _sha256(movie) if movie and movie.is_file() else None,
            "all_steps_ok": all(s["exit_code"] == 0 for s in run_steps if s.get("required", True)),
            "steps": [s["name"] for s in run_steps],
        })
    hashes = [r["movie_sha256"] for r in runs]
    deterministic = bool(all(hashes)) and hashes[0] == hashes[1]
    determinism = {
        "checked": True,
        "deterministic": deterministic,
        "hashes": hashes,
        "finding": None if deterministic else
        "the current pipeline produced different MP4 hashes across two identical local runs",
    }

    bench = _bench_availability()
    if bench["available"]:
        bench_out = out / "bench"
        bench_cache = out / "bench-cache"
        bench_step = run_step(
            "bench-smoke",
            [
                sys.executable, "-B", "-m", "avs.bench",
                "--tier", "smoke",
                "--jobs", "1",
                "--seed", "0",
                "--out", str(bench_out),
                "--cache", str(bench_cache),
                "--repeat", "1",
            ],
            env=_subprocess_env(),
            timeout=180,
            required=True,
            description="Executed avs.bench smoke run (fails the layer when present and failing)",
        )
        bench_step["output_directory"] = str(bench_out)
        bench_summary: dict[str, Any] | None = None
        bench_report_path = bench_out / "bench_report.json"
        if bench_report_path.is_file():
            try:
                loaded_bench = json.loads(bench_report_path.read_text(encoding="utf-8"))
                if isinstance(loaded_bench, dict):
                    first_run = (loaded_bench.get("runs") or [{}])[0] if isinstance(loaded_bench.get("runs"), list) else {}
                    bench_summary = {
                        "pipeline_consistency": loaded_bench.get("pipeline_consistency"),
                        "contention": loaded_bench.get("contention"),
                        "total_wall_s": first_run.get("total_wall_s") if isinstance(first_run, dict) else None,
                        "rss_peak_mb": first_run.get("rss_peak_mb") if isinstance(first_run, dict) else None,
                        "tmp_disk_peak_mb": first_run.get("tmp_disk_peak_mb") if isinstance(first_run, dict) else None,
                        "output_sha256": first_run.get("output_sha256") if isinstance(first_run, dict) else None,
                        "unmeasured": loaded_bench.get("unmeasured", []),
                    }
            except (OSError, ValueError):
                bench_summary = None
        steps.append(bench_step)
        bench = {
            **bench,
            "status": bench_step["status"],
            "exit_code": bench_step["exit_code"],
            "elapsed_s": bench_step["elapsed_s"],
            "report_path": str(bench_report_path) if bench_report_path.is_file() else None,
            "summary": bench_summary,
            "stdout_summary": bench_step["stdout_summary"],
            "stderr_summary": bench_step["stderr_summary"],
        }
    else:
        reason = bench.get("reason") or "bench module unavailable"
        steps.append({
            "name": "bench-smoke",
            "description": "Optional avs.bench smoke run when avs.bench is available",
            "required": False,
            "argv": [
                sys.executable, "-B", "-m", "avs.bench",
                "--tier", "smoke", "--jobs", "1", "--seed", "0",
            ],
            "command": "python -B -m avs.bench --tier smoke --jobs 1 --seed 0",
            "cwd": str(REPO_ROOT),
            "started_at": _now_iso(),
            "elapsed_s": 0.0,
            "exit_code": None,
            "status": "skipped",
            "stdout_summary": "",
            "stderr_summary": f"bench skipped because the capability is unavailable: {reason}",
        })
        bench["determinism"] = determinism

    baseline: dict[str, Any]
    current = {
        "tier": "regression",
        "wall_s": round(time.monotonic() - started, 4),
        "smoke_wall_s": round(sum(float(r["wall_s"] or 0) for r in runs), 4),
        "movie_sha256": hashes[0] if deterministic else None,
        "deterministic": deterministic,
    }
    if baseline_report is not None:
        try:
            loaded_baseline = json.loads(baseline_report.read_text(encoding="utf-8"))
            if not isinstance(loaded_baseline, dict):
                raise TypeError("baseline report JSON must be an object")
            baseline = _compare_baseline(
                current, loaded_baseline, current_tier="regression"
            )
        except (OSError, ValueError, TypeError) as exc:
            baseline = {"available": False, "status": "error",
                        "message": f"cannot read baseline report: {exc}", "ok": False,
                        "findings": [{"kind": "baseline-error", "message": str(exc)}]}
    else:
        baseline = {
            "available": False,
            "status": "unmeasured",
            "reason": "no --baseline-report supplied",
            "findings": [],
        }
    warnings: list[dict[str, Any]] = []
    if isinstance(baseline, dict):
        warnings.extend(baseline.get("warnings", []))
    unmeasured: list[str] = []
    if not bench.get("available"):
        unmeasured.append("bench")
    if (
        not baseline.get("available")
        or baseline.get("status") == "unmeasured"
    ):
        unmeasured.append("baseline")
    metadata = {
        "wall_s": current["wall_s"],
        "smoke_wall_s": current["smoke_wall_s"],
        "determinism": determinism,
        "bench": bench,
        "baseline": baseline,
        "baseline_report": str(baseline_report) if baseline_report else None,
        "warnings": warnings,
        "unmeasured": unmeasured,
    }
    preflight_steps = [
        step for step in steps
        if step.get("name") == PREFLIGHT_STEP_NAME
    ]
    if preflight_steps:
        preflight = preflight_steps[-1]
        metadata["preflight"] = {
            key: preflight.get(key)
            for key in (
                "status", "exit_code", "elapsed_s", "findings_count", "blocker_count",
                "warning_count", "provenance_assets_checked", "preflight_status",
                "preflight_failure_code", "preflight_error", "metrics",
            )
        }
    metadata["future_workflow_step_mapping"] = [
        "smoke -> Test real video output (local replacement)",
        "regression -> two-run determinism, bench and baseline comparison",
    ]
    return steps, metadata


def _render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Local CI report — {report['tier']}",
        "",
        f"- Schema: `{report['schema_version']}`",
        f"- Repository: `{report['repo_root']}`",
        f"- Started: `{report['started_at']}`",
        f"- Finished: `{report['finished_at']}`",
        f"- Overall: **{'PASS' if report['ok'] else 'FAIL'}**",
        f"- Exit code: `{report['exit_code']}`",
        f"- Wall time: `{report['wall_s']}s`",
        f"- Required steps: `{report['summary']['required_passed']}/{report['summary']['required_total']}` passed",
        f"- Optional skipped: `{report['summary']['optional_skipped']}`",
        "",
        "## Steps",
        "",
        "| Step | Status | Exit | Elapsed (s) | Required | Command |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for step in report["steps"]:
        command = step.get("command", "").replace("|", "\\|").replace("`", "\\`")
        lines.append(
            f"| {step['name']} | {step['status']} | {step['exit_code']} | "
            f"{step['elapsed_s']} | {step.get('required', True)} | `{command}` |"
        )
    if report.get("metadata"):
        lines.extend(["", "## Layer metadata", "", "```json",
                      json.dumps(report["metadata"], ensure_ascii=False, indent=2),
                      "```"])
    preflight_steps = [
        step for step in report["steps"] if step.get("name") == PREFLIGHT_STEP_NAME
    ]
    if preflight_steps:
        lines.extend([
            "",
            "## Preflight",
            "",
            "| Step | Required | Status | Exit | Preflight status | Findings | Blockers | Warnings | Provenance assets | Elapsed (s) |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for step in preflight_steps:
            lines.append(
                f"| {step['name']} | {step.get('required')} | {step.get('status')} | "
                f"{step.get('exit_code')} | {step.get('preflight_status')} | "
                f"{step.get('findings_count')} | {step.get('blocker_count')} | "
                f"{step.get('warning_count')} | {step.get('provenance_assets_checked')} | "
                f"{step.get('elapsed_s')} |"
            )
        for step in preflight_steps:
            if step.get("preflight_error"):
                lines.extend([
                    "",
                    f"Preflight error (`{step['name']}`): `{step['preflight_error']}`",
                ])
            for warning in step.get("warning_messages") or []:
                lines.append(f"- Warning (`{step['name']}`): {warning}")
            for finding in step.get("findings") or []:
                if not isinstance(finding, dict):
                    continue
                code = finding.get("code") or finding.get("rule_id") or "preflight_finding"
                details = []
                if finding.get("severity"):
                    details.append(f"severity={finding['severity']}")
                if finding.get("path"):
                    details.append(f"path={finding['path']}")
                if finding.get("line") is not None:
                    details.append(f"line={finding['line']}")
                suffix = f" ({', '.join(details)})" if details else ""
                lines.append(
                    f"- Finding (`{step['name']}`): `{code}`{suffix}: "
                    f"{finding.get('message', '')}"
                )
    warnings = report.get("warnings") or []
    if warnings:
        lines.extend(["", "## Warnings", ""])
        for warning in warnings:
            if isinstance(warning, dict):
                message = warning.get("message") or json.dumps(
                    warning, ensure_ascii=False, sort_keys=True
                )
            else:
                message = str(warning)
            lines.append(f"- {message}")
    failures = [s for s in report["steps"] if s.get("status") in ("failed", "timed_out")]
    if failures:
        lines.extend(["", "## Failures", ""])
        for step in failures:
            lines.append(f"### {step['name']}")
            lines.append("")
            lines.append(f"Exit code: `{step['exit_code']}`")
            if step.get("stderr_summary"):
                lines.extend(["", "```text", step["stderr_summary"], "```"])
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _run_layer(
    tier: str,
    out: Path,
    baseline_report: Path | None,
    manifest: Path | None = None,
) -> ReportResult:
    if tier == "fast":
        steps, metadata = fast_layer(manifest)
    elif tier == "smoke":
        steps, metadata = smoke_workflow(out / "work", manifest=manifest)
    elif tier == "regression":
        steps, metadata = regression_layer(out, baseline_report, manifest)
    else:
        raise ValueError(f"unknown tier: {tier}")
    return steps, metadata


ReportResult = tuple[list[dict[str, Any]], dict[str, Any]]


def execute_ci(
    tier: str,
    out: Path,
    *,
    baseline_report: Path | None = None,
    provenance_manifest: Path | None = None,
) -> dict[str, Any]:
    if tier not in TIERS:
        raise ValueError(f"invalid tier {tier!r}; choose one of {', '.join(TIERS)}")
    out = out if out.is_absolute() else (Path.cwd() / out)
    validate_out_dir(out)
    if baseline_report is not None and not baseline_report.is_file():
        raise ValueError(f"--baseline-report does not exist or is not a file: {baseline_report}")
    manifest = _preflight_manifest_path(provenance_manifest)
    prepare_out_dir(out)
    started_at = _now_iso()
    start = time.monotonic()
    steps, metadata = _run_layer(tier, out, baseline_report, manifest)
    wall_s = round(time.monotonic() - start, 4)
    required = [s for s in steps if s.get("required", True)]
    required_failed = [s for s in required if s.get("exit_code") != 0]
    preflight_steps = [s for s in steps if s.get("name") == PREFLIGHT_STEP_NAME]
    preflight_required = bool(preflight_steps) and all(
        step.get("required") is True for step in preflight_steps
    )
    preflight_passed = bool(preflight_steps) and all(
        step.get("required") is True
        and step.get("exit_code") == 0
        and step.get("status") == "passed"
        and (step.get("preflight_status", "ok") == "ok")
        for step in preflight_steps
    )
    preflight_blocked = bool(preflight_steps) and not preflight_passed
    baseline = metadata.get("baseline") if isinstance(metadata, dict) else None
    baseline_failed = (
        tier == "regression"
        and isinstance(baseline, dict)
        and baseline.get("ok") is False
        and baseline.get("status") != "unmeasured"
    )
    exit_code = 1 if required_failed or baseline_failed or not preflight_required or preflight_blocked else 0
    warnings: list[Any] = []
    if isinstance(metadata, dict):
        metadata_warnings = metadata.get("warnings")
        if isinstance(metadata_warnings, list):
            warnings.extend(metadata_warnings)
        if isinstance(baseline, dict):
            baseline_warnings = baseline.get("warnings")
            if isinstance(baseline_warnings, list):
                for warning in baseline_warnings:
                    if warning not in warnings:
                        warnings.append(warning)
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "tier": tier,
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "repo_root": str(REPO_ROOT),
        "out": str(out),
        "started_at": started_at,
        "finished_at": _now_iso(),
        "wall_s": wall_s,
        "tool_versions": _tool_versions(),
        "summary": {
            "steps": len(steps),
            "required_total": len(required),
            "required_passed": sum(1 for s in required if s.get("exit_code") == 0),
            "required_failed": len(required_failed),
            "optional_skipped": sum(1 for s in steps if s.get("status") == "skipped"),
            "preflight_required": preflight_required,
            "preflight_passed": preflight_passed,
        },
        "steps": steps,
        "metadata": metadata,
        "unmeasured": metadata.get("unmeasured", []) if isinstance(metadata, dict) else [],
        "warnings": warnings,
        "rerun_flaky": {"supported": False, "attempts": 0,
                        "note": "v1 does not rerun failures; fix or investigate the first failure."},
        "workflow_mapping": {
            "cloud_workflow_modified": False,
            "current_cloud_trigger": "workflow_dispatch",
            "required_gates": [
                PREFLIGHT_STEP_NAME,
                *[s["name"] for s in required if s.get("name") != PREFLIGHT_STEP_NAME],
            ],
            "future_local_mapping": metadata.get("future_workflow_step_mapping", []) if isinstance(metadata, dict) else [],
        },
    }
    report["report_paths"] = {"json": str(out / "ci_report.json"),
                              "markdown": str(out / "ci_report.md")}
    _write_json(out / "ci_report.json", report)
    (out / "ci_report.md").write_text(_render_markdown(report), encoding="utf-8")
    return report


def _fresh_default_out(tier: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return REPO_ROOT / "outputs" / "okr01" / "local_ci" / f"{tier}-{stamp}-{secrets.token_hex(2)}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", required=True, choices=TIERS)
    parser.add_argument("--out", type=Path, default=None,
                        help="fresh empty output directory (no overwrite)")
    parser.add_argument("--jobs", type=int, default=1,
                        help="reserved concurrency control; v1 runs serially (1)")
    parser.add_argument("--baseline-report", type=Path, default=None,
                        help="prior regression/CI JSON for conservative comparison")
    parser.add_argument("--provenance-manifest", type=Path, default=None,
                        help="optional provenance manifest JSON checked by required preflight")
    args = parser.parse_args(argv)
    if args.jobs != 1:
        print("local_ci: --jobs currently supports only 1 (serial execution)", file=sys.stderr)
        return 2
    out = args.out or _fresh_default_out(args.tier)
    if args.baseline_report is not None and not args.baseline_report.is_absolute():
        args.baseline_report = Path.cwd() / args.baseline_report
    manifest = _preflight_manifest_path(args.provenance_manifest)
    try:
        report = execute_ci(
            args.tier, out, baseline_report=args.baseline_report,
            provenance_manifest=manifest,
        )
    except (ValueError, FileExistsError, OSError) as exc:
        print(f"local_ci: error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - report internal errors with exit 2
        print(f"local_ci: internal error: {exc}", file=sys.stderr)
        return 2
    print(f"local_ci: {report['tier']} {'PASS' if report['ok'] else 'FAIL'} "
          f"({report['summary']['required_passed']}/{report['summary']['required_total']} required, "
          f"wall_s={report['wall_s']})")
    print(f"report: {out / 'ci_report.json'}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
