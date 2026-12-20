"""Tests for the OKR01-S8 synthetic quality benchmark."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from avs import quality_bench as qb

REPO_ROOT = Path(__file__).resolve().parent.parent
HEX64 = __import__("re").compile(r"^[0-9a-f]{64}$")


def _base_manifest() -> dict:
    return {
        "schema_version": qb.MANIFEST_SCHEMA_VERSION,
        "tasks": [
            {
                "id": "unit-smoke",
                "genre": "explainer",
                "style_id": "blueprint",
                "width": 160,
                "height": 96,
                "fps": 24,
                "frames": 12,
                "seed": 7,
                "synthetic_materials": [
                    {"description": "synthetic solid-color shots"},
                    {"description": "synthetic sine-tone stereo PCM WAV"},
                ],
                "license": "synthetic",
                "provenance": "synthetic",
                "checks": {
                    "technical": {
                        "minimum_frames": 12,
                        "maximum_frames": 12,
                        "require_video_stream": True,
                        "require_audio": True,
                        "require_captions": True,
                        "maximum_review_findings": 0,
                    },
                    "eval": ["aesthetic", "av_sync"],
                },
            }
        ],
    }


class ManifestValidationTests(unittest.TestCase):
    def assert_invalid(self, manifest: dict, pattern: str) -> None:
        with self.assertRaisesRegex(qb.ManifestError, pattern):
            qb.validate_manifest(manifest)

    def test_smoke_manifest_shape_and_catalog_styles(self) -> None:
        manifest = qb.smoke_manifest()
        tasks = manifest["tasks"]
        self.assertGreaterEqual(len(tasks), 3)
        self.assertGreaterEqual(len({task["genre"] for task in tasks}), 3)
        self.assertGreaterEqual(len({task["style_id"] for task in tasks}), 3)
        formats = {(task["width"], task["height"], task["fps"]) for task in tasks}
        self.assertGreaterEqual(len(formats), 2)
        catalog = qb._catalog_styles()
        for task in tasks:
            self.assertIn(task["style_id"], catalog)
            self.assertEqual(task["license"], "synthetic")
            self.assertEqual(task["provenance"], "synthetic")
            self.assertIn("technical", task["checks"])

    def test_accepts_duration_authorized_and_synthetic_placeholder(self) -> None:
        manifest = _base_manifest()
        task = manifest["tasks"][0]
        task.pop("frames")
        task["duration_s"] = 0.5
        task["style_id"] = "synthetic-placeholder"
        task["license"] = "authorized"
        task["provenance"] = "authorized"
        task["synthetic_materials"] = [
            {"description": "synthetic pattern", "sha256": "a" * 64}
        ]
        validated = qb.validate_manifest(manifest)
        self.assertEqual(validated["tasks"][0]["duration_s"], 0.5)
        validated["tasks"][0]["id"] = "changed"
        self.assertEqual(manifest["tasks"][0]["id"], "unit-smoke")

    def test_duplicate_json_key_and_non_finite_json_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dup = root / "dup.json"
            dup.write_text('{"schema_version":"x","schema_version":"y","tasks":[]}', encoding="utf-8")
            with self.assertRaisesRegex(qb.ManifestError, "duplicate key"):
                qb.load_manifest(dup)
            nan = root / "nan.json"
            nan.write_text('{"schema_version":"x","tasks":NaN}', encoding="utf-8")
            with self.assertRaisesRegex(qb.ManifestError, "invalid JSON|non-finite"):
                qb.load_manifest(nan)

    def test_unknown_top_level_task_checks_and_material_fields_rejected(self) -> None:
        cases = []
        m = _base_manifest()
        m["extra"] = 1
        cases.append((m, "unknown fields"))
        m = _base_manifest()
        m["tasks"][0]["extra"] = 1
        cases.append((m, "unknown fields"))
        m = _base_manifest()
        m["tasks"][0]["checks"]["extra"] = {}
        cases.append((m, "unknown fields"))
        m = _base_manifest()
        m["tasks"][0]["checks"]["technical"]["unknown_check"] = 1
        cases.append((m, "unknown checks"))
        m = _base_manifest()
        m["tasks"][0]["synthetic_materials"][0]["path"] = "media/a.wav"
        cases.append((m, "unknown fields"))
        for manifest, pattern in cases:
            with self.subTest(pattern=pattern):
                self.assert_invalid(manifest, pattern)

    def test_task_bounds_dimensions_fps_seed_and_duplicate_ids(self) -> None:
        mutations = [
            (lambda t: t.update(width=0), "width"),
            (lambda t: t.update(width=4098), "width"),
            (lambda t: t.update(width=161), "even"),
            (lambda t: t.update(height=95), "even"),
            (lambda t: t.update(fps=0), "fps"),
            (lambda t: t.update(fps=121), "fps"),
            (lambda t: t.update(fps=True), "fps"),
            (lambda t: t.update(seed=-1), "seed"),
            (lambda t: t.update(seed=2**32), "seed"),
            (lambda t: t.update(seed=True), "seed"),
            (lambda t: t.update(frames=0), "frames"),
            (lambda t: t.update(frames=12001), "frames"),
            (lambda t: t.update(frames=True), "frames"),
        ]
        for mutate, pattern in mutations:
            manifest = _base_manifest()
            mutate(manifest["tasks"][0])
            with self.subTest(pattern=pattern), self.assertRaisesRegex(qb.ManifestError, pattern):
                qb.validate_manifest(manifest)

        manifest = _base_manifest()
        manifest["tasks"][0]["tasks"] = []
        self.assert_invalid(manifest, "unknown fields")

        dup = _base_manifest()
        dup["tasks"].append(copy.deepcopy(dup["tasks"][0]))
        self.assert_invalid(dup, "duplicate task id")

        empty = _base_manifest()
        empty["tasks"] = []
        self.assert_invalid(empty, "expected list of 1")

        too_many = _base_manifest()
        template = too_many["tasks"][0]
        too_many["tasks"] = [{**copy.deepcopy(template), "id": f"t{i}"} for i in range(17)]
        self.assert_invalid(too_many, "expected list of 1")

    def test_frames_duration_and_threshold_bounds(self) -> None:
        both = _base_manifest()
        both["tasks"][0]["duration_s"] = 0.5
        self.assert_invalid(both, "exactly one")
        neither = _base_manifest()
        neither["tasks"][0].pop("frames")
        self.assert_invalid(neither, "exactly one")
        tiny_duration = _base_manifest()
        tiny_duration["tasks"][0].pop("frames")
        tiny_duration["tasks"][0]["duration_s"] = 0.001
        self.assert_invalid(tiny_duration, "duration_s")
        huge_duration = _base_manifest()
        huge_duration["tasks"][0].pop("frames")
        huge_duration["tasks"][0]["duration_s"] = 121
        self.assert_invalid(huge_duration, "duration_s")
        conflicting = _base_manifest()
        conflicting["tasks"][0]["checks"]["technical"]["minimum_frames"] = 13
        self.assert_invalid(conflicting, "minimum_frames")
        bad_bool = _base_manifest()
        bad_bool["tasks"][0]["checks"]["technical"]["require_audio"] = 1
        self.assert_invalid(bad_bool, "boolean")
        bad_eval = _base_manifest()
        bad_eval["tasks"][0]["checks"]["eval"] = ["aesthetic", "aesthetic"]
        self.assert_invalid(bad_eval, "duplicate dimension")
        unknown_eval = _base_manifest()
        unknown_eval["tasks"][0]["checks"]["eval"] = ["likes"]
        self.assert_invalid(unknown_eval, "unknown dimension")

    def test_licensing_genre_style_and_structural_types(self) -> None:
        for field in ("license", "provenance"):
            manifest = _base_manifest()
            manifest["tasks"][0][field] = "private"
            self.assert_invalid(manifest, "synthetic or authorized")
            manifest["tasks"][0][field] = None
            self.assert_invalid(manifest, "synthetic or authorized")
        unknown_genre = _base_manifest()
        unknown_genre["tasks"][0]["genre"] = "unknown"
        self.assert_invalid(unknown_genre, "genre")
        unknown_style = _base_manifest()
        unknown_style["tasks"][0]["style_id"] = "not-in-catalog"
        self.assert_invalid(unknown_style, "style_id")
        bad_id = _base_manifest()
        bad_id["tasks"][0]["id"] = "../escape"
        self.assert_invalid(bad_id, r"\.id")
        bad_materials = _base_manifest()
        bad_materials["tasks"][0]["synthetic_materials"] = []
        self.assert_invalid(bad_materials, "synthetic_materials")
        bad_sha = _base_manifest()
        bad_sha["tasks"][0]["synthetic_materials"][0]["sha256"] = "A" * 64
        self.assert_invalid(bad_sha, "sha256")
        bad_version = _base_manifest()
        bad_version["schema_version"] = "avs.quality_bench_manifest.v0"
        self.assert_invalid(bad_version, "schema_version")

    def test_absolute_uri_traversal_and_private_path_strings_rejected(self) -> None:
        values = [
            "C" + ":" + "/" + "Users/alice/video.mp4",
            "C" + ":" + "\\" + "Users\\alice\\video.mp4",
            "\\\\server\\share\\video.mp4",
            "/home/alice/video.mp4",
            "~/clip.mp4",
            "~alice/clip.mp4",
            "file:///tmp/video.mp4",
            "../private/video.mp4",
            "footage\\nested\\clip.mp4",
            "private footage from client",
            "outputs/music-videos/secret.mp4",
        ]
        for value in values:
            manifest = _base_manifest()
            manifest["tasks"][0]["synthetic_materials"][0]["description"] = value
            with self.subTest(value=value), self.assertRaisesRegex(
                qb.ManifestError, "absolute|backslashes|private"
            ):
                qb.validate_manifest(manifest)

    def test_manifest_size_limit_and_missing_file_are_safe_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            large = root / "large.json"
            large.write_bytes(b" " * (qb.MAX_MANIFEST_BYTES + 1))
            with self.assertRaisesRegex(qb.ManifestError, "exceeds"):
                qb.load_manifest(large)
            with self.assertRaisesRegex(qb.ManifestError, "cannot be read"):
                qb.load_manifest(root / "missing.json")


class QualityBenchUnitTests(unittest.TestCase):
    def test_agreement_and_metric_variance(self) -> None:
        self.assertEqual(qb._agreement_rate(["a", "a", "b"]), 2 / 3)
        self.assertEqual(qb._agreement_rate([]), 0.0)
        rows = [
            {"measured": {"frames": 12, "elapsed_s": 1.0}},
            {"measured": {"frames": 12, "elapsed_s": 2.0}},
        ]
        variance = qb._metric_variance(rows)  # type: ignore[arg-type]
        self.assertEqual(variance["frames"]["variance"], 0.0)
        self.assertEqual(variance["elapsed_s"]["variance"], 0.25)

    def test_technical_evaluation_negative_checks(self) -> None:
        measured = {
            "frames": 12,
            "bytes": 100,
            "elapsed_s": 0.5,
            "has_video": True,
            "has_audio": True,
            "has_captions": True,
            "black_findings": 0,
            "freeze_findings": 1,
            "silence_findings": 0,
            "review_findings": 1,
        }
        failures = qb._evaluate_technical(
            {
                "minimum_frames": 13,
                "maximum_bytes": 99,
                "require_audio": True,
                "maximum_freeze_findings": 0,
                "maximum_elapsed_s": 0.4,
            },
            measured,
        )
        self.assertEqual(len(failures), 4)
        self.assertTrue(any("maximum_bytes" in item or "bytes" in item for item in failures))
        self.assertEqual(qb._evaluate_technical({"require_video_stream": True}, measured), [])

    def test_missing_ffmpeg_does_not_create_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            with (
                mock.patch.object(qb.shutil, "which", return_value=None),
                self.assertRaisesRegex(ValueError, "not found on PATH"),
            ):
                qb.run_benchmark(manifest=_base_manifest(), out=out, repeats=3, jobs=1)
            self.assertFalse(out.exists())

    def test_repeats_below_three_are_rejected_before_output_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for repeats in (0, 1, 2, -3, True):
                with self.subTest(repeats=repeats):
                    out = root / f"out-{repeats}"
                    with self.assertRaisesRegex(ValueError, r"integer in 3\.\.20"):
                        qb.run_benchmark(
                            manifest=_base_manifest(),
                            out=out,
                            repeats=repeats,
                            jobs=1,
                        )
                    self.assertFalse(out.exists())

    def test_no_source_or_output_contains_absolute_personal_paths(self) -> None:
        sources = [
            REPO_ROOT / "avs" / "quality_bench.py",
            REPO_ROOT / "tests" / "test_quality_bench.py",
        ]
        for path in sources:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(str(REPO_ROOT), text)


class QualityBenchIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.fail("FFmpeg and ffprobe are required for AVS quality benchmark tests")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_direct_run_determinism_evidence_and_paths(self) -> None:
        manifest = _base_manifest()
        out = self.root / "run"
        report = qb.run_benchmark(
            manifest=manifest, out=out, repeats=3, jobs=1
        )
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["tasks_total"], 1)
        self.assertEqual(report["first_pass_rate"], 1.0)
        self.assertEqual(report["final_publishable_rate"], 1.0)
        self.assertEqual(report["repeat_consistency_rate"], 1.0)
        self.assertIs(report["determinism_match"], True)
        self.assertEqual(report["rounds_to_pass_distribution"], {"1": 1})
        self.assertEqual(report["creative_review"], "pending")
        self.assertTrue(any("creative" in item for item in report["unchecked"]))
        self.assertTrue(any("eval:aesthetic" in item for item in report["unchecked"]))
        self.assertEqual(report["redline_flags"], [])
        self.assertEqual(
            report["model_receipt"],
            {
                "harness": "codex",
                "model": "deepseek-v4.1-flash",
                "effort": "high",
                "role": "task implementation and baseline execution receipt",
                "benchmark_invokes_model": False,
            },
        )

        task = report["tasks"][0]
        self.assertEqual(len(task["receipts"]), 3)
        self.assertEqual(len(task["output_sha256_per_round"]), 3)
        self.assertTrue(task["first_pass"])
        self.assertEqual(task["rounds_to_pass"], 1)
        self.assertTrue(task["final_publishable"])
        self.assertEqual(task["creative_review"], "pending")
        self.assertEqual(task["repeat_verdict_consistent"], True)
        self.assertEqual(task["errors"], [])
        self.assertEqual(task["metric_variance"]["frames"]["variance"], 0.0)
        hashes = [row["sha256"] for row in task["output_sha256_per_round"]]
        self.assertEqual(len(set(hashes)), 1)
        self.assertRegex(hashes[0], HEX64)
        self.assertEqual(task["output_sha256"], hashes[0])
        for item in task["output_sha256_per_round"] + task["receipts"]:
            for key in ("path",):
                if key in item:
                    self.assertTrue(qb.is_safe_relative_path(item[key]))

        for row in task["repeats"]:
            self.assertIs(row["technical_pass"], True)
            self.assertTrue(qb.is_safe_relative_path(row["output_path"]))
            self.assertTrue(qb.is_safe_relative_path(row["receipt_path"]))
            output_file = out / row["output_path"]
            receipt_file = out / row["receipt_path"]
            self.assertTrue(output_file.is_file())
            self.assertTrue(receipt_file.is_file())
            self.assertEqual(
                __import__("hashlib").sha256(output_file.read_bytes()).hexdigest(),
                row["output_sha256"],
            )
            evidence = json.loads(receipt_file.read_text(encoding="utf-8"))
            self.assertEqual(evidence["creative_review"], "pending")
            self.assertEqual(evidence["output"]["path"], row["output_path"])
            self.assertTrue(qb.is_safe_relative_path(evidence["paths"]["cache"]))
            inspect = json.loads((out / row["inspect_report_path"]).read_text(encoding="utf-8"))
            self.assertEqual(inspect["creative_review"], "pending")
            self.assertEqual(inspect["review"]["output"], row["output_path"])
            self.assertTrue((out / row["feed_path"]).is_file())
            self.assertTrue((out / row["critique_template_path"]).is_file())

        self.assertTrue((out / "manifest.json").is_file())
        self.assertTrue((out / "report.json").is_file())
        self.assertTrue((out / "report.md").is_file())
        persisted = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted, report)

        # Outputs, sanitized inspection reports and receipts survive a direct
        # serialization round-trip without any temporary/absolute path.
        temp_posix = str(self.root.resolve()).replace("\\", "/")
        temp_raw = str(self.root.resolve())
        for path in out.rglob("*"):
            if not path.is_file() or path.suffix not in (".json", ".jsonl", ".md"):
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(temp_posix, text, msg=f"leaked path in {path.name}")
            self.assertNotIn(temp_raw, text, msg=f"leaked path in {path.name}")
            self.assertNotRegex(text, r"(?i)(?<![A-Za-z0-9])[A-Za-z]:[\\/]")

    def test_runtime_negative_threshold_exits_two_with_needs_review(self) -> None:
        manifest = _base_manifest()
        manifest["tasks"][0]["checks"]["technical"]["maximum_bytes"] = 1
        manifest["tasks"][0]["checks"]["technical"]["require_audio"] = False
        manifest_path = self.root / "threshold.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        out = self.root / "neg-out"
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "avs.quality_bench",
                "--manifest",
                str(manifest_path),
                "--out",
                str(out),
                "--repeats",
                "3",
                "--jobs",
                "1",
            ],
            cwd=REPO_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(
            proc.returncode, 2, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
        )
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["status"], "needs_review")
        self.assertEqual(report["first_pass_rate"], 0.0)
        self.assertEqual(report["final_publishable_rate"], 0.0)
        self.assertEqual(report["repeat_consistency_rate"], 1.0)
        self.assertEqual(report["tasks"][0]["rounds_to_pass"], "fail")
        self.assertFalse(report["tasks"][0]["final_publishable"])
        self.assertIn("repeat_verdict_consistent", report["tasks"][0])
        self.assertIn("technical_benchmark_failed:unit-smoke", report["redline_flags"])
        self.assertTrue(report["tasks"][0]["repeats"][0]["failures"])

    def test_smoke_cli_positive_and_refuses_existing_out(self) -> None:
        out = self.root / "smoke-out"
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "avs.quality_bench",
            "--smoke",
            "--out",
            str(out),
            "--repeats",
            "3",
            "--jobs",
            "1",
        ]
        proc = subprocess.run(
            cmd,
            cwd=REPO_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(
            proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}"
        )
        stdout = json.loads(proc.stdout)
        self.assertEqual(stdout["exit_code"], 0)
        self.assertTrue(stdout["ok"])
        report_path = out / "report.json"
        report_md = out / "report.md"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["repeats"], 3)
        self.assertEqual(report["tasks_total"], 3)
        self.assertGreaterEqual(len(report["per_genre"]), 3)
        self.assertGreaterEqual(len(report["per_style"]), 3)
        self.assertEqual(report["first_pass_rate"], 1.0)
        self.assertEqual(report["repeat_consistency_rate"], 1.0)
        self.assertIs(report["determinism_match"], True)
        self.assertEqual(report["mode"], "smoke")
        self.assertIn("# AVS synthetic quality benchmark report", report_md.read_text(encoding="utf-8"))

        before = report_path.read_bytes()
        rerun = subprocess.run(
            cmd,
            cwd=REPO_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(rerun.returncode, 1)
        self.assertEqual(report_path.read_bytes(), before)

    def test_existing_directory_and_file_are_never_overwritten(self) -> None:
        manifest = _base_manifest()
        existing_dir = self.root / "existing-dir"
        existing_dir.mkdir()
        marker = existing_dir / "keep.txt"
        marker.write_text("intact", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            qb.run_benchmark(manifest=manifest, out=existing_dir, repeats=3, jobs=1)
        self.assertEqual(marker.read_text(encoding="utf-8"), "intact")

        existing_file = self.root / "existing-file"
        existing_file.write_text("keep", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            qb.run_benchmark(manifest=manifest, out=existing_file, repeats=3, jobs=1)
        self.assertEqual(existing_file.read_text(encoding="utf-8"), "keep")

    def test_cli_error_inputs_exit_one(self) -> None:
        cases = [
            ["--out", str(self.root / "missing-mode")],
            ["--manifest", str(self.root / "none.json"), "--out", str(self.root / "x1")],
            ["--smoke", "--out", str(self.root / "x2"), "--repeats", "1"],
            ["--smoke", "--out", str(self.root / "low-repeats"), "--repeats", "2"],
            ["--smoke", "--out", str(self.root / "x3"), "--jobs", "9"],
            ["--smoke", "--out", str(self.root / "x4"), "--unknown"],
        ]
        for args in cases:
            with self.subTest(args=args):
                proc = subprocess.run(
                    [sys.executable, "-B", "-m", "avs.quality_bench", *args],
                    cwd=REPO_ROOT,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.assertEqual(proc.returncode, 1, msg=proc.stderr)
                for name in ("missing-mode", "x1", "x2", "low-repeats", "x3", "x4"):
                    self.assertFalse((self.root / name).exists())

        low = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "avs.quality_bench",
                "--smoke",
                "--out",
                str(self.root / "low-repeats-detail"),
                "--repeats",
                "2",
                "--jobs",
                "1",
            ],
            cwd=REPO_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(low.returncode, 1)
        self.assertIn("3..20", low.stderr)
        self.assertNotIn("final_publishable_rate", low.stdout)
        self.assertFalse((self.root / "low-repeats-detail").exists())

    def test_runtime_failure_returns_exit_one_and_sanitized_error(self) -> None:
        manifest = _base_manifest()
        out = self.root / "runtime-fail"
        with mock.patch.object(
            qb.jobs,
            "build",
            side_effect=RuntimeError(f"cannot build under {self.root / 'secret'}\\clip.mp4"),
        ):
            report = qb.run_benchmark(
                manifest=manifest, out=out, repeats=3, jobs=1
            )
        self.assertEqual(report["exit_code"], 1)
        self.assertEqual(report["status"], "error")
        self.assertTrue(report["errors"])
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn(str(self.root), serialized)
        self.assertNotIn(str(self.root).replace("\\", "/"), serialized)
        self.assertIn("<path>", serialized)
        self.assertIn("runtime_error:unit-smoke", report["redline_flags"])
        persisted = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted["exit_code"], 1)

    def test_repeat_mismatch_never_counts_as_stable_pass(self) -> None:
        def fake_round(
            *,
            task: dict,
            repeat: int,
            jobs_count: int,
            root: Path,
        ) -> dict:
            del jobs_count, root
            hashes = scenario["hashes"]
            verdicts = scenario["verdicts"]
            passed = verdicts[repeat - 1]
            return {
                "repeat": repeat,
                "technical_pass": passed,
                "publishable_auto": passed,
                "failures": [] if passed else ["mock technical failure"],
                "measured": {
                    "frames": 12,
                    "fps": 24,
                    "width": 160,
                    "height": 96,
                    "bytes": 100,
                    "elapsed_s": 0.1 + repeat,
                },
                "error": None,
                "output_sha256": hashes[repeat - 1],
                "output_path": f"work/{task['id']}/repeat-{repeat}/take.mp4",
                "project_path": None,
                "project_sha256": None,
                "source_audio_path": None,
                "source_audio_sha256": None,
                "cache_path": None,
                "receipt_path": None,
                "inspect_report_path": None,
                "feed_path": None,
                "critique_template_path": None,
            }

        scenarios = {
            "hash": {
                "hashes": ["a" * 64, "a" * 64, "b" * 64],
                "verdicts": [True, True, True],
                "verdict_rate": 1.0,
                "hash_rate": 0.666667,
                "determinism": False,
                "verdict_consistent": True,
                "redlines": {
                    "repeat_hash_mismatch:unit-smoke",
                },
            },
            "verdict": {
                "hashes": ["c" * 64, "c" * 64, "c" * 64],
                "verdicts": [True, False, True],
                "verdict_rate": 0.666667,
                "hash_rate": 1.0,
                "determinism": True,
                "verdict_consistent": False,
                "redlines": {
                    "technical_benchmark_failed:unit-smoke",
                    "repeat_verdict_mismatch:unit-smoke",
                },
            },
        }
        for name, scenario in scenarios.items():
            with self.subTest(scenario=name):
                out = self.root / f"mismatch-{name}"
                with (
                    mock.patch.object(qb, "_run_repeat", side_effect=fake_round),
                    mock.patch.object(
                        qb, "_tool_versions", return_value={"python": "test"}
                    ),
                ):
                    report = qb.run_benchmark(
                        manifest=_base_manifest(), out=out, repeats=3, jobs=1
                    )
                task = report["tasks"][0]
                self.assertEqual(report["exit_code"], 2)
                self.assertEqual(report["status"], "needs_review")
                self.assertEqual(report["repeats"], 3)
                self.assertEqual(report["final_publishable_rate"], 0.0)
                self.assertEqual(report["repeat_consistency_rate"], 0.0)
                self.assertIs(report["determinism_match"], scenario["determinism"])
                self.assertEqual(
                    task["verdict_consistency_rate"], scenario["verdict_rate"]
                )
                self.assertEqual(task["hash_consistency_rate"], scenario["hash_rate"])
                self.assertIs(
                    task["repeat_verdict_consistent"],
                    scenario["verdict_consistent"],
                )
                self.assertIs(task["repeat_consistent"], False)
                self.assertIs(task["final_publishable"], False)
                if name == "hash":
                    self.assertIsNone(task["output_sha256"])
                else:
                    self.assertEqual(task["output_sha256"], "c" * 64)
                self.assertTrue(scenario["redlines"].issubset(report["redline_flags"]))
                persisted = json.loads(
                    (out / "report.json").read_text(encoding="utf-8")
                )
                self.assertEqual(persisted["status"], "needs_review")
                self.assertEqual(persisted["tasks"][0]["final_publishable"], False)


if __name__ == "__main__":
    unittest.main()
