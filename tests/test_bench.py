"""Unit and smoke integration tests for avs.bench."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from avs import bench

HEX64 = re.compile(r"^[0-9a-f]{64}$")
REPO_ROOT = Path(__file__).resolve().parent.parent


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class BenchValidationTests(unittest.TestCase):
    def test_validate_args_rejects_invalid_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            cache = root / "cache"
            for kwargs in (
                {"tier": "huge", "jobs": [1], "seed": 0, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [], "seed": 0, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [3], "seed": 0, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [1, 1], "seed": 0, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [True], "seed": 0, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [1], "seed": -1, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [1], "seed": 2**32, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [1], "seed": True, "repeat": 1, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [1], "seed": 0, "repeat": 0, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [1], "seed": 0, "repeat": 21, "out": out, "cache": cache},
                {"tier": "smoke", "jobs": [1], "seed": 0, "repeat": False, "out": out, "cache": cache},
            ):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    bench._validate_args(**kwargs)  # type: ignore[arg-type]

    def test_validate_args_refuses_existing_and_nested_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing_dir = root / "existing_dir"
            existing_dir.mkdir()
            sentinel = existing_dir / "keep.txt"
            sentinel.write_text("do-not-delete", encoding="utf-8")
            existing_file = root / "existing.txt"
            existing_file.write_text("keep-file", encoding="utf-8")

            with self.assertRaises(FileExistsError):
                bench._validate_args(
                    tier="smoke", jobs=[1], seed=0, repeat=1,
                    out=existing_dir, cache=root / "fresh_cache",
                )
            with self.assertRaises(FileExistsError):
                bench._validate_args(
                    tier="smoke", jobs=[1], seed=0, repeat=1,
                    out=root / "fresh_out", cache=existing_file,
                )
            with self.assertRaises(ValueError):
                bench._validate_args(
                    tier="smoke", jobs=[1], seed=0, repeat=1,
                    out=root / "same", cache=root / "same",
                )
            with self.assertRaises(ValueError):
                bench._validate_args(
                    tier="smoke", jobs=[1], seed=0, repeat=1,
                    out=root / "parent" / "child", cache=root / "parent",
                )
            with self.assertRaises(ValueError):
                bench._validate_args(
                    tier="smoke", jobs=[1], seed=0, repeat=1,
                    out=root / "parent", cache=root / "parent" / "child",
                )
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do-not-delete")
            self.assertEqual(existing_file.read_text(encoding="utf-8"), "keep-file")

    def test_cli_rejects_bad_args_and_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing = root / "out"
            existing.mkdir()
            marker = existing / "marker.txt"
            marker.write_text("intact", encoding="utf-8")

            rc = bench.main([
                "--tier", "smoke", "--jobs", "1", "--seed", "0",
                "--out", str(existing), "--cache", str(root / "cache"),
            ])
            self.assertNotEqual(rc, 0)
            self.assertEqual(marker.read_text(encoding="utf-8"), "intact")

            rc = bench.main([
                "--tier", "smoke", "--jobs", "3", "--seed", "0",
                "--out", str(root / "fresh_out"), "--cache", str(root / "fresh_cache"),
            ])
            self.assertNotEqual(rc, 0)
            self.assertFalse((root / "fresh_out").exists())

            with self.assertRaises(SystemExit) as ctx:
                bench.main([
                    "--tier", "invalid", "--jobs", "1",
                    "--out", str(root / "fresh_out2"), "--cache", str(root / "fresh_cache2"),
                ])
            self.assertNotEqual(ctx.exception.code, 0)

    def test_missing_ffmpeg_fails_before_creating_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            cache = root / "cache"
            with (
                mock.patch.object(bench.shutil, "which", return_value=None),
                self.assertRaises(ValueError),
            ):
                bench.run_benchmark(tier="smoke", jobs=[1], seed=0, out=out, cache=cache)
            self.assertFalse(out.exists())
            self.assertFalse(cache.exists())


class BenchSamplingAndConsistencyTests(unittest.TestCase):
    def test_contention_probe_unknown_when_snapshot_fails(self) -> None:
        with mock.patch.object(bench, "_external_process_counts", return_value=None):
            self.assertEqual(bench.contention_probe(), "unknown")

    def test_contention_probe_true_and_false(self) -> None:
        pid = os.getpid()
        with mock.patch.object(os, "name", "nt"):
            with mock.patch.object(
                bench, "_windows_process_snapshot",
                return_value=[(pid, 0, "python.exe"), (pid + 1, pid, "ffmpeg.exe")],
            ):
                self.assertEqual(bench.contention_probe(), "false")

            with mock.patch.object(
                bench, "_windows_process_snapshot",
                return_value=[(pid, 0, "python.exe"), (pid + 99, 1, "ffmpeg.exe")],
            ):
                self.assertEqual(bench.contention_probe(), "true")

            with mock.patch.object(bench, "_windows_process_snapshot", return_value=None):
                self.assertEqual(bench.contention_probe(), "unknown")

    def test_windows_memory_returns_none_instead_of_fake_zero(self) -> None:
        with mock.patch.object(bench, "_windows_process_snapshot", return_value=None):
            self.assertIsNone(bench._windows_process_memory_mb())

    def test_consistency_detects_repeat_and_cross_jobs_mismatch(self) -> None:
        h1, h2, h3 = "a" * 64, "b" * 64, "c" * 64
        single = bench._consistency([
            {"tier": "smoke", "seed": 0, "jobs": 1, "output_sha256": h1},
        ])
        self.assertIsNone(single["repeat_match"])
        self.assertIsNone(single["cross_jobs_match"])
        self.assertEqual(single["pipeline_consistency"], "single")

        matched = bench._consistency([
            {"tier": "smoke", "seed": 0, "jobs": 1, "output_sha256": h1},
            {"tier": "smoke", "seed": 0, "jobs": 1, "output_sha256": h1},
            {"tier": "smoke", "seed": 0, "jobs": 2, "output_sha256": h1},
        ])
        self.assertTrue(matched["repeat_match"])
        self.assertTrue(matched["cross_jobs_match"])
        self.assertEqual(matched["pipeline_consistency"], "match")
        self.assertEqual(matched["findings"], [])

        # Repeat 2 happens to match across jobs, but repeat 1 differed.
        # Must NOT mask the cross-jobs or repeat mismatch.
        masked = bench._consistency([
            {"tier": "smoke", "seed": 0, "jobs": 1, "output_sha256": h1},
            {"tier": "smoke", "seed": 0, "jobs": 1, "output_sha256": h2},
            {"tier": "smoke", "seed": 0, "jobs": 2, "output_sha256": h3},
            {"tier": "smoke", "seed": 0, "jobs": 2, "output_sha256": h2},
        ])
        self.assertFalse(masked["repeat_match"])
        self.assertFalse(masked["cross_jobs_match"])
        self.assertEqual(masked["pipeline_consistency"], "mismatch")
        self.assertEqual(len(masked["findings"]), 2)


class BenchSmokeIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.fail("FFmpeg and ffprobe are required core dependencies for AVS benchmark tests")

    def test_smoke_repeat_two_and_refuse_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "bench_out"
            cache_dir = root / "bench_cache"
            cmd = [
                sys.executable, "-B", "-m", "avs.bench",
                "--tier", "smoke", "--jobs", "1", "--seed", "0", "--repeat", "2",
                "--out", str(out_dir), "--cache", str(cache_dir),
            ]
            proc = subprocess.run(
                cmd,
                cwd=REPO_ROOT,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
            summary = json.loads(proc.stdout)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["runs"], 2)

            report_path = out_dir / "bench_report.json"
            md_path = out_dir / "bench_report.md"
            self.assertTrue(report_path.is_file())
            self.assertTrue(md_path.is_file())
            report = json.loads(report_path.read_text(encoding="utf-8"))

            for key in (
                "schema", "tier", "resolution", "jobs", "seed", "repeat",
                "ffmpeg_version", "ffprobe_version", "python_version", "encoder",
                "machine", "argv", "runs", "repeat_match", "cross_jobs_match",
                "pipeline_consistency", "findings", "hash_comparison",
                "unmeasured", "warnings", "contention",
            ):
                self.assertIn(key, report)
            self.assertEqual(report["tier"], "smoke")
            self.assertEqual(report["encoder"], "libx264")
            self.assertIn(report["contention"], ("true", "false", "unknown"))
            self.assertIsInstance(report["unmeasured"], list)
            self.assertIsInstance(report["argv"], list)
            self.assertEqual(len(report["runs"]), 2)

            hashes = []
            for row in report["runs"]:
                for key in (
                    "tier", "resolution", "width", "height", "fps", "frames", "shots",
                    "jobs", "seed", "repeat", "ffmpeg_version", "ffprobe_version",
                    "python_version", "encoder", "source_input_provenance",
                    "source_sha256", "audio_sha256",
                    "start_free_disk_bytes", "end_free_disk_bytes",
                    "setup_s", "build_s", "verify_s", "inspect_s",
                    "total_wall_s", "rtf", "rss_peak_mb", "tmp_disk_peak_mb",
                    "cache_bytes", "output_sha256", "contention", "contention_detail",
                    "unmeasured", "warnings", "commands",
                ):
                    self.assertIn(key, row)
                self.assertRegex(row["output_sha256"], HEX64)
                self.assertRegex(row["source_sha256"], HEX64)
                self.assertRegex(row["audio_sha256"], HEX64)
                self.assertEqual(row["output_sha256"], _sha256(Path(row["output_path"])))
                self.assertIn(row["contention"], ("true", "false", "unknown"))
                self.assertIsInstance(row["unmeasured"], list)
                self.assertGreater(row["start_free_disk_bytes"], 0)
                self.assertGreater(row["end_free_disk_bytes"], 0)
                self.assertGreater(row["cache_bytes"], 0)
                self.assertGreater(row["total_wall_s"], 0)
                self.assertGreater(row["rtf"], 0)
                if row["rss_peak_mb"] is None:
                    self.assertTrue(any("rss_peak_mb" in item for item in row["unmeasured"]))
                else:
                    self.assertGreater(row["rss_peak_mb"], 0)
                if row["tmp_disk_peak_mb"] is None:
                    self.assertTrue(any("tmp_disk_peak_mb" in item for item in row["unmeasured"]))
                else:
                    self.assertGreater(row["tmp_disk_peak_mb"], 0)
                if row["inspect_s"] is None:
                    self.assertTrue(any("inspect_s" in item for item in row["unmeasured"]))
                else:
                    self.assertGreaterEqual(row["inspect_s"], 0)
                hashes.append(row["output_sha256"])

            self.assertEqual(report["repeat_match"], len(set(hashes)) == 1)
            self.assertIsNone(report["cross_jobs_match"])
            self.assertEqual(summary["repeat_match"], report["repeat_match"])

            # Re-running against the same out_dir must fail without altering report.
            before_sha = _sha256(report_path)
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
            self.assertNotEqual(rerun.returncode, 0)
            self.assertEqual(_sha256(report_path), before_sha)


if __name__ == "__main__":
    unittest.main()
