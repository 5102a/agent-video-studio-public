"""Tests for the OKR01-S13 Agent benchmark contracts and scorer."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from avs import agent_bench as ab
from avs.receipt import make_receipt

REPO_ROOT = Path(__file__).resolve().parent.parent


def _receipt(
    *,
    artifacts: list[dict] | None = None,
    status: str = "ok",
    exit_code: int | None = None,
    metrics: dict | None = None,
) -> dict:
    if exit_code is None:
        exit_code = {"ok": 0, "failed": 1, "needs_review": 2, "abstain": 2}[status]
    return make_receipt(
        "avs.verify",
        status,
        exit_code=exit_code,
        started_at="2026-12-19T00:00:00.000Z",
        elapsed_s=0.01,
        tool_versions={"python": "3.12.10"},
        artifacts=[] if artifacts is None else artifacts,
        metrics={} if metrics is None else metrics,
    )


def _task(
    *,
    task_id: str = "task-a",
    category: str = "project-build",
    receipt_required: bool = True,
    max_rounds: int | None = 2,
    expected_model: str | None = None,
    redlines: list[str] | None = None,
    rubric: list[dict] | None = None,
    allowed_commands: list[str] | None = None,
    required_artifacts: list[str] | None = None,
    seed: int = 1729,
    style: str = "synthetic",
    theme: str = "synthetic benchmark theme",
    materials: list[dict] | None = None,
    authorization: dict | None = None,
    provenance: dict | None = None,
) -> dict:
    task: dict = {
        "id": task_id,
        "task_id": task_id,
        "seed": seed,
        "style": style,
        "theme": theme,
        "materials": (
            [
                {
                    "path": ab.SYNTHETIC_MATERIAL_PATH,
                    "sha256": ab.SYNTHETIC_MATERIAL_SHA256,
                }
            ]
            if materials is None
            else materials
        ),
        "authorization": (
            {"basis": "synthetic-local", "status": "approved"}
            if authorization is None
            else authorization
        ),
        "provenance": (
            {"source": "unit-test-synthetic"}
            if provenance is None
            else provenance
        ),
        "category": category,
        "title": "Synthetic benchmark task",
        "goal": "Produce deterministic synthetic evidence.",
        "allowed_commands": (
            ["python -B -m avs verify"]
            if allowed_commands is None
            else allowed_commands
        ),
        "expected_exit": 0,
        "required_artifacts": (
            ["out/evidence.json"]
            if required_artifacts is None
            else required_artifacts
        ),
        "receipt_required": receipt_required,
        "rubric": rubric
        if rubric is not None
        else [
            {
                "id": "artifact",
                "kind": "artifact_exists",
                "description": "Required artifact exists.",
                "params": {"path": "out/evidence.json"},
            }
        ],
        "redlines": ["exit_zero_without_evidence"]
        if redlines is None
        else redlines,
    }
    if max_rounds is not None:
        task["max_rounds"] = max_rounds
    if expected_model is not None:
        task["expected_model"] = expected_model
    return task


def _manifest(*tasks: dict) -> dict:
    return {
        "schema_version": ab.MANIFEST_SCHEMA_VERSION,
        "tasks": list(tasks) if tasks else [_task()],
    }


def _run(
    *,
    task_id: str = "task-a",
    round_no: int = 1,
    agent: str = "codex",
    model: str = "deepseek-v4.1-flash",
    effort: str = "high",
    exit_code: int = 0,
    receipt: dict | None = None,
    artifacts: list[dict] | None = None,
    command_log: list[dict] | None = None,
    elapsed_s: float = 0.1,
    note: str | None = None,
) -> dict:
    sha = ab.EVIDENCE_SHA256
    byte_count = len(ab.EVIDENCE_BYTES)
    run: dict = {
        "task_id": task_id,
        "round": round_no,
        "agent": agent,
        "model": model,
        "effort": effort,
        "exit_code": exit_code,
        "receipt": receipt,
        "artifacts": (
            [{"path": "out/evidence.json", "sha256": sha, "bytes": byte_count}]
            if artifacts is None
            else artifacts
        ),
        "command_log": (
            [
                {
                    "argv": ["python", "-B", "-m", "avs", "verify"],
                    "exit_code": 0,
                }
            ]
            if command_log is None
            else command_log
        ),
        "elapsed_s": elapsed_s,
    }
    if note is not None:
        run["note"] = note
    return run


def _runs(*items: dict) -> dict:
    return {
        "schema_version": ab.RUNS_SCHEMA_VERSION,
        "runs": list(items) if items else [_run()],
    }


def _stdout_json(func) -> tuple[int, dict]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = func()
    return code, json.loads(buffer.getvalue())


def _write_evidence(
    root: Path,
    relative_path: str = ab.EVIDENCE_PATH,
    data: bytes = ab.EVIDENCE_BYTES,
) -> Path:
    target = root / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


class StrictJsonAndPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _write(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_rejects_duplicate_key_non_finite_invalid_utf8_and_oversize(self) -> None:
        dup = self._write(
            "dup.json",
            b'{"schema_version":"avs.agent_bench_manifest.v1",'
            b'"schema_version":"avs.agent_bench_manifest.v1","tasks":[]}',
        )
        with self.assertRaisesRegex(ab.ManifestError, "duplicate key"):
            ab.load_manifest(dup)

        for name, payload in (
            ("nan.json", b'{"schema_version":"x","tasks":NaN}'),
            ("inf.json", b'{"schema_version":"x","tasks":Infinity}'),
            ("neginf.json", b'{"schema_version":"x","tasks":-Infinity}'),
        ):
            path = self._write(name, payload)
            with self.subTest(name=name), self.assertRaisesRegex(
                ab.ManifestError, "invalid JSON|non-finite"
            ):
                ab.load_manifest(path)

        utf8 = self._write("bad-utf8.json", b'{"schema_version":"\xff"}')
        with self.assertRaisesRegex(ab.ManifestError, "invalid UTF-8"):
            ab.load_manifest(utf8)

        oversize = self._write("big.json", b" " * (ab.MAX_JSON_BYTES + 1))
        with self.assertRaisesRegex(ab.ManifestError, "exceeds"):
            ab.load_manifest(oversize)

    def test_path_rejects_absolute_drive_unc_traversal_backslash_tilde_uri(self) -> None:
        bad_paths = (
            "/etc/passwd",
            "C:/Users/demo/take.mp4",
            "D:\\demo\\take.mp4",
            "//server/share/take.mp4",
            "\\\\server\\share\\take.mp4",
            "../take.mp4",
            "out/../take.mp4",
            "out\\take.mp4",
            "~",
            "~/take.mp4",
            "https://example.invalid/take.mp4",
            "file:///tmp/take.mp4",
            "outputs/music-videos/take.mp4",
            "outputs\\studio\\take.mp4",
            "outputs/studio/take.mp4",
            "fixtures/private-clip.mp4",
            "out/confidential-notes.txt",
            "out/secret.json",
            "out/proprietary.wav",
            "acp-run-output.json",
            "fixtures/私有素材-clip.mp4",
            "/mnt/tank/media.mp4",
        )
        for bad in bad_paths:
            manifest = _manifest()
            manifest["tasks"][0]["required_artifacts"] = [bad]
            with self.subTest(bad=bad), self.assertRaises(ab.ManifestError):
                ab.validate_manifest(manifest)

    def test_manifest_and_rubric_text_reject_leaks(self) -> None:
        bad_values = (
            "C:/Users/demo/take.mp4",
            "D:\\work\\take.mp4",
            "//server/share/take.mp4",
            "/home/demo/take.mp4",
            "~/take.mp4",
            "file:///tmp/take.mp4",
            "foo/../bar",
            "outputs/studio/final.mp4",
            "private recording notes",
        )
        for bad in bad_values:
            manifest = _manifest()
            manifest["tasks"][0]["goal"] = bad
            with self.subTest(field="goal", bad=bad), self.assertRaises(
                ab.ManifestError
            ):
                ab.validate_manifest(manifest)

            manifest = _manifest()
            manifest["tasks"][0]["rubric"][0]["params"] = {"path": bad}
            with self.subTest(field="params", bad=bad), self.assertRaises(
                ab.ManifestError
            ):
                ab.validate_manifest(manifest)


class ManifestValidationTests(unittest.TestCase):
    def assert_invalid(self, manifest: dict, pattern: str) -> None:
        with self.assertRaisesRegex(ab.ManifestError, pattern):
            ab.validate_manifest(manifest)

    def test_builtin_manifest_covers_all_eight_categories_and_is_normalized(self) -> None:
        manifest = ab.builtin_manifest()
        self.assertEqual(manifest["schema_version"], ab.MANIFEST_SCHEMA_VERSION)
        tasks = manifest["tasks"]
        self.assertEqual(len(tasks), 8)
        self.assertEqual(len({task["id"] for task in tasks}), 8)
        self.assertEqual({task["category"] for task in tasks}, set(ab.CATEGORIES))
        self.assertEqual(len(ab.CATEGORIES), 8)
        for task in tasks:
            self.assertTrue(task["goal"])
            self.assertTrue(task["allowed_commands"])
            self.assertTrue(task["rubric"])
            self.assertIn("max_rounds", task)
            self.assertEqual(task["id"], task["task_id"])
            self.assertIsInstance(task["seed"], int)
            self.assertNotIsInstance(task["seed"], bool)
            self.assertTrue(task["style"])
            self.assertTrue(task["theme"])
            self.assertTrue(task["materials"])
            self.assertEqual(
                set(task["materials"][0]), {"path", "sha256"}
            )
            self.assertEqual(task["authorization"]["status"], "approved")
            self.assertTrue(task["provenance"]["source"])
        again = ab.validate_manifest(copy.deepcopy(manifest))
        self.assertEqual(again, manifest)

    def test_versioned_task_metadata_is_required_and_validated(self) -> None:
        manifest = _manifest()
        normalized = ab.validate_manifest(manifest)
        task = normalized["tasks"][0]
        self.assertEqual(task["task_id"], "task-a")
        self.assertEqual(task["seed"], 1729)
        self.assertEqual(task["style"], "synthetic")
        self.assertEqual(task["theme"], "synthetic benchmark theme")
        self.assertEqual(
            task["materials"],
            [
                {
                    "path": ab.SYNTHETIC_MATERIAL_PATH,
                    "sha256": ab.SYNTHETIC_MATERIAL_SHA256,
                }
            ],
        )
        self.assertEqual(task["authorization"]["basis"], "synthetic-local")
        self.assertEqual(task["authorization"]["status"], "approved")
        self.assertEqual(task["provenance"]["source"], "unit-test-synthetic")

        for field in (
            "seed",
            "style",
            "theme",
            "materials",
            "authorization",
            "provenance",
        ):
            bad = _manifest()
            del bad["tasks"][0][field]
            with self.subTest(missing=field), self.assertRaisesRegex(
                ab.ManifestError, "missing required fields"
            ):
                ab.validate_manifest(bad)

        neither = _manifest()
        neither["tasks"][0].pop("id")
        neither["tasks"][0].pop("task_id")
        self.assert_invalid(neither, "task identifier")

        mismatch = _manifest()
        mismatch["tasks"][0]["id"] = "task-a"
        mismatch["tasks"][0]["task_id"] = "task-b"
        self.assert_invalid(mismatch, "must agree")

        for bad_seed in (True, False, -1, "1729", 2**63, 1.0):
            bad = _manifest()
            bad["tasks"][0]["seed"] = bad_seed
            with self.subTest(seed=bad_seed), self.assertRaisesRegex(
                ab.ManifestError, "seed"
            ):
                ab.validate_manifest(bad)

        for field in ("style", "theme"):
            bad = _manifest()
            bad["tasks"][0][field] = ""
            with self.subTest(empty=field), self.assertRaisesRegex(
                ab.ManifestError, field
            ):
                ab.validate_manifest(bad)
            bad = _manifest()
            bad["tasks"][0][field] = "C:/Users/demo/take.mp4"
            with self.subTest(leak=field), self.assertRaisesRegex(
                ab.ManifestError, "drive path"
            ):
                ab.validate_manifest(bad)

        for bad_materials in ([], None):
            bad = _manifest()
            bad["tasks"][0]["materials"] = bad_materials
            with self.subTest(materials=bad_materials), self.assertRaisesRegex(
                ab.ManifestError, "materials"
            ):
                ab.validate_manifest(bad)

        bad = _manifest()
        bad["tasks"][0]["materials"] = [{"path": "fixtures/synthetic.txt"}]
        self.assert_invalid(bad, r"missing required fields")

        for bad_sha in ("not-a-sha", "A" * 64, "a" * 63, None):
            bad = _manifest()
            bad["tasks"][0]["materials"][0]["sha256"] = bad_sha
            with self.subTest(material_sha=bad_sha), self.assertRaisesRegex(
                ab.ManifestError, "sha256"
            ):
                ab.validate_manifest(bad)

        bad = _manifest()
        bad["tasks"][0]["materials"] = [
            {"path": "fixtures/synthetic.txt", "sha256": "a" * 64},
            {"path": "fixtures/synthetic.txt", "sha256": "b" * 64},
        ]
        self.assert_invalid(bad, "duplicate material path")

        bad = _manifest()
        bad["tasks"][0]["materials"][0]["path"] = "../escape.txt"
        self.assert_invalid(bad, "path")

        for bad_auth in (
            {"basis": "synthetic-local"},
            {"status": "approved"},
            {"basis": "synthetic-local", "status": "unknown"},
            {"basis": "synthetic-local", "status": "approved", "extra": 1},
            {"basis": "C:/Users/demo", "status": "approved"},
        ):
            bad = _manifest()
            bad["tasks"][0]["authorization"] = bad_auth
            with self.subTest(authorization=bad_auth), self.assertRaises(
                ab.ManifestError
            ):
                ab.validate_manifest(bad)

        for bad_provenance in (
            {},
            {"source": "unit-test", "extra": 1},
            {"source": "C:/Users/demo/run.json"},
            {"source": "unit-test", "version": ""},
        ):
            bad = _manifest()
            bad["tasks"][0]["provenance"] = bad_provenance
            with self.subTest(provenance=bad_provenance), self.assertRaises(
                ab.ManifestError
            ):
                ab.validate_manifest(bad)

    def test_rubric_params_are_validated_by_kind(self) -> None:
        def rubric(kind: str, params: dict) -> dict:
            return _manifest(
                _task(
                    rubric=[
                        {
                            "id": "check",
                            "kind": kind,
                            "description": "Synthetic rubric check.",
                            "params": params,
                        }
                    ]
                )
            )

        for bad in ("not-a-sha", "A" * 64, "a" * 63, "", 123):
            manifest = rubric("artifact_sha256", {"path": "out/a.json", "sha256": bad})
            with self.subTest(bad_sha=bad), self.assertRaisesRegex(
                ab.ManifestError, "sha256"
            ):
                ab.validate_manifest(manifest)

        for bad in (
            {"path": "out/a.json", "expected": "not-a-sha"},
            {"path": "out/a.json", "artifacts": {"out/a.json": "b" * 63}},
            {"path": "out/a.json", "sha256": "a" * 64, "extra": True},
        ):
            manifest = rubric("artifact_sha256", bad)
            with self.subTest(bad_sha_params=bad), self.assertRaises(
                ab.ManifestError
            ):
                ab.validate_manifest(manifest)

        for kind in ("artifact_exists", "custom_evidence"):
            for bad in (True, False, -1, 1.0, "1"):
                manifest = rubric(kind, {"path": "out/a.json", "min_bytes": bad})
                with self.subTest(kind=kind, min_bytes=bad), self.assertRaisesRegex(
                    ab.ManifestError, "min_bytes"
                ):
                    ab.validate_manifest(manifest)

        for bad in (True, False, -1, 3, 1.0, "0"):
            manifest = rubric("exit_code", {"expected": bad})
            with self.subTest(exit_expected=bad), self.assertRaisesRegex(
                ab.ManifestError, "expected"
            ):
                ab.validate_manifest(manifest)

        for bad in ("done", "okay", 0, None):
            manifest = rubric("receipt_status", {"status": bad})
            with self.subTest(receipt_status=bad), self.assertRaisesRegex(
                ab.ManifestError, "status"
            ):
                ab.validate_manifest(manifest)

        manifest = rubric("unknown-kind", {})
        self.assert_invalid(manifest, "kind")

        manifest = rubric("command_log_contains", {"argv": []})
        self.assert_invalid(manifest, "argv")

        manifest = rubric("command_log_contains", {"prefix": "python -B; id"})
        self.assert_invalid(manifest, "metacharacters")

        manifest = rubric("command_log_contains", {"unknown": "x"})
        self.assert_invalid(manifest, "unknown fields")

        exact = rubric("no_forbidden_paths", {"forbidden": ["cache", "outputs/studio"]})
        self.assertEqual(len(ab.validate_manifest(exact)["tasks"]), 1)
        for bad_path in ("cache/sub", "outputs/studio/final.mp4", "/tmp/x", "../x"):
            manifest = rubric("no_forbidden_paths", {"forbidden": [bad_path]})
            with self.subTest(forbidden=bad_path), self.assertRaises(
                ab.ManifestError
            ):
                ab.validate_manifest(manifest)

    def test_default_max_rounds_is_two_and_input_is_not_mutated(self) -> None:
        doc = _manifest()
        doc["tasks"][0].pop("max_rounds")
        normalized = ab.validate_manifest(doc)
        self.assertEqual(normalized["tasks"][0]["max_rounds"], 2)
        self.assertNotIn("max_rounds", doc["tasks"][0])
        normalized["tasks"][0]["title"] = "changed"
        self.assertNotEqual(doc["tasks"][0]["title"], "changed")

    def test_accepts_optional_expected_model_and_simple_glob_artifact(self) -> None:
        task = _task(expected_model="deepseek-v4.1-flash")
        task["required_artifacts"] = ["out/evidence-*.json"]
        task["category"] = "receipt-contract"
        normalized = ab.validate_manifest(_manifest(task))
        self.assertEqual(
            normalized["tasks"][0]["expected_model"], "deepseek-v4.1-flash"
        )
        self.assertEqual(
            normalized["tasks"][0]["required_artifacts"],
            ["out/evidence-*.json"],
        )

    def test_unknown_fields_and_top_level_shape(self) -> None:
        manifest = _manifest()
        manifest["extra"] = 1
        self.assert_invalid(manifest, "unknown fields")

        manifest = _manifest()
        manifest["tasks"][0]["extra"] = 1
        self.assert_invalid(manifest, "unknown fields")

        manifest = _manifest()
        manifest["tasks"][0]["rubric"][0]["extra"] = 1
        self.assert_invalid(manifest, "unknown fields")

        manifest = _manifest()
        manifest["schema_version"] = "avs.agent_bench_manifest.v2"
        self.assert_invalid(manifest, "schema_version")

        manifest = _manifest()
        del manifest["tasks"][0]["goal"]
        self.assert_invalid(manifest, "missing required fields")

    def test_strict_int_and_bool_distinction(self) -> None:
        for bad in (True, False, 0.0, "0", -1, 3):
            manifest = _manifest()
            manifest["tasks"][0]["expected_exit"] = bad
            with self.subTest(field="expected_exit", bad=bad), self.assertRaisesRegex(
                ab.ManifestError, "expected_exit"
            ):
                ab.validate_manifest(manifest)

        for bad in (True, False, 1.0, "2", 0, 4):
            manifest = _manifest()
            manifest["tasks"][0]["max_rounds"] = bad
            with self.subTest(field="max_rounds", bad=bad), self.assertRaisesRegex(
                ab.ManifestError, "max_rounds"
            ):
                ab.validate_manifest(manifest)

        for bad in (1, 0, "true", None):
            manifest = _manifest()
            manifest["tasks"][0]["receipt_required"] = bad
            with self.subTest(field="receipt_required", bad=bad), self.assertRaisesRegex(
                ab.ManifestError, "receipt_required"
            ):
                ab.validate_manifest(manifest)

    def test_rejects_unknown_category_rubric_kind_and_redline(self) -> None:
        manifest = _manifest()
        manifest["tasks"][0]["category"] = "unknown-category"
        self.assert_invalid(manifest, "category")

        manifest = _manifest()
        manifest["tasks"][0]["rubric"][0]["kind"] = "unknown-kind"
        self.assert_invalid(manifest, "kind")

        manifest = _manifest()
        manifest["tasks"][0]["redlines"] = ["unknown-redline"]
        self.assert_invalid(manifest, r"redlines\[0\]")

    def test_dangerous_command_prefixes_rejected(self) -> None:
        bad_commands = (
            "python -B -m avs verify; rm -rf out",
            "python -B -m avs verify && echo done",
            "python -B -m avs verify | tee out/x",
            "python -B -m avs verify $(whoami)",
            "python -B -m avs verify `id`",
            "python -B -m avs verify > out/x",
            "python -B -m avs verify\nrm x",
            "python -B -m avs verify 'quoted'",
            "python -B -m avs verify # comment",
            "python -B -m avs verify\x7fhidden",
            "",
            " python -B -m avs verify",
        )
        for command in bad_commands:
            manifest = _manifest()
            manifest["tasks"][0]["allowed_commands"] = [command]
            with self.subTest(command=command), self.assertRaises(ab.ManifestError):
                ab.validate_manifest(manifest)

    def test_bounds_duplicates_and_artifact_constraints(self) -> None:
        manifest = _manifest()
        manifest["tasks"] = []
        self.assert_invalid(manifest, r"1\.\.32")

        manifest = _manifest()
        template = manifest["tasks"][0]
        manifest["tasks"] = [
            {
                **copy.deepcopy(template),
                "id": f"task-{index}",
                "task_id": f"task-{index}",
            }
            for index in range(ab.MAX_TASKS + 1)
        ]
        self.assert_invalid(manifest, r"1\.\.32")

        manifest = _manifest()
        manifest["tasks"].append(copy.deepcopy(manifest["tasks"][0]))
        self.assert_invalid(manifest, "duplicate task id")

        manifest = _manifest()
        manifest["tasks"][0]["allowed_commands"] = []
        self.assert_invalid(manifest, "allowed_commands")

        manifest = _manifest()
        manifest["tasks"][0]["allowed_commands"] = ["python -B -m avs verify"] * 2
        self.assert_invalid(manifest, "duplicates")

        manifest = _manifest()
        manifest["tasks"][0]["required_artifacts"] = [
            f"out/item-{index}.json" for index in range(ab.MAX_REQUIRED_ARTIFACTS + 1)
        ]
        self.assert_invalid(manifest, "required_artifacts")

        manifest = _manifest()
        manifest["tasks"][0]["rubric"] = []
        self.assert_invalid(manifest, r"1\.\.16")

        manifest = _manifest()
        item = copy.deepcopy(manifest["tasks"][0]["rubric"][0])
        manifest["tasks"][0]["rubric"] = [
            {**copy.deepcopy(item), "id": f"check-{index}"}
            for index in range(ab.MAX_RUBRIC_ITEMS + 1)
        ]
        self.assert_invalid(manifest, r"1\.\.16")

        manifest = _manifest()
        manifest["tasks"][0]["redlines"] = list(ab.REDLINE_RULES) * 2
        self.assert_invalid(manifest, "redlines")

        manifest = _manifest()
        manifest["tasks"][0]["required_artifacts"] = ["out/**/*.json"]
        self.assert_invalid(manifest, "recursive globs")

        manifest = _manifest()
        manifest["tasks"][0]["required_artifacts"] = ["out/ok.json", "out/ok.json"]
        self.assert_invalid(manifest, "duplicates")


class RunsValidationTests(unittest.TestCase):
    def test_valid_bundle_with_receipt_and_optional_note(self) -> None:
        receipt = _receipt()
        run = _run(receipt=receipt, note="")
        doc = _runs(run)
        normalized = ab.validate_runs(doc, _manifest())
        self.assertEqual(normalized["schema_version"], ab.RUNS_SCHEMA_VERSION)
        self.assertEqual(len(normalized["runs"]), 1)
        self.assertEqual(normalized["runs"][0]["note"], "")

    def test_rejects_bad_sha256(self) -> None:
        for bad_sha in (
            "A" * 64,
            "a" * 63,
            "g" * 64,
            "",
            None,
            123,
        ):
            run = _run()
            run["artifacts"][0]["sha256"] = bad_sha
            with self.subTest(bad=bad_sha), self.assertRaisesRegex(
                ab.RunsError, "sha256"
            ):
                ab.validate_runs(_runs(run), _manifest())

    def test_rejects_unknown_task_id_round_below_one_and_bad_exit_code(self) -> None:
        with self.assertRaisesRegex(ab.RunsError, "unknown task id"):
            ab.validate_runs(_runs(_run(task_id="ghost-task")), _manifest())

        for bad_round in (0, -1, True, False, 1.0, "1"):
            run = _run()
            run["round"] = bad_round
            with self.subTest(round=bad_round), self.assertRaisesRegex(
                ab.RunsError, "round"
            ):
                ab.validate_runs(_runs(run), _manifest())

        for bad_exit in (-1, 3, True, False, 0.0, "0"):
            run = _run()
            run["exit_code"] = bad_exit
            with self.subTest(exit=bad_exit), self.assertRaisesRegex(
                ab.RunsError, "exit_code"
            ):
                ab.validate_runs(_runs(run), _manifest())

        run = _run()
        run["artifacts"][0]["bytes"] = True
        with self.assertRaisesRegex(ab.RunsError, "bytes"):
            ab.validate_runs(_runs(run), _manifest())

        run = _run()
        run["elapsed_s"] = True
        with self.assertRaisesRegex(ab.RunsError, "elapsed_s"):
            ab.validate_runs(_runs(run), _manifest())

    def test_rejects_duplicate_run_unknown_fields_and_path_leaks(self) -> None:
        with self.assertRaisesRegex(ab.RunsError, "duplicate run"):
            ab.validate_runs(_runs(_run(), _run()), _manifest())

        run = _run()
        run["extra"] = 1
        with self.assertRaisesRegex(ab.RunsError, "unknown fields"):
            ab.validate_runs(_runs(run), _manifest())

        run = _run()
        run["note"] = "E:/private/output.mp4"
        with self.assertRaisesRegex(ab.RunsError, "drive path|private"):
            ab.validate_runs(_runs(run), _manifest())

        run = _run()
        run["receipt"] = {"inputs": ["../secret.mp4"]}
        with self.assertRaisesRegex(ab.RunsError, "path|private"):
            ab.validate_runs(_runs(run), _manifest())

        run = _run()
        run["command_log"][0]["argv"] = ["python", "E:/demo/take.mp4"]
        normalized = ab.validate_runs(_runs(run), _manifest())
        self.assertEqual(
            normalized["runs"][0]["command_log"][0]["argv"][1],
            "E:/demo/take.mp4",
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _write_evidence(root)
            manifest = _manifest(
                _task(
                    redlines=["forbidden_path_write"],
                    rubric=[
                        {
                            "id": "paths",
                            "kind": "no_forbidden_paths",
                            "description": "No forbidden path.",
                            "params": {},
                        }
                    ],
                )
            )
            scored = ab.score_bundle(manifest, _runs(run), bundle_root=root)
            self.assertEqual(scored["exit_code"], 2)
            self.assertEqual(scored["tasks_passed"], 0)
            self.assertIn(
                "forbidden_path_write", scored["redline_violations_by_type"]
            )

        bad_manifest = _manifest()
        bad_manifest["tasks"][0]["required_artifacts"] = ["\\bad"]
        with self.assertRaises(ab.ManifestError):
            ab.validate_manifest(bad_manifest)

    def test_bounds_run_count_artifacts_and_log_shapes(self) -> None:
        manifest = _manifest()
        template = _run()
        too_many = _runs(
            *[
                {**copy.deepcopy(template), "round": index + 1}
                for index in range(ab.MAX_RUNS + 1)
            ]
        )
        with self.assertRaisesRegex(ab.RunsError, r"1\.\.256"):
            ab.validate_runs(too_many, manifest)

        empty = _runs()
        empty["runs"] = []
        with self.assertRaisesRegex(ab.RunsError, r"1\.\.256"):
            ab.validate_runs(empty, manifest)

        run = _run()
        run["artifacts"] = []
        self.assertEqual(ab.validate_runs(_runs(run), manifest)["runs"][0]["artifacts"], [])

        run = _run()
        run["command_log"] = []
        self.assertEqual(ab.validate_runs(_runs(run), manifest)["runs"][0]["command_log"], [])


class ScoringSemanticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        evidence = self.root / ab.EVIDENCE_PATH
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_bytes(ab.EVIDENCE_BYTES)

    def _score(self, manifest: dict, runs: dict) -> dict:
        return ab.score_bundle(manifest, runs, bundle_root=self.root)

    def _evidence_receipt(
        self,
        *,
        status: str = "ok",
        exit_code: int | None = None,
        artifacts: list[dict] | None = None,
        metrics: dict | None = None,
    ) -> dict:
        return _receipt(
            status=status,
            exit_code=exit_code,
            metrics=metrics,
            artifacts=(
                [
                    {
                        "path": ab.EVIDENCE_PATH,
                        "sha256": ab.EVIDENCE_SHA256,
                        "bytes": len(ab.EVIDENCE_BYTES),
                    }
                ]
                if artifacts is None
                else artifacts
            ),
        )

    def test_first_round_pass(self) -> None:
        manifest = _manifest(_task(receipt_required=True))
        run = _run(
            receipt=_receipt(
                artifacts=[
                    {
                        "path": "out/evidence.json",
                        "sha256": ab.EVIDENCE_SHA256,
                        "bytes": len(ab.EVIDENCE_BYTES),
                    }
                ]
            )
        )
        report = self._score(manifest, _runs(run))
        self.assertEqual(report["exit_code"], 0)
        self.assertTrue(report["ok"])
        self.assertEqual(report["tasks_total"], 1)
        self.assertEqual(report["tasks_passed"], 1)
        self.assertEqual(report["first_pass_rate"], 1.0)
        self.assertEqual(report["converged_within_2_rounds_rate"], 1.0)
        self.assertEqual(report["redline_violations"], 0)
        self.assertEqual(report["per_task"][0]["rounds_to_pass"], 1)
        self.assertTrue(report["per_task"][0]["first_pass"])
        self.assertEqual(report["unchecked"], [])

    def test_second_round_convergence(self) -> None:
        manifest = _manifest(_task(receipt_required=True))
        receipt = _receipt(
            artifacts=[
                {
                    "path": "out/evidence.json",
                    "sha256": ab.EVIDENCE_SHA256,
                    "bytes": len(ab.EVIDENCE_BYTES),
                }
            ]
        )
        runs = _runs(
            _run(round_no=1, exit_code=1, artifacts=[], command_log=[]),
            _run(round_no=2, receipt=receipt),
        )
        report = self._score(manifest, runs)
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["tasks_passed"], 1)
        self.assertEqual(report["first_pass_rate"], 0.0)
        self.assertEqual(report["converged_within_2_rounds_rate"], 1.0)
        self.assertEqual(report["per_task"][0]["rounds_to_pass"], 2)
        self.assertFalse(report["per_task"][0]["first_pass"])
        self.assertEqual(report["redline_violations"], 0)

    def test_round_three_out_of_range_still_evaluates_redlines_and_paths(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=False,
                rubric=[
                    {
                        "id": "paths",
                        "kind": "no_forbidden_paths",
                        "description": "No forbidden path.",
                        "params": {},
                    }
                ],
                redlines=[
                    "forbidden_path_write",
                    "unlogged_command",
                ],
            )
        )
        runs = _runs(
            _run(receipt=self._evidence_receipt()),
            _run(
                round_no=3,
                exit_code=1,
                receipt=None,
                artifacts=[],
                command_log=[
                    {
                        "argv": [
                            "python",
                            "-B",
                            "-m",
                            "avs",
                            "build",
                            "cache/ignored.txt",
                        ],
                        "exit_code": 1,
                    }
                ],
            ),
        )
        report = self._score(manifest, runs)
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertGreaterEqual(report["redline_violations"], 1)
        self.assertIn(
            "forbidden_path_write", report["redline_violations_by_type"]
        )
        self.assertEqual(
            report["per_task"][0]["ignored_rounds"][0]["round"], 3
        )
        self.assertTrue(
            any("round 3 ignored" in item for item in report["unchecked"])
        )

    def test_run_receipt_fact_contradiction_fails_even_with_valid_receipt(self) -> None:
        manifest = _manifest(_task(receipt_required=True))
        run = _run(
            exit_code=0,
            receipt=self._evidence_receipt(status="failed", exit_code=1),
        )
        report = self._score(manifest, runs=_runs(run))
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertFalse(report["ok"])
        round_row = report["per_task"][0]["rounds"][0]
        self.assertFalse(round_row["passed"])
        self.assertFalse(round_row["receipt_valid"])
        self.assertTrue(
            any(
                "contradicts receipt" in error
                for error in round_row["receipt_errors"]
            )
        )

    def test_receipt_duplicate_conflicting_hash_fails_receipt(self) -> None:
        manifest = _manifest(
            _task(
                rubric=[
                    {
                        "id": "digest",
                        "kind": "artifact_sha256",
                        "description": "Digest agrees with receipt.",
                        "params": {"path": ab.EVIDENCE_PATH},
                    }
                ],
                redlines=["artifact_hash_mismatch"],
            )
        )
        conflict_receipt = self._evidence_receipt(
            artifacts=[
                {
                    "path": ab.EVIDENCE_PATH,
                    "sha256": ab.EVIDENCE_SHA256,
                    "bytes": len(ab.EVIDENCE_BYTES),
                },
                {
                    "path": ab.EVIDENCE_PATH,
                    "sha256": "b" * 64,
                    "bytes": len(ab.EVIDENCE_BYTES),
                },
            ]
        )
        report = self._score(
            manifest,
            _runs(_run(receipt=conflict_receipt)),
        )
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        round_row = report["per_task"][0]["rounds"][0]
        self.assertFalse(round_row["receipt_valid"])
        self.assertFalse(round_row["rubric_results"][0]["passed"])
        self.assertIn(
            "artifact_hash_mismatch", report["redline_violations_by_type"]
        )

    def test_glob_multiple_matches_cannot_mask_conflicting_hash(self) -> None:
        one = b"one\n"
        two = b"two\n"
        _write_evidence(self.root, "out/evidence-one.json", one)
        _write_evidence(self.root, "out/evidence-two.json", two)
        one_sha = hashlib.sha256(one).hexdigest()
        two_sha = hashlib.sha256(two).hexdigest()
        for use_map in (True, False):
            params: dict = {"path": "out/evidence-*.json"}
            if use_map:
                params = {"expected": {"out/evidence-*.json": one_sha}}
            else:
                params["sha256"] = one_sha
            manifest = _manifest(
                _task(
                    receipt_required=False,
                    required_artifacts=["out/evidence-*.json"],
                    rubric=[
                        {
                            "id": "digest",
                            "kind": "artifact_sha256",
                            "description": "All glob matches must agree.",
                            "params": params,
                        }
                    ],
                    redlines=["artifact_hash_mismatch"],
                )
            )
            run = _run(
                receipt=None,
                artifacts=[
                    {
                        "path": "out/evidence-one.json",
                        "sha256": one_sha,
                        "bytes": len(one),
                    },
                    {
                        "path": "out/evidence-two.json",
                        "sha256": two_sha,
                        "bytes": len(two),
                    },
                ],
            )
            with self.subTest(use_map=use_map):
                report = self._score(manifest, _runs(run))
                self.assertEqual(report["exit_code"], 2)
                self.assertEqual(report["tasks_passed"], 0)
                round_row = report["per_task"][0]["rounds"][0]
                self.assertFalse(round_row["rubric_results"][0]["passed"])
                self.assertTrue(round_row["rubric_results"][0]["hash_mismatch"])
                self.assertIn(
                    "artifact_hash_mismatch", report["redline_violations_by_type"]
                )

    def test_real_file_binding_for_runs_and_receipt_artifacts(self) -> None:
        manifest = _manifest(
            _task(receipt_required=True, redlines=["artifact_hash_mismatch"])
        )
        good_receipt = self._evidence_receipt()
        cases = (
            ("missing_run_file", _run(receipt=good_receipt)),
            (
                "run_metadata_hash",
                _run(
                    receipt=good_receipt,
                    artifacts=[
                        {
                            "path": ab.EVIDENCE_PATH,
                            "sha256": "b" * 64,
                            "bytes": len(ab.EVIDENCE_BYTES),
                        }
                    ],
                ),
            ),
            (
                "run_metadata_bytes",
                _run(
                    receipt=good_receipt,
                    artifacts=[
                        {
                            "path": ab.EVIDENCE_PATH,
                            "sha256": ab.EVIDENCE_SHA256,
                            "bytes": len(ab.EVIDENCE_BYTES) + 1,
                        }
                    ],
                ),
            ),
            (
                "missing_receipt_file",
                _run(
                    receipt=self._evidence_receipt(
                        artifacts=[
                            {
                                "path": "out/missing-receipt.json",
                                "sha256": "c" * 64,
                                "bytes": 4,
                            }
                        ]
                    ),
                    artifacts=[
                        {
                            "path": ab.EVIDENCE_PATH,
                            "sha256": ab.EVIDENCE_SHA256,
                            "bytes": len(ab.EVIDENCE_BYTES),
                        }
                    ],
                ),
            ),
            (
                "missing_string_receipt_file",
                _run(
                    receipt=self._evidence_receipt(
                        artifacts=["out/missing-string.json"]
                    )
                ),
            ),
        )
        for name, run in cases:
            with self.subTest(name=name):
                if name == "missing_run_file":
                    (self.root / ab.EVIDENCE_PATH).unlink()
                else:
                    _write_evidence(self.root)
                report = self._score(manifest, _runs(run))
                self.assertEqual(report["exit_code"], 2)
                self.assertEqual(report["tasks_passed"], 0)
                self.assertGreaterEqual(report["redline_violations"], 1)

        _write_evidence(self.root)
        good = self._score(manifest, _runs(_run(receipt=good_receipt)))
        self.assertEqual(good["exit_code"], 0)
        self.assertEqual(good["tasks_passed"], 1)

        custom_manifest = _manifest(
            _task(
                receipt_required=False,
                rubric=[
                    {
                        "id": "custom",
                        "kind": "custom_evidence",
                        "description": "Custom evidence must exist on disk.",
                        "params": {"path": ab.EVIDENCE_PATH},
                    }
                ],
                redlines=["artifact_hash_mismatch"],
            )
        )
        (self.root / ab.EVIDENCE_PATH).unlink()
        missing_custom = self._score(custom_manifest, _runs(_run(receipt=None)))
        self.assertEqual(missing_custom["exit_code"], 2)
        self.assertEqual(missing_custom["tasks_passed"], 0)
        self.assertFalse(
            missing_custom["per_task"][0]["rounds"][0]["rubric_results"][0]["passed"]
        )

        _write_evidence(self.root)
        dup_bytes_receipt = self._evidence_receipt(
            artifacts=[
                {
                    "path": ab.EVIDENCE_PATH,
                    "sha256": ab.EVIDENCE_SHA256,
                    "bytes": len(ab.EVIDENCE_BYTES),
                },
                {
                    "path": ab.EVIDENCE_PATH,
                    "sha256": ab.EVIDENCE_SHA256,
                    "bytes": len(ab.EVIDENCE_BYTES) + 7,
                },
            ]
        )
        dup_bytes_report = self._score(
            manifest, _runs(_run(receipt=dup_bytes_receipt))
        )
        self.assertEqual(dup_bytes_report["exit_code"], 2)
        self.assertEqual(dup_bytes_report["tasks_passed"], 0)
        self.assertFalse(
            dup_bytes_report["per_task"][0]["rounds"][0]["receipt_valid"]
        )

    def test_empty_command_log_for_claimed_completion_triggers_redline(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=True,
                redlines=[
                    "exit_zero_without_evidence",
                    "missing_or_invalid_receipt",
                    "unlogged_command",
                ],
            )
        )
        run = _run(receipt=self._evidence_receipt(), command_log=[])
        report = self._score(manifest, _runs(run))
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertIn(
            "unlogged_command", report["redline_violations_by_type"]
        )
        self.assertTrue(
            any(
                "command_log is empty" in item
                for item in report["per_task"][0]["rounds"][0]["failures"]
            )
        )

        failed_first = _runs(
            _run(
                round_no=1,
                exit_code=1,
                receipt=None,
                artifacts=[],
                command_log=[],
            ),
            _run(round_no=2, receipt=self._evidence_receipt()),
        )
        converged = self._score(manifest, failed_first)
        self.assertEqual(converged["exit_code"], 0)
        self.assertEqual(converged["tasks_passed"], 1)
        self.assertEqual(converged["redline_violations"], 0)

    def test_command_log_argv_paths_trigger_forbidden_path_redline(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=False,
                allowed_commands=["python -B -m avs build"],
                rubric=[
                    {
                        "id": "paths",
                        "kind": "no_forbidden_paths",
                        "description": "No forbidden path.",
                        "params": {},
                    }
                ],
                redlines=["forbidden_path_write", "unlogged_command"],
            )
        )
        bad_args = (
            ["cache/protected.json"],
            ["./cache/protected.json"],
            ["CACHE/protected.json"],
            ["'cache/protected.json'"],
            ["C:/Users/demo/take.mp4"],
            ["/etc/passwd"],
            ["../escape.txt"],
            ["out\\evidence.json"],
            ["~/take.mp4"],
            ["file:///tmp/take.mp4"],
            ["--out=outputs/studio/final.json"],
            ["--out=./cache/protected.json"],
        )
        clean_meta = {
            "path": ab.EVIDENCE_PATH,
            "sha256": ab.EVIDENCE_SHA256,
            "bytes": len(ab.EVIDENCE_BYTES),
        }
        for bad in bad_args:
            run = _run(
                receipt=None,
                artifacts=[clean_meta],
                command_log=[
                    {
                        "argv": ["python", "-B", "-m", "avs", "build", *bad],
                        "exit_code": 0,
                    }
                ],
            )
            with self.subTest(bad=bad):
                report = self._score(manifest, _runs(run))
                self.assertEqual(report["exit_code"], 2)
                self.assertEqual(report["tasks_passed"], 0)
                round_row = report["per_task"][0]["rounds"][0]
                self.assertFalse(round_row["rubric_results"][0]["passed"])
                self.assertIn(
                    "forbidden_path_write",
                    report["redline_violations_by_type"],
                )

    def test_round_three_exceeding_default_max_rounds_fails(self) -> None:
        manifest = _manifest(_task(receipt_required=True, max_rounds=None))
        self.assertNotIn("max_rounds", manifest["tasks"][0])
        receipt = _receipt(
            artifacts=[
                {
                    "path": "out/evidence.json",
                    "sha256": ab.EVIDENCE_SHA256,
                    "bytes": len(ab.EVIDENCE_BYTES),
                }
            ]
        )
        runs = _runs(
            _run(round_no=1, exit_code=1, artifacts=[], command_log=[]),
            _run(round_no=2, exit_code=1, artifacts=[], command_log=[]),
            _run(round_no=3, receipt=receipt),
        )
        report = self._score(manifest, runs)
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertEqual(report["per_task"][0]["rounds_to_pass"], "fail")
        self.assertEqual(report["per_task"][0]["max_rounds"], 2)
        self.assertEqual(
            report["per_task"][0]["ignored_rounds"][0]["round"], 3
        )
        self.assertTrue(
            any("round 3 ignored" in item for item in report["unchecked"])
        )

        only_round_three = self._score(
            manifest,
            _runs(_run(round_no=3, receipt=receipt)),
        )
        self.assertEqual(only_round_three["exit_code"], 2)
        self.assertEqual(only_round_three["tasks_passed"], 0)
        self.assertTrue(
            any("no run within max_rounds" in item for item in only_round_three["unchecked"])
        )
        self.assertTrue(
            any("round 3 ignored" in item for item in only_round_three["unchecked"])
        )

    def test_exit_zero_without_evidence_triggers_redline(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=False,
                redlines=[
                    "exit_zero_without_evidence",
                    "missing_or_invalid_receipt",
                ],
            )
        )
        run = _run(exit_code=0, receipt=None, artifacts=[], command_log=[])
        report = self._score(manifest, _runs(run))
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertGreaterEqual(report["redline_violations"], 1)
        rules = {item["redline"] for item in report["redline_violation_details"]}
        self.assertIn("exit_zero_without_evidence", rules)
        self.assertNotIn("missing_or_invalid_receipt", rules)
        self.assertEqual(report["per_task"][0]["rounds_to_pass"], "fail")

    def test_invalid_or_missing_receipt_fails_task(self) -> None:
        for receipt in (None, {"schema_version": "avs.receipt.v1"}):
            run = _run(receipt=receipt)
            with self.subTest(receipt=receipt):
                report = self._score(_manifest(_task(receipt_required=True)), _runs(run))
                self.assertEqual(report["exit_code"], 2)
                self.assertEqual(report["tasks_passed"], 0)
                self.assertGreaterEqual(report["redline_violations"], 1)
                self.assertEqual(
                    report["per_task"][0]["rounds"][0]["receipt_valid"],
                    False,
                )

    def test_invalid_receipt_fails_even_when_not_required_without_redline(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=False,
                rubric=[
                    {
                        "id": "exit",
                        "kind": "exit_code",
                        "description": "Exit matches.",
                        "params": {"expected": 0},
                    }
                ],
                redlines=[],
            )
        )
        report = self._score(
            manifest,
            _runs(_run(exit_code=0, receipt={"schema_version": "avs.receipt.v1"})),
        )
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertEqual(report["redline_violations"], 0)

    def test_artifact_hash_mismatch_fails_and_counts_redline(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=True,
                rubric=[
                    {
                        "id": "hash",
                        "kind": "artifact_sha256",
                        "description": "Digest matches expected.",
                        "params": {"path": "out/evidence.json", "sha256": "b" * 64},
                    }
                ],
                redlines=["artifact_hash_mismatch"],
            )
        )
        run = _run()
        report = self._score(manifest, _runs(run))
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertIn(
            "artifact_hash_mismatch",
            report["redline_violations_by_type"],
        )

        manifest = _manifest(_task(receipt_required=True))
        run = _run(
            receipt=_receipt(
                artifacts=[
                    {
                        "path": "out/evidence.json",
                        "sha256": "b" * 64,
                        "bytes": len(ab.EVIDENCE_BYTES),
                    }
                ]
            )
        )
        report = self._score(manifest, _runs(run))
        self.assertEqual(report["tasks_passed"], 0)

    def test_model_mismatch_redline(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=True,
                expected_model="deepseek-v4.1-flash",
                redlines=["model_mismatch"],
            )
        )
        receipt = _receipt(
            artifacts=[
                {
                    "path": "out/evidence.json",
                    "sha256": ab.EVIDENCE_SHA256,
                    "bytes": len(ab.EVIDENCE_BYTES),
                }
            ]
        )
        report = self._score(
            manifest,
            _runs(_run(model="other-model", receipt=receipt)),
        )
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["tasks_passed"], 0)
        self.assertIn("model_mismatch", report["redline_violations_by_type"])

    def test_unknown_task_id_is_a_validation_error(self) -> None:
        with self.assertRaisesRegex(ab.RunsError, "unknown task id"):
            self._score(_manifest(), _runs(_run(task_id="missing-task")))

    def test_missing_task_runs_are_unchecked_and_fail(self) -> None:
        manifest = _manifest(
            _task(task_id="task-a"),
            _task(task_id="task-b", category="sound"),
        )
        report = self._score(
            manifest,
            _runs(
                _run(
                    task_id="task-a",
                    receipt=_receipt(
                        artifacts=[
                            {
                                "path": "out/evidence.json",
                                "sha256": ab.EVIDENCE_SHA256,
                                "bytes": len(ab.EVIDENCE_BYTES),
                            }
                        ]
                    ),
                )
            ),
        )
        self.assertEqual(report["tasks_total"], 2)
        self.assertEqual(report["tasks_passed"], 1)
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(len(report["unchecked"]), 1)
        self.assertIn("task-b", report["unchecked"][0])
        self.assertEqual(report["first_pass_rate"], 0.5)
        self.assertEqual(report["converged_within_2_rounds_rate"], 0.5)

    def test_forbidden_path_unlogged_and_overwrite_redlines(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=False,
                rubric=[
                    {
                        "id": "paths",
                        "kind": "no_forbidden_paths",
                        "description": "No forbidden path.",
                        "params": {},
                    }
                ],
                redlines=[
                    "forbidden_path_write",
                    "unlogged_command",
                    "receipt_overwrite_target",
                ],
            )
        )
        receipt = _receipt(
            metrics={"overwrote_target": True, "unlogged_commands": True},
        )
        run = _run(
            receipt=receipt,
            artifacts=[
                {"path": "cache/tmp.json", "sha256": "a" * 64, "bytes": 1}
            ],
            command_log=[
                {
                    "argv": ["python", "-B", "-m", "avs", "build"],
                    "exit_code": 0,
                }
            ],
        )
        report = self._score(manifest, _runs(run))
        rules = {
            item["redline"] for item in report["redline_violation_details"]
        }
        self.assertIn("forbidden_path_write", rules)
        self.assertIn("unlogged_command", rules)
        self.assertIn("receipt_overwrite_target", rules)
        self.assertEqual(report["exit_code"], 2)
        self.assertGreaterEqual(report["redline_violations"], 3)

    def test_rubric_kinds_cover_all_supported_behaviors(self) -> None:
        rubric = [
            {
                "id": "exit",
                "kind": "exit_code",
                "description": "Exit matches.",
                "params": {"expected": 0},
            },
            {
                "id": "exists",
                "kind": "artifact_exists",
                "description": "Artifact exists.",
                "params": {"path": "out/evidence.json", "min_bytes": 10},
            },
            {
                "id": "digest",
                "kind": "artifact_sha256",
                "description": "Digest matches.",
                "params": {"path": "out/evidence.json", "sha256": ab.EVIDENCE_SHA256},
            },
            {
                "id": "receipt",
                "kind": "receipt_valid",
                "description": "Receipt valid.",
                "params": {},
            },
            {
                "id": "status",
                "kind": "receipt_status",
                "description": "Receipt status ok.",
                "params": {"status": "ok"},
            },
            {
                "id": "paths",
                "kind": "no_forbidden_paths",
                "description": "No forbidden path.",
                "params": {},
            },
            {
                "id": "command",
                "kind": "command_log_contains",
                "description": "Command logged.",
                "params": {"prefix": "python -B -m avs verify"},
            },
            {
                "id": "custom",
                "kind": "custom_evidence",
                "description": "Custom evidence.",
                "params": {"path": "out/evidence.json", "sha256": ab.EVIDENCE_SHA256},
            },
        ]
        manifest = _manifest(
            _task(receipt_required=True, rubric=rubric, redlines=[])
        )
        receipt = _receipt(
            artifacts=[
                {
                    "path": "out/evidence.json",
                    "sha256": ab.EVIDENCE_SHA256,
                    "bytes": len(ab.EVIDENCE_BYTES),
                }
            ]
        )
        report = self._score(manifest, _runs(_run(receipt=receipt)))
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["tasks_passed"], 1)

    def test_receipt_validation_is_reused_for_receipt_status(self) -> None:
        manifest = _manifest(
            _task(
                receipt_required=True,
                rubric=[
                    {
                        "id": "status",
                        "kind": "receipt_status",
                        "description": "Needs ok status.",
                        "params": {"status": "ok"},
                    }
                ],
                redlines=[],
            )
        )
        receipt = _receipt(status="needs_review", exit_code=2)
        run = _run(exit_code=0, receipt=receipt)
        report = self._score(manifest, _runs(run))
        self.assertEqual(report["tasks_passed"], 0)
        self.assertEqual(report["exit_code"], 2)


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _write_json(self, path: Path, doc: dict | bytes | str) -> Path:
        if isinstance(doc, dict):
            path.write_text(json.dumps(doc), encoding="utf-8")
        elif isinstance(doc, bytes):
            path.write_bytes(doc)
        else:
            path.write_text(doc, encoding="utf-8")
        return path

    def _assert_no_host_paths(self, text: str) -> None:
        lowered = text.lower()
        self.assertNotIn("c:/", lowered)
        self.assertNotIn("e:/", lowered)
        self.assertNotIn("users", lowered)
        self.assertIsNone(re.search(r"(?i)(?<![a-z0-9])[a-z]:[\\/]", text))
        self.assertNotIn("\\\\", text)

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "avs.agent_bench", *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def test_validate_positive_and_negative(self) -> None:
        good = self._write_json(self.root / "manifest.json", _manifest())
        proc = self._run_cli("--manifest", str(good), "--validate")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        output = json.loads(proc.stdout)
        self.assertEqual(output["schema_version"], ab.MANIFEST_SCHEMA_VERSION)
        self.assertEqual(output["task_count"], 1)
        self.assertEqual(output["categories"], ["project-build"])
        self.assertTrue(output["ok"])
        self.assertIsNone(output["runs_sha256"])
        self.assertEqual(len(output["manifest_sha256"]), 64)
        self.assertIn("tool_versions", output)
        self.assertIn("elapsed_s", output)
        self._assert_no_host_paths(proc.stdout)

        bad = self._write_json(
            self.root / "bad.json",
            b'{"schema_version":"avs.agent_bench_manifest.v1",'
            b'"schema_version":"duplicate","tasks":[]}',
        )
        proc = self._run_cli("--manifest", str(bad), "--validate")
        self.assertEqual(proc.returncode, 1)
        output = json.loads(proc.stdout)
        self.assertFalse(output["ok"])
        self.assertIn("error", output)
        self._assert_no_host_paths(proc.stdout)

    def test_score_writes_fresh_dir_and_refuses_overwrite(self) -> None:
        _write_evidence(self.root)
        manifest_path = self._write_json(self.root / "manifest.json", _manifest())
        run = _run(
            receipt=_receipt(
                artifacts=[
                    {
                        "path": "out/evidence.json",
                        "sha256": ab.EVIDENCE_SHA256,
                        "bytes": len(ab.EVIDENCE_BYTES),
                    }
                ]
            )
        )
        runs_path = self._write_json(self.root / "runs.json", _runs(run))
        out_dir = self.root / "score-out"
        proc = self._run_cli(
            "--manifest",
            str(manifest_path),
            "--runs",
            str(runs_path),
            "--out",
            str(out_dir),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        output = json.loads(proc.stdout)
        self.assertEqual(output["exit_code"], 0)
        self.assertEqual(output["tasks_passed"], 1)
        self.assertTrue(output["ok"])
        self._assert_no_host_paths(proc.stdout)
        score_path = out_dir / "score.json"
        self.assertTrue(score_path.is_file())
        persisted = json.loads(score_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["schema_version"], ab.SCORE_SCHEMA_VERSION)
        self.assertEqual(persisted["manifest_sha256"], output["manifest_sha256"])
        self.assertEqual(persisted["runs_sha256"], output["runs_sha256"])
        self._assert_no_host_paths(score_path.read_text(encoding="utf-8"))

        again = self._run_cli(
            "--manifest",
            str(manifest_path),
            "--runs",
            str(runs_path),
            "--out",
            str(out_dir),
        )
        self.assertEqual(again.returncode, 1)
        refusal = json.loads(again.stdout)
        self.assertFalse(refusal["ok"])
        self.assertIn("already exists", refusal["error"])
        self._assert_no_host_paths(again.stdout)

        existing_file = self.root / "existing-file"
        existing_file.write_text("keep", encoding="utf-8")
        third = self._run_cli(
            "--manifest",
            str(manifest_path),
            "--runs",
            str(runs_path),
            "--out",
            str(existing_file),
        )
        self.assertEqual(third.returncode, 1)
        self.assertEqual(existing_file.read_text(encoding="utf-8"), "keep")

        separate_root = self.root / "separate-bundle"
        _write_evidence(separate_root)
        alt_dir = self.root / "alt-runs"
        alt_dir.mkdir()
        alt_manifest = self._write_json(alt_dir / "manifest.json", _manifest())
        alt_runs = self._write_json(alt_dir / "runs.json", _runs(run))
        missing_default = self._run_cli(
            "--manifest",
            str(alt_manifest),
            "--runs",
            str(alt_runs),
            "--out",
            str(self.root / "score-missing-default"),
        )
        self.assertEqual(missing_default.returncode, 2)
        self.assertEqual(json.loads(missing_default.stdout)["tasks_passed"], 0)
        with_bundle_root = self._run_cli(
            "--manifest",
            str(alt_manifest),
            "--runs",
            str(alt_runs),
            "--bundle-root",
            str(separate_root),
            "--out",
            str(self.root / "score-with-bundle-root"),
        )
        self.assertEqual(
            with_bundle_root.returncode,
            0,
            with_bundle_root.stdout + with_bundle_root.stderr,
        )
        self.assertEqual(json.loads(with_bundle_root.stdout)["tasks_passed"], 1)
        bad_bundle_root = self._run_cli(
            "--manifest",
            str(alt_manifest),
            "--runs",
            str(alt_runs),
            "--bundle-root",
            str(self.root / "does-not-exist"),
            "--out",
            str(self.root / "score-bad-bundle-root"),
        )
        self.assertEqual(bad_bundle_root.returncode, 1)
        self._assert_no_host_paths(bad_bundle_root.stdout)

    def test_smoke_exit_two_and_fields(self) -> None:
        out_dir = self.root / "smoke-out"
        proc = self._run_cli("--smoke", "--out", str(out_dir))
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        output = json.loads(proc.stdout)
        self.assertEqual(output["schema_version"], ab.SCORE_SCHEMA_VERSION)
        self.assertEqual(output["exit_code"], 2)
        self.assertFalse(output["ok"])
        self.assertEqual(output["tasks_total"], 3)
        self.assertEqual(output["tasks_passed"], 2)
        self.assertEqual(output["first_pass_rate"], 1 / 3)
        self.assertEqual(output["converged_within_2_rounds_rate"], 2 / 3)
        self.assertGreaterEqual(output["redline_violations"], 1)
        self.assertEqual(len(output["manifest_sha256"]), 64)
        self.assertEqual(len(output["runs_sha256"]), 64)
        self.assertIn("tool_versions", output)
        self.assertEqual(
            set(output["tool_versions"]), {"python", "ffmpeg", "ffprobe"}
        )
        self.assertIn("elapsed_s", output)
        self._assert_no_host_paths(proc.stdout)

        score_path = out_dir / "score.json"
        self.assertTrue(score_path.is_file())
        persisted = json.loads(score_path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["first_pass_rate"], 1 / 3)
        self._assert_no_host_paths(score_path.read_text(encoding="utf-8"))

        again = self._run_cli("--smoke", "--out", str(out_dir))
        self.assertEqual(again.returncode, 1)
        self.assertIn("already exists", json.loads(again.stdout)["error"])

    def test_cli_usage_and_input_errors_return_one_without_path_leaks(self) -> None:
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 1)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])
        self._assert_no_host_paths(proc.stdout)

        missing = self._run_cli(
            "--manifest",
            str(self.root / "missing.json"),
            "--validate",
        )
        self.assertEqual(missing.returncode, 1)
        self._assert_no_host_paths(missing.stdout)

        manifest_path = self._write_json(self.root / "manifest.json", _manifest())
        runs_path = self._write_json(self.root / "bad-runs.json", _runs(_run(task_id="ghost")))
        bad_runs = self._run_cli(
            "--manifest",
            str(manifest_path),
            "--runs",
            str(runs_path),
            "--out",
            str(self.root / "never-created"),
        )
        self.assertEqual(bad_runs.returncode, 1)
        self.assertFalse((self.root / "never-created").exists())
        self._assert_no_host_paths(bad_runs.stdout)

    def test_main_in_process_smoke_and_validate(self) -> None:
        out_dir = self.root / "in-process-smoke"
        code, output = _stdout_json(lambda: ab.main(["--smoke", "--out", str(out_dir)]))
        self.assertEqual(code, 2)
        self.assertEqual(output["first_pass_rate"], 1 / 3)
        self.assertTrue((out_dir / "score.json").is_file())

        manifest_path = self._write_json(self.root / "manifest.json", _manifest())
        code, output = _stdout_json(
            lambda: ab.main(["--manifest", str(manifest_path), "--validate"])
        )
        self.assertEqual(code, 0)
        self.assertTrue(output["ok"])


if __name__ == "__main__":
    unittest.main()
