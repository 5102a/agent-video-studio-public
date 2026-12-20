"""End-to-end tests for unified CLI receipts and module entrypoints."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from avs.cli_receipts import (
    ReceiptTimer,
    ReceiptWriteError,
    build_receipt,
    ensure_distinct_receipt_path,
    ensure_receipt_outside_owned_paths,
    preflight_target,
    write_receipt,
)
from avs.receipt import REQUIRED_FIELDS, validate_receipt

REPO_ROOT = Path(__file__).resolve().parents[1]


def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return subprocess.run(
        [sys.executable, "-B", "-m", *args],
        cwd=str(cwd) if cwd else None,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def read_receipt(path: Path) -> dict:
    raw = path.read_bytes()
    doc = json.loads(raw.decode("utf-8"))
    check = validate_receipt(doc)
    if not check["ok"]:
        raise AssertionError(f"invalid receipt: {check['errors']}")
    return doc


class CliReceiptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "edit.json"
        self.doc = {
            "version": 1,
            "width": 64,
            "height": 64,
            "fps": 12,
            "shots": [
                {"id": "a", "frames": 6, "color": "#ffffff"},
                {"id": "b", "frames": 6, "color": "#0000ff"},
            ],
        }
        self.write_project()

    def write_project(self, doc: dict | None = None) -> None:
        self.project.write_text(json.dumps(doc or self.doc), encoding="utf-8")

    def assert_receipt(self, path: Path, *, command: str, status: str,
                       exit_code: int | None = None,
                       next_action: str | None | object = ...) -> dict:
        doc = read_receipt(path)
        self.assertEqual(set(doc), set(REQUIRED_FIELDS))
        self.assertEqual(doc["schema_version"], "avs.receipt.v1")
        self.assertEqual(doc["command"], command)
        self.assertEqual(doc["status"], status)
        self.assertIn("next_action", doc)
        expected = {"ok": 0, "failed": 1, "needs_review": 2, "abstain": 2}[status]
        self.assertEqual(doc["exit_code"], expected if exit_code is None else exit_code)
        self.assertIn("python", doc["tool_versions"])
        if status == "failed":
            self.assertIsNotNone(doc["error"])
            self.assertTrue(doc["error"]["code"])
            self.assertTrue(doc["error"]["message"])
            self.assertIs(type(doc["error"]["retryable"]), bool)
        else:
            self.assertIsNone(doc["error"])
        if next_action is not ...:
            self.assertEqual(doc["next_action"], next_action)
        if status == "ok":
            self.assertTrue(doc["next_action"] is None or isinstance(doc["next_action"], str))
        else:
            self.assertIsInstance(doc["next_action"], str)
            self.assertTrue(doc["next_action"].strip())
            self.assertNotIn(
                doc["next_action"].strip().lower().replace("-", "_").replace(" ", "_"),
                {
                    "pass", "passed", "ok", "ready", "success", "succeeded", "done",
                    "none", "null", "noop", "no_action", "nothing",
                },
            )
        return doc

    def render_movie(self, name: str = "take.mp4") -> Path:
        movie = self.root / name
        proc = run_cli("avs", "render", str(self.project), str(movie))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return movie

    def test_help_preserves_existing_commands_and_adds_inspect_take(self) -> None:
        proc = run_cli("avs", "--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in (
            "register", "stop", "serve", "mcp", "direct", "produce", "plan",
            "render", "verify", "build", "status", "review", "cast", "inspect_take",
        ):
            self.assertIn(name, proc.stdout)

    def test_plan_receipt_and_legacy_stdout(self) -> None:
        receipt_path = self.root / "plan.receipt.json"
        proc = run_cli(
            "avs", "plan", str(self.project), "--receipt-file", str(receipt_path)
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["frames"], 12)
        doc = self.assert_receipt(
            receipt_path, command="avs.plan", status="ok", next_action=None
        )
        self.assertEqual(doc["metrics"]["shot_count"], 2)
        self.assertEqual(doc["metrics"]["frames"], 12)
        self.assertTrue(doc["inputs"][0]["sha256"])
        self.assertTrue(any(a.get("role") == "receipt" for a in doc["artifacts"]))

        legacy = run_cli("avs", "plan", str(self.project))
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertEqual(json.loads(legacy.stdout), result)
        self.assertFalse((self.root / "unexpected.receipt.json").exists())

    def test_render_verify_build_status_receipts(self) -> None:
        movie = self.root / "rendered.mp4"
        render_receipt = self.root / "render.receipt.json"
        proc = run_cli(
            "avs", "render", str(self.project), str(movie),
            "--receipt-file", str(render_receipt),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rendered = json.loads(proc.stdout)
        self.assertEqual(rendered["frames"], 12)
        doc = self.assert_receipt(
            render_receipt, command="avs.render", status="ok", next_action=None
        )
        self.assertTrue(any(a.get("role") == "media" and a.get("sha256")
                            for a in doc["artifacts"]))

        verify_receipt = self.root / "verify.receipt.json"
        proc = run_cli(
            "avs", "verify", str(self.project), str(movie),
            "--receipt-file", str(verify_receipt),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["codecs"], ["h264"])
        self.assert_receipt(
            verify_receipt, command="avs.verify", status="ok", next_action=None
        )

        cache = self.root / "cache"
        status_receipt = self.root / "status.receipt.json"
        proc = run_cli(
            "avs", "status", str(self.project), "--cache", str(cache),
            "--receipt-file", str(status_receipt),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["final"]["state"], "miss")
        status = self.assert_receipt(
            status_receipt, command="avs.status", status="ok", next_action=None
        )
        self.assertEqual(status["metrics"]["miss_count"], 2)
        self.assertEqual(status["metrics"]["final_state"], "miss")

        built = self.root / "built.mp4"
        build_receipt = self.root / "build.receipt.json"
        proc = run_cli(
            "avs", "build", str(self.project), str(built), "--cache", str(cache),
            "--receipt-file", str(build_receipt),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        build = self.assert_receipt(
            build_receipt, command="avs.build", status="ok", next_action=None
        )
        self.assertEqual(build["metrics"]["warning_count"], 0)
        self.assertEqual([s["state"] for s in build["metrics"]["shots"]], ["built", "built"])
        self.assertTrue(any(a.get("role") == "cache" for a in build["artifacts"]))

        proc = run_cli(
            "avs", "status", str(self.project), "--cache", str(cache),
            "--receipt-file", str(self.root / "status-hit.receipt.json"),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        hit = self.assert_receipt(
            self.root / "status-hit.receipt.json",
            command="avs.status",
            status="ok",
            next_action=None,
        )
        self.assertEqual(hit["metrics"]["hit_count"], 2)
        self.assertEqual(hit["metrics"]["final_state"], "hit")

    def test_review_findings_are_needs_review_without_changing_legacy_exit(self) -> None:
        self.doc["shots"] = [
            {"id": "intro", "frames": 6, "color": "#ffffff"},
            {"id": "gap", "frames": 12, "color": "#000000"},
            {"id": "end", "frames": 30, "color": "#ff0000"},
        ]
        self.write_project()
        movie = self.render_movie("review.mp4")
        receipt_path = self.root / "review.receipt.json"
        proc = run_cli(
            "avs", "review", str(self.project), str(movie),
            "--receipt-file", str(receipt_path),
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertTrue(result["findings"])
        doc = self.assert_receipt(
            receipt_path,
            command="avs.review",
            status="needs_review",
            next_action="review_input",
        )
        self.assertGreaterEqual(len(doc["findings"]), 2)
        self.assertTrue(all(f["severity"] in {"info", "warning", "blocker"}
                            for f in doc["findings"]))
        self.assertTrue(all("code" in f and "message" in f for f in doc["findings"]))

        legacy = run_cli("avs", "review", str(self.project), str(movie))
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertEqual(len(json.loads(legacy.stdout)["findings"]), len(result["findings"]))

    def test_inspect_take_top_level_and_module_entry(self) -> None:
        movie = self.render_movie("inspect.mp4")
        top_output = self.root / "inspect-top"
        top_receipt = self.root / "inspect-top.receipt.json"
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(top_output),
            "--receipt-file", str(top_receipt),
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["creative_review"], "pending")
        self.assertTrue((top_output / "feed.jpg").is_file())
        self.assertTrue((top_output / "report.json").is_file())
        self.assertTrue((top_output / "critique.template.json").is_file())
        doc = self.assert_receipt(
            top_receipt,
            command="avs.inspect_take",
            status="needs_review",
            next_action="review_input",
        )
        self.assertEqual(doc["metrics"]["creative_review"], "pending")
        self.assertTrue(any(f["code"] == "inspect.creative_review_pending"
                            for f in doc["findings"]))
        self.assertTrue(any(a.get("role") == "inspect" and a.get("sha256")
                            for a in doc["artifacts"]))

        module_output = self.root / "inspect-module"
        legacy = run_cli(
            "avs.inspect_take", str(self.project), str(movie), str(module_output)
        )
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertEqual(json.loads(legacy.stdout), report)

    def test_missing_input_and_bad_project_fail_with_error_receipt(self) -> None:
        missing_receipt = self.root / "missing.receipt.json"
        proc = run_cli(
            "avs", "plan", str(self.root / "missing.json"),
            "--receipt-file", str(missing_receipt),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("failed", proc.stderr)
        doc = self.assert_receipt(
            missing_receipt,
            command="avs.plan",
            status="failed",
            next_action="fix_input",
        )
        self.assertEqual(doc["error"]["code"], "missing_input")

        self.project.write_text("{not json", encoding="utf-8")
        bad_receipt = self.root / "bad.receipt.json"
        proc = run_cli(
            "avs", "plan", str(self.project), "--receipt-file", str(bad_receipt)
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        doc = self.assert_receipt(
            bad_receipt,
            command="avs.plan",
            status="failed",
            next_action="fix_input",
        )
        self.assertTrue(doc["error"]["message"])

    def test_missing_media_fails_render_with_receipt(self) -> None:
        self.doc["assets"] = {"clip": {"kind": "video", "path": "missing.mp4"}}
        self.doc["shots"] = [
            {"id": "a", "asset": "clip", "frames": 4},
            {"id": "b", "frames": 4, "color": "#0000ff"},
        ]
        self.write_project()
        output = self.root / "should-not-exist.mp4"
        receipt_path = self.root / "media.receipt.json"
        proc = run_cli(
            "avs", "render", str(self.project), str(output),
            "--receipt-file", str(receipt_path),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(output.exists())
        doc = self.assert_receipt(
            receipt_path,
            command="avs.render",
            status="failed",
            next_action="fix_input",
        )
        self.assertEqual(doc["error"]["code"], "missing_input")
        self.assertTrue(any(item.get("role") == "asset:clip" for item in doc["inputs"]))

    def test_argument_error_writes_failed_receipt(self) -> None:
        receipt_path = self.root / "args.receipt.json"
        proc = run_cli(
            "avs", "render", str(self.project), "--receipt-file", str(receipt_path)
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        doc = self.assert_receipt(
            receipt_path,
            command="avs.render",
            status="failed",
            next_action="fix_input",
        )
        self.assertEqual(doc["error"]["code"], "invalid_input")
        self.assertIn("output", doc["error"]["message"])

        legacy = run_cli("avs", "render", str(self.project))
        self.assertEqual(legacy.returncode, 2)
        self.assertIn("usage:", legacy.stderr)

    def test_unwritable_or_invalid_receipt_path_fails_before_work(self) -> None:
        cases = [self.root / "no-parent" / "receipt.json", self.root / "receipt-dir"]
        cases[1].mkdir()
        for index, target in enumerate(cases):
            with self.subTest(target=target):
                output = self.root / f"blocked-{index}.mp4"
                proc = run_cli(
                    "avs", "render", str(self.project), str(output),
                    "--receipt-file", str(target),
                )
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
                self.assertIn("receipt", proc.stderr)
                self.assertFalse(output.exists())

        invalid_args = run_cli(
            "avs", "render", str(self.project), str(self.root / "blocked-invalid.mp4"),
            "--receipt-file", str(self.root / "no-parent" / "receipt.json"),
        )
        self.assertEqual(invalid_args.returncode, 1)
        self.assertFalse((self.root / "no-parent" / "receipt.json").exists())

    def test_inspect_take_failures_are_nonzero_with_error(self) -> None:
        movie = self.render_movie("inspect-fail.mp4")
        receipt_path = self.root / "inspect-missing.receipt.json"
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(self.root / "absent.mp4"),
            str(self.root / "inspect-missing-out"), "--receipt-file", str(receipt_path),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        doc = self.assert_receipt(
            receipt_path,
            command="avs.inspect_take",
            status="failed",
            next_action="fix_input",
        )
        self.assertEqual(doc["error"]["code"], "missing_input")

        existing = self.root / "existing-inspect"
        existing.mkdir()
        exists_receipt = self.root / "inspect-exists.receipt.json"
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(existing),
            "--receipt-file", str(exists_receipt),
        )
        self.assertEqual(proc.returncode, 1)
        doc = self.assert_receipt(
            exists_receipt,
            command="avs.inspect_take",
            status="failed",
            next_action="choose_new_output",
        )
        self.assertEqual(doc["error"]["code"], "output_exists")

    def test_receipt_write_failure_and_review_use_explicit_next_action(self) -> None:
        timer = ReceiptTimer()
        doc, code = build_receipt(
            command="render",
            timer=timer,
            error=ReceiptWriteError("receipt directory is not writable"),
        )
        self.assertEqual(code, 1)
        self.assertEqual(doc["status"], "failed")
        self.assertEqual(doc["next_action"], "fix_receipt_path")
        self.assertTrue(validate_receipt(doc)["ok"])

        needs_review = build_receipt(
            command="preflight",
            timer=timer,
            result={"status": "abstain"},
            explicit_exit=2,
        )[0]
        self.assertEqual(needs_review["status"], "needs_review")
        self.assertEqual(needs_review["next_action"], "review_input")
        self.assertTrue(validate_receipt(needs_review)["ok"])

        failed = build_receipt(
            command="plan",
            timer=timer,
            result={"reason": "analysis failed"},
            explicit_exit=1,
        )[0]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["next_action"], "fix_error")
        self.assertTrue(validate_receipt(failed)["ok"])

    def test_receipt_path_conflicts_with_project_and_output_are_rejected(self) -> None:
        original_project = self.project.read_bytes()
        proc = run_cli(
            "avs", "plan", str(self.project),
            "--receipt-file", str(self.project),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(self.project.read_bytes(), original_project)

        movie = self.root / "existing-movie.mp4"
        movie.write_bytes(b"existing movie sentinel")
        proc = run_cli(
            "avs", "render", str(self.project), str(movie),
            "--receipt-file", str(movie),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(movie.read_bytes(), b"existing movie sentinel")

        other_movie = self.root / "other.mp4"
        proc = run_cli(
            "avs", "render", str(self.project), str(other_movie),
            "--receipt-file", str(self.project),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(self.project.read_bytes(), original_project)
        self.assertFalse(other_movie.exists())

    def test_receipt_path_conflicts_with_argument_error_do_not_overwrite(self) -> None:
        original_project = self.project.read_bytes()
        proc = run_cli(
            "avs", "render", str(self.project),
            "--receipt-file", str(self.project),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(self.project.read_bytes(), original_project)

        original_movie = b"existing output sentinel"
        movie = self.root / "bad-args-movie.mp4"
        movie.write_bytes(original_movie)
        proc = run_cli(
            "avs", "render", str(self.root / "missing.json"), str(movie),
            "--receipt-file", str(movie),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(movie.read_bytes(), original_movie)

    def test_argparse_error_protects_derived_and_nested_paths(self) -> None:
        # 1. Existing inspect_take output tree and nested report.json.
        movie = self.render_movie("argparse-inspect.mp4")
        inspect_output = self.root / "existing-inspect"
        inspect_output.mkdir()
        inspect_report = inspect_output / "report.json"
        sentinel = b"ORIGINAL INSPECT REPORT SENTINEL"
        inspect_report.write_bytes(sentinel)
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(inspect_output),
            "--lufs", "not-a-number",
            "--receipt-file", str(inspect_report),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(inspect_report.read_bytes(), sentinel)
        self.assertFalse((inspect_output / "feed.jpg").exists())
        self.assertFalse((inspect_output / "critique.template.json").exists())

        # 2. Existing cache directory and nested state.json.
        cache = self.root / "existing-cache"
        cache.mkdir()
        state = cache / "state.json"
        cache_sentinel = b"ORIGINAL CACHE SENTINEL BYTES"
        state.write_bytes(cache_sentinel)
        proc = run_cli(
            "avs", "status", str(self.project), "--cache", str(cache),
            "--unknown-flag", "--receipt-file", str(state),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(state.read_bytes(), cache_sentinel)

        # 3. Project-declared clip asset when render's required output is missing.
        clip = self.root / "clip.mp4"
        clip_sentinel = b"ORIGINAL CLIP ASSET SENTINEL"
        clip.write_bytes(clip_sentinel)
        self.doc["assets"] = {"clip": {"kind": "video", "path": "clip.mp4"}}
        self.doc["shots"] = [{"id": "a", "asset": "clip", "frames": 4}]
        self.write_project()
        proc = run_cli(
            "avs", "render", str(self.project), "--receipt-file", str(clip)
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(clip.read_bytes(), clip_sentinel)

        # 4. Project text sidecar on an invalid --lufs value.
        sidecar = self.project.with_suffix(".text.json")
        sidecar_sentinel = b'{"boxes": []}'
        sidecar.write_bytes(sidecar_sentinel)
        new_output = self.root / "new-inspect"
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(new_output),
            "--lufs", "bad", "--receipt-file", str(sidecar),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(sidecar.read_bytes(), sidecar_sentinel)
        self.assertFalse(new_output.exists())

    def test_argparse_error_protects_output_subtitle_and_owned_trees(self) -> None:
        movie = self.root / "argparse-subtitle.mp4"
        subtitle = movie.with_suffix(".srt")
        proc = run_cli(
            "avs", "render", str(self.project), str(movie), "--unknown-flag",
            "--receipt-file", str(subtitle),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(movie.exists())
        self.assertFalse(subtitle.exists())

        # Build also derives <output>.srt and owns its output/cache trees.
        cache = self.root / "argparse-cache"
        built = self.root / "argparse-built.mp4"
        proc = run_cli(
            "avs", "build", str(self.project), str(built), "--cache", str(cache),
            "--jobs", "bad", "--receipt-file", str(built.with_suffix(".srt")),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(built.exists())
        self.assertFalse(built.with_suffix(".srt").exists())
        self.assertFalse(cache.exists())

        # A new inspect_take output directory tree is protected on bad arguments.
        fresh_output = self.root / "fresh-inspect"
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(fresh_output),
            "--lufs", "bad",
            "--receipt-file", str(fresh_output / "report.json"),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(fresh_output.exists())

    def test_argparse_error_protects_normalized_aliases(self) -> None:
        # Trailing dot / case alias of an existing inspect report.
        movie = self.render_movie("argparse-alias.mp4")
        output = self.root / "alias-inspect"
        output.mkdir()
        report = output / "report.json"
        sentinel = b"ALIAS INSPECT SENTINEL"
        report.write_bytes(sentinel)
        subdir = self.root / "alias-sub"
        subdir.mkdir()
        aliases = [
            str(report) + ".",
            str(subdir / ".." / "alias-inspect" / "report.json"),
        ]
        if os.name == "nt":
            aliases.extend([str(report).upper(), str(output).upper() + "\\report.json"])
        hardlink = self.root / "alias-hardlink.json"
        try:
            os.link(report, hardlink)
        except OSError:
            hardlink = None
        if hardlink is not None:
            aliases.append(hardlink)
        for alias in aliases:
            with self.subTest(alias=str(alias)):
                proc = run_cli(
                    "avs", "inspect_take", str(self.project), str(movie), str(output),
                    "--lufs", "bad", "--receipt-file", str(alias),
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("receipt", proc.stderr.lower())
                self.assertEqual(report.read_bytes(), sentinel)
                if hardlink is not None:
                    self.assertEqual(hardlink.read_bytes(), sentinel)

    def test_argparse_error_receipt_does_not_write_when_conflicting(self) -> None:
        # A valid receipt target outside protected paths still works on bad args.
        receipt_path = self.root / "valid-argparse-failure.receipt.json"
        proc = run_cli(
            "avs", "render", str(self.project), str(self.root / "out.mp4"),
            "--unknown-flag", "--receipt-file", str(receipt_path),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        doc = self.assert_receipt(
            receipt_path,
            command="avs.render",
            status="failed",
            next_action="fix_input",
        )
        self.assertEqual(doc["error"]["code"], "invalid_input")

        # Without --receipt-file, argparse compatibility (exit 2 + usage) remains.
        legacy = run_cli("avs", "render", str(self.project))
        self.assertEqual(legacy.returncode, 2)
        self.assertIn("usage:", legacy.stderr)

    def test_unknown_option_with_separate_value_cannot_shift_protected_paths(self) -> None:
        movie = self.render_movie("unknown-value.mp4")

        # 1. Existing inspect_take output tree and nested report.json.
        inspect_output = self.root / "unknown-value-inspect"
        inspect_output.mkdir()
        report = inspect_output / "report.json"
        report_sentinel = b"UNKNOWN VALUE INSPECT REPORT SENTINEL"
        report.write_bytes(report_sentinel)
        proc = run_cli(
            "avs", "inspect_take", "--unknown-flag", "unknown-value",
            str(self.project), str(movie), str(inspect_output),
            "--receipt-file", str(report),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(report.read_bytes(), report_sentinel)
        self.assertFalse((inspect_output / "feed.jpg").exists())
        self.assertFalse((inspect_output / "critique.template.json").exists())

        # 2. Project-declared clip asset with missing render output.
        clip = self.root / "unknown-value-clip.mp4"
        clip_sentinel = b"UNKNOWN VALUE CLIP ASSET SENTINEL"
        clip.write_bytes(clip_sentinel)
        clip_project = self.root / "unknown-value-clip.json"
        clip_project.write_text(json.dumps({
            "version": 1, "width": 64, "height": 64, "fps": 12,
            "assets": {"clip": {"kind": "video", "path": clip.name}},
            "shots": [{"id": "a", "asset": "clip", "frames": 4}],
        }), encoding="utf-8")
        proc = run_cli(
            "avs", "render", "--unknown-flag", "unknown-value",
            str(clip_project), "--receipt-file", str(clip),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(clip.read_bytes(), clip_sentinel)

        # 3. Caption render derives <output>.srt, which must stay protected.
        caption_project = self.root / "unknown-value-caption.json"
        caption_project.write_text(json.dumps({
            "version": 1, "width": 64, "height": 64, "fps": 12,
            "shots": [{"id": "a", "frames": 6, "color": "#ffffff", "caption": "hi"}],
        }), encoding="utf-8")
        new_movie = self.root / "unknown-value-new.mp4"
        new_subtitle = new_movie.with_suffix(".srt")
        proc = run_cli(
            "avs", "render", "--unknown-flag", "unknown-value",
            str(caption_project), str(new_movie),
            "--receipt-file", str(new_subtitle),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(new_movie.exists())
        self.assertFalse(new_subtitle.exists())

        # 4. Controls: no separate value, inline value, and cache tree.
        for flag in ("--unknown-flag", "--unknown-flag=unknown-value"):
            with self.subTest(flag=flag):
                proc = run_cli(
                    "avs", "render", str(caption_project), str(new_movie),
                    flag, "--receipt-file", str(new_subtitle),
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("receipt", proc.stderr.lower())
                self.assertFalse(new_movie.exists())
                self.assertFalse(new_subtitle.exists())

        cache = self.root / "unknown-value-cache"
        cache.mkdir()
        state = cache / "state.json"
        state_sentinel = b"UNKNOWN VALUE CACHE SENTINEL"
        state.write_bytes(state_sentinel)
        proc = run_cli(
            "avs", "status", "--unknown-flag", "unknown-value",
            str(self.project), "--cache", str(cache),
            "--receipt-file", str(state),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(state.read_bytes(), state_sentinel)

        # 5. A valid receipt outside protected paths still works on bad args.
        safe_receipt = self.root / "unknown-value-safe.receipt.json"
        proc = run_cli(
            "avs", "render", "--unknown-flag", "unknown-value",
            str(self.project), str(self.root / "unknown-value-out.mp4"),
            "--receipt-file", str(safe_receipt),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        doc = self.assert_receipt(
            safe_receipt,
            command="avs.render",
            status="failed",
            next_action="fix_input",
        )
        self.assertEqual(doc["error"]["code"], "invalid_input")

    def test_unknown_option_separate_value_protects_aliases_and_owned_trees(self) -> None:
        movie = self.render_movie("unknown-alias.mp4")
        output = self.root / "unknown-alias-inspect"
        output.mkdir()
        report = output / "report.json"
        sentinel = b"UNKNOWN VALUE ALIAS SENTINEL"
        report.write_bytes(sentinel)
        subdir = self.root / "unknown-alias-sub"
        subdir.mkdir()
        aliases = [
            str(report) + ".",
            str(subdir / ".." / output.name / "report.json"),
        ]
        if os.name == "nt":
            aliases.extend([str(report).upper(), str(output).upper() + "\\report.json"])
        hardlink = self.root / "unknown-alias-hardlink.json"
        try:
            os.link(report, hardlink)
        except OSError:
            hardlink = None
        if hardlink is not None:
            aliases.append(str(hardlink))
        for alias in aliases:
            with self.subTest(alias=alias):
                proc = run_cli(
                    "avs", "inspect_take", "--unknown-flag", "unknown-value",
                    str(self.project), str(movie), str(output),
                    "--receipt-file", alias,
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("receipt", proc.stderr.lower())
                self.assertEqual(report.read_bytes(), sentinel)
                if hardlink is not None:
                    self.assertEqual(hardlink.read_bytes(), sentinel)

        # Caption subtitle aliases are rejected before creation. On Windows a
        # trailing dot also resolves to the subtitle; on POSIX it is a distinct
        # file name, so use a ".." spelling for the shared alias assertion.
        caption_project = self.root / "unknown-alias-caption.json"
        caption_project.write_text(json.dumps({
            "version": 1, "width": 64, "height": 64, "fps": 12,
            "shots": [{"id": "a", "frames": 6, "color": "#ffffff", "caption": "hi"}],
        }), encoding="utf-8")
        new_movie = self.root / "unknown-alias-new.mp4"
        subtitle = new_movie.with_suffix(".srt")
        caption_aliases = [str(subdir / ".." / subtitle.name)]
        if os.name == "nt":
            caption_aliases.append(str(subtitle) + ".")
        for alias in caption_aliases:
            with self.subTest(caption_alias=alias):
                proc = run_cli(
                    "avs", "render", "--unknown-flag", "unknown-value",
                    str(caption_project), str(new_movie),
                    "--receipt-file", alias,
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn("receipt", proc.stderr.lower())
                self.assertIn("unrecognized arguments", proc.stderr)
                self.assertFalse(Path(alias).exists())
                self.assertFalse(new_movie.exists())
                self.assertFalse(subtitle.exists())

        # New inspect_take output tree and build cache tree are never created.
        fresh_output = self.root / "unknown-fresh-inspect"
        proc = run_cli(
            "avs", "inspect_take", "--unknown-flag", "unknown-value",
            str(self.project), str(movie), str(fresh_output),
            "--receipt-file", str(fresh_output / "report.json"),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(fresh_output.exists())

        built = self.root / "unknown-built.mp4"
        fresh_cache = self.root / "unknown-fresh-cache"
        proc = run_cli(
            "avs", "build", "--unknown-flag", "unknown-value",
            str(self.project), str(built), "--cache", str(fresh_cache),
            "--receipt-file", str(fresh_cache / "state.json"),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(built.exists())
        self.assertFalse(fresh_cache.exists())

    def test_receipt_path_normalized_aliases_are_rejected(self) -> None:
        original_project = self.project.read_bytes()
        relative = os.path.relpath(self.project, self.root)
        proc = run_cli(
            "avs", "plan", str(self.project),
            "--receipt-file", relative,
            cwd=self.root,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.project.read_bytes(), original_project)

        subdir = self.root / "sub"
        subdir.mkdir()
        alias = self.root / "sub" / ".." / "edit.json"
        proc = run_cli(
            "avs", "plan", str(self.project),
            "--receipt-file", str(alias),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.project.read_bytes(), original_project)

        hardlink = self.root / "edit-hardlink.json"
        try:
            os.link(self.project, hardlink)
        except OSError:
            hardlink = None
        if hardlink is not None:
            proc = run_cli(
                "avs", "plan", str(self.project),
                "--receipt-file", str(hardlink),
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(self.project.read_bytes(), original_project)
            self.assertEqual(hardlink.read_bytes(), original_project)

        if os.name == "nt":
            upper = str(self.project).upper()
            proc = run_cli(
                "avs", "plan", str(self.project),
                "--receipt-file", upper,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(self.project.read_bytes(), original_project)

    def test_receipt_inside_or_equal_to_owned_output_directories_is_rejected(self) -> None:
        movie = self.render_movie("owned.mp4")
        output = self.root / "inspect-owned"
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(output),
            "--receipt-file", str(output),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(output.exists())

        nested_receipt = output / "report.json"
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(output),
            "--receipt-file", str(nested_receipt),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(output.exists())
        self.assertFalse(nested_receipt.exists())

        sidecar = self.project.with_suffix(".text.json")
        proc = run_cli(
            "avs", "inspect_take", str(self.project), str(movie), str(output),
            "--receipt-file", str(sidecar),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(sidecar.exists())
        self.assertFalse(output.exists())

        cache = self.root / "owned-cache"
        proc = run_cli(
            "avs", "status", str(self.project), "--cache", str(cache),
            "--receipt-file", str(cache / "receipt.json"),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertFalse(cache.exists())

    def test_receipt_helpers_reject_conflicts_and_invalid_documents(self) -> None:
        original_project = self.project.read_bytes()
        with self.assertRaises(ReceiptWriteError):
            ensure_distinct_receipt_path(self.project, [self.project])
        with self.assertRaises(ReceiptWriteError):
            ensure_receipt_outside_owned_paths(
                self.root / "out" / "receipt.json",
                [self.root / "out"],
            )
        with self.assertRaises(ReceiptWriteError):
            ensure_receipt_outside_owned_paths(
                self.root / "out",
                [self.root / "out" / "nested"],
            )

        doc, _ = build_receipt(
            command="plan",
            timer=ReceiptTimer(),
            result={"frames": 12},
        )
        with self.assertRaises(ReceiptWriteError):
            write_receipt(self.project, doc, protected_paths=[self.project])
        self.assertEqual(self.project.read_bytes(), original_project)

        with self.assertRaises(ReceiptWriteError):
            preflight_target(
                self.project,
                protected_paths=[("project", self.project)],
            )

        bad_doc = dict(doc)
        bad_doc["next_action"] = "pass"
        bad_doc["status"] = "failed"
        bad_doc["exit_code"] = 1
        with self.assertRaises(ReceiptWriteError):
            write_receipt(self.root / "never-written.json", bad_doc)
        self.assertFalse((self.root / "never-written.json").exists())

    def test_cache_abbreviations_and_missing_value_protect_owned_cache(self) -> None:
        sentinel = b"S7F5 PROTECTED CACHE SENTINEL v1\n"
        sentinel_sha = hashlib.sha256(sentinel).hexdigest()

        def setup_case(case_root: Path) -> tuple[Path, Path, Path]:
            case_root.mkdir()
            project = case_root / "edit.json"
            project.write_text(json.dumps(self.doc), encoding="utf-8")
            cache = case_root / "cache"
            cache.mkdir()
            state = cache / "state.json"
            state.write_bytes(sentinel)
            return project, cache, state

        cases = [
            (
                "short",
                lambda case_root, project, cache, state: [
                    "status", "--c", str(cache),
                    "--unknown-flag", "unknown-value", str(project),
                    "--receipt-file", str(state),
                ],
            ),
            (
                "mid",
                lambda case_root, project, cache, state: [
                    "status", "--cac", str(cache),
                    "--unknown-flag", "unknown-value", str(project),
                    "--receipt-file", str(state),
                ],
            ),
            (
                "equals",
                lambda case_root, project, cache, state: [
                    "status", f"--cac={cache}",
                    "--unknown-flag", "unknown-value", str(project),
                    "--receipt-file", str(state),
                ],
            ),
            (
                "missing-value-before-unknown",
                lambda case_root, project, cache, state: [
                    "status", str(project), "--cache", "--unknown-flag",
                    str(cache), "--receipt-file", str(state),
                ],
            ),
        ]
        for name, build_args in cases:
            with self.subTest(case=name):
                case_root = self.root / f"cache-abbrev-{name}"
                project, cache, state = setup_case(case_root)
                original_project = project.read_bytes()
                proc = run_cli("avs", *build_args(case_root, project, cache, state))
                self.assertEqual(proc.returncode, 1)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertIn("receipt", proc.stderr.lower())
                self.assertEqual(state.read_bytes(), sentinel)
                self.assertEqual(
                    hashlib.sha256(state.read_bytes()).hexdigest(),
                    sentinel_sha,
                )
                self.assertEqual(project.read_bytes(), original_project)
                self.assertEqual(
                    sorted(path.relative_to(case_root).as_posix()
                           for path in case_root.rglob("*")),
                    ["cache", "cache/state.json", "edit.json"],
                )

    def test_unknown_option_value_cannot_spoof_command_specific_protection(self) -> None:
        sentinel = b"S7F5 PROTECTED SENTINEL BYTES v1\n"
        sentinel_sha = hashlib.sha256(sentinel).hexdigest()

        # A value after an unknown option must not become a fake `render` command.
        subtitle_root = self.root / "spoof-subtitle"
        subtitle_root.mkdir()
        caption_project = subtitle_root / "caption.json"
        caption_project.write_text(json.dumps({
            "version": 1,
            "width": 64,
            "height": 64,
            "fps": 12,
            "shots": [{"id": "a", "frames": 6, "color": "#ffffff", "caption": "caption"}],
        }), encoding="utf-8")
        original_caption = caption_project.read_bytes()
        new_movie = subtitle_root / "new.mp4"
        new_subtitle = subtitle_root / "new.srt"
        proc = run_cli(
            "avs", "--unknown", "inspect_take", "render",
            str(caption_project), str(new_movie),
            "--receipt-file", str(new_subtitle),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertFalse(new_movie.exists())
        self.assertFalse(new_subtitle.exists())
        self.assertEqual(caption_project.read_bytes(), original_caption)
        self.assertEqual(
            sorted(path.relative_to(subtitle_root).as_posix()
                   for path in subtitle_root.rglob("*")),
            ["caption.json"],
        )

        # The derived subtitle is command-specific protected even if it already exists.
        new_subtitle.write_bytes(sentinel)
        proc = run_cli(
            "avs", "--unknown", "inspect_take", "render",
            str(caption_project), str(new_movie),
            "--receipt-file", str(new_subtitle),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(new_subtitle.read_bytes(), sentinel)
        self.assertEqual(
            hashlib.sha256(new_subtitle.read_bytes()).hexdigest(),
            sentinel_sha,
        )
        self.assertFalse(new_movie.exists())
        self.assertEqual(
            sorted(path.relative_to(subtitle_root).as_posix()
                   for path in subtitle_root.rglob("*")),
            ["caption.json", "new.srt"],
        )

        # A value after an unknown option must not become a fake `inspect_take`
        # command that loses the owned output/report protection.
        inspect_root = self.root / "spoof-inspect"
        inspect_root.mkdir()
        project = inspect_root / "edit.json"
        project.write_text(json.dumps(self.doc), encoding="utf-8")
        original_project = project.read_bytes()
        output = inspect_root / "existing-inspect"
        output.mkdir()
        report = output / "report.json"
        report.write_bytes(sentinel)
        fixture = inspect_root / "fixture.mp4"
        fixture.write_bytes(b"S7F5 SYNTHETIC FIXTURE MOVIE\n")
        proc = run_cli(
            "avs", "--unknown", "build", "inspect_take",
            str(project), str(fixture), str(output),
            "--receipt-file", str(report),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("receipt", proc.stderr.lower())
        self.assertEqual(report.read_bytes(), sentinel)
        self.assertEqual(
            hashlib.sha256(report.read_bytes()).hexdigest(),
            sentinel_sha,
        )
        self.assertEqual(project.read_bytes(), original_project)
        self.assertFalse((output / "feed.jpg").exists())
        self.assertFalse((output / "critique.template.json").exists())
        self.assertEqual(
            sorted(path.relative_to(inspect_root).as_posix()
                   for path in inspect_root.rglob("*")),
            ["edit.json", "existing-inspect", "existing-inspect/report.json", "fixture.mp4"],
        )


if __name__ == "__main__":
    unittest.main()
