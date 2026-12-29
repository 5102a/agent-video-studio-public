"""Tests for the isolated, opt-in GPU/NVENC encoder probe."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "tools" / "gpu_probe.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("gpu_probe", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gpu_probe = _load_module()


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _run_cli(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        cwd=REPO_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class GpuProbeValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_arguments_are_validated_before_creating_output(self) -> None:
        cases = [
            ({"encoder": "bad"}, "encoder"),
            ({"seconds": 0}, "seconds"),
            ({"seconds": 61}, "seconds"),
            ({"seconds": float("nan")}, "seconds"),
            ({"width": 321}, "width"),
            ({"width": 62}, "width"),
            ({"height": 179}, "height"),
            ({"height": 2162}, "height"),
            ({"fps": 0}, "fps"),
            ({"fps": 121}, "fps"),
        ]
        for index, (changes, expected) in enumerate(cases):
            with self.subTest(changes=changes):
                out = self.root / f"bad-{index}"
                options = {
                    "out": out,
                    "encoder": "libx264",
                    "seconds": 1.0,
                    "width": 320,
                    "height": 180,
                    "fps": 24,
                }
                options.update(changes)
                with self.assertRaisesRegex(gpu_probe.ProbeError, expected):
                    gpu_probe._validate_args(**options)
                self.assertFalse(out.exists())

    def test_refuses_existing_output_without_touching_it(self) -> None:
        out = self.root / "existing"
        out.mkdir()
        sentinel = out / "keep.txt"
        sentinel.write_text("keep me\n", encoding="utf-8")
        before = _sha256(sentinel)
        with self.assertRaisesRegex(FileExistsError, "refusing to overwrite"):
            gpu_probe._validate_args(
                out=out,
                encoder="libx264",
                seconds=1.0,
                width=320,
                height=180,
                fps=24,
            )
        self.assertEqual(before, _sha256(sentinel))
        proc = _run_cli("--out", str(out), "--encoder", "libx264")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"refusing to overwrite", proc.stderr)
        self.assertEqual(before, _sha256(sentinel))

    def test_invalid_cli_arguments_fail_without_output(self) -> None:
        out = self.root / "cli-invalid"
        proc = _run_cli(
            "--out",
            str(out),
            "--encoder",
            "libx264",
            "--width",
            "321",
            "--seconds",
            "0.1",
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"even integer", proc.stderr)
        self.assertFalse(out.exists())

    def test_encoder_detection_parses_ffmpeg_listing(self) -> None:
        result = subprocess.CompletedProcess(
            args=["ffmpeg"],
            returncode=0,
            stdout=(
                b"Encoders:\n"
                b" V....D libx264              libx264 H.264\n"
                b" V....D h264_nvenc           NVIDIA NVENC H.264 encoder\n"
            ),
            stderr=b"",
        )
        with mock.patch.object(gpu_probe, "_run", return_value=(result, 0.01)):
            self.assertEqual(
                gpu_probe._detect_encoders("ffmpeg"),
                {"libx264": True, "h264_nvenc": True},
            )
        result.stdout = b"Encoders:\n V....D libx264 libx264 H.264\n"
        with mock.patch.object(gpu_probe, "_run", return_value=(result, 0.01)):
            self.assertEqual(
                gpu_probe._detect_encoders("ffmpeg"),
                {"libx264": True, "h264_nvenc": False},
            )

    def test_missing_nvidia_smi_is_unknown_not_false_or_invented(self) -> None:
        with mock.patch.object(gpu_probe.shutil, "which", return_value=None):
            info = gpu_probe._nvidia_info()
        self.assertEqual(info["status"], "unknown")
        self.assertIsNone(info["available"])
        self.assertIn("nvidia-smi", info["detail"])

    def test_nvidia_smi_failure_is_unknown(self) -> None:
        failed = subprocess.CompletedProcess(
            args=["nvidia-smi"], returncode=9, stdout=b"", stderr=b"driver error"
        )
        with (
            mock.patch.object(gpu_probe.shutil, "which", return_value="nvidia-smi"),
            mock.patch.object(gpu_probe, "_run", return_value=(failed, 0.01)),
        ):
            info = gpu_probe._nvidia_info()
        self.assertEqual(info["status"], "unknown")
        self.assertIsNone(info["available"])
        self.assertIn("driver error", info["detail"])

    def test_nvidia_smi_read_only_values_are_parsed(self) -> None:
        ok = subprocess.CompletedProcess(
            args=["nvidia-smi"],
            returncode=0,
            stdout=b"NVIDIA Test GPU, 555.55, 24576, 1024, 12\n",
            stderr=b"",
        )
        with (
            mock.patch.object(gpu_probe.shutil, "which", return_value="nvidia-smi"),
            mock.patch.object(gpu_probe, "_run", return_value=(ok, 0.01)),
        ):
            info = gpu_probe._nvidia_info()
        self.assertEqual(info["status"], "available")
        self.assertTrue(info["available"])
        self.assertEqual(
            info["gpus"][0],
            {
                "name": "NVIDIA Test GPU",
                "driver_version": "555.55",
                "memory_total_mib": 24576,
                "memory_used_mib": 1024,
                "utilization_gpu_percent": 12,
            },
        )

    def test_missing_encoder_is_explicitly_unavailable_without_encode_attempt(self) -> None:
        source = self.root / "source.mkv"
        source.write_bytes(b"not read when encoder is unlisted")
        output = self.root / "out.mp4"
        with mock.patch.object(gpu_probe, "_run") as run:
            row = gpu_probe._encode_one(
                "ffmpeg",
                "ffprobe",
                {"libx264": True, "h264_nvenc": False},
                encoder="h264_nvenc",
                source=source,
                output=output,
                expected_frames=12,
                width=320,
                height=180,
                fps=24,
            )
        run.assert_not_called()
        self.assertFalse(row["available"])
        self.assertFalse(row["listed_in_ffmpeg"])
        self.assertIn("not listed", row["error"])
        self.assertIsNone(row["exit_code"])
        self.assertFalse(output.exists())

    def test_failed_nvenc_encode_never_fakes_success(self) -> None:
        source = self.root / "source.mkv"
        source.write_bytes(b"dummy")
        output = self.root / "out.mp4"
        failed = subprocess.CompletedProcess(
            args=["ffmpeg"],
            returncode=1,
            stdout=b"",
            stderr=b"No capable devices found",
        )
        with mock.patch.object(gpu_probe, "_run", return_value=(failed, 0.02)):
            row = gpu_probe._encode_one(
                "ffmpeg",
                "ffprobe",
                {"libx264": True, "h264_nvenc": True},
                encoder="h264_nvenc",
                source=source,
                output=output,
                expected_frames=12,
                width=320,
                height=180,
                fps=24,
            )
        self.assertFalse(row["available"])
        self.assertEqual(row["exit_code"], 1)
        self.assertIn("No capable devices found", row["error"])
        self.assertIsNone(row["probe"])
        self.assertFalse(output.exists())

    def test_unknown_decode_or_probe_result_is_not_success(self) -> None:
        # A zero exit with no file is still a failure; never trust exit code alone.
        source = self.root / "source.mkv"
        source.write_bytes(b"dummy")
        output = self.root / "out.mp4"
        zero = subprocess.CompletedProcess(
            args=["ffmpeg"], returncode=0, stdout=b"", stderr=b""
        )
        with mock.patch.object(gpu_probe, "_run", return_value=(zero, 0.02)):
            row = gpu_probe._encode_one(
                "ffmpeg",
                "ffprobe",
                {"libx264": True, "h264_nvenc": True},
                encoder="h264_nvenc",
                source=source,
                output=output,
                expected_frames=12,
                width=320,
                height=180,
                fps=24,
            )
        self.assertFalse(row["available"])
        self.assertIn("no non-empty output", row["error"])

    def test_zero_exit_with_invalid_probe_output_is_not_success(self) -> None:
        source = self.root / "source.mkv"
        source.write_bytes(b"dummy")
        output = self.root / "out.mp4"
        output.write_bytes(b"fake")
        def fake_run(command, *, timeout=300):
            return (subprocess.CompletedProcess(command, 0, b"", b""), 0.01)

        probe_failure = gpu_probe.ProbeError("ffprobe failed: invalid data")
        with (
            mock.patch.object(gpu_probe, "_run", side_effect=fake_run),
            mock.patch.object(gpu_probe, "_ffprobe", side_effect=probe_failure) as probe_mock,
        ):
            row = gpu_probe._encode_one(
                "ffmpeg",
                "ffprobe",
                {"libx264": True, "h264_nvenc": True},
                encoder="h264_nvenc",
                source=source,
                output=output,
                expected_frames=12,
                width=320,
                height=180,
                fps=24,
            )
        self.assertFalse(row["available"])
        self.assertIn("inspection failed", row["error"])
        probe_mock.assert_called_once()

    def test_validation_rejects_wrong_codec_frames_or_pix_fmt(self) -> None:
        probe = {
            "format": {"duration": "0.500000"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 320,
                    "height": 180,
                    "pix_fmt": "yuv444p",
                    "avg_frame_rate": "24/1",
                    "r_frame_rate": "24/1",
                    "nb_read_frames": "12",
                    "duration": "0.500000",
                },
                {
                    "codec_type": "audio",
                    "duration": "0.500000",
                },
            ],
        }
        decode = {"exit_code": 0, "decoded_frames": 11}
        result = gpu_probe._validation(
            probe_data=probe,
            decode=decode,
            expected_frames=12,
            width=320,
            height=180,
            fps=24,
            encoder="libx264",
        )
        self.assertFalse(result["ok"])
        self.assertFalse(result["checks"]["pixel_format_matches"])
        self.assertFalse(result["checks"]["decoded_frames_match"])
        self.assertIn("failed check: decoded_frames_match", result["details"])

    def test_source_frame_count_rounds_to_nearest_positive_frame(self) -> None:
        self.assertEqual(gpu_probe._source_frames(2.0, 24), 48)
        self.assertEqual(gpu_probe._source_frames(0.25, 16), 4)
        self.assertEqual(gpu_probe._source_frames(0.001, 1), 1)


@unittest.skipUnless(
    shutil.which("ffmpeg") and shutil.which("ffprobe"),
    "FFmpeg and ffprobe are required for integration tests",
)
class GpuProbeIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_cpu_small_synthetic_clip_creates_json_markdown_and_valid_mp4(self) -> None:
        out = self.root / "cpu-run"
        started = __import__("time").perf_counter()
        proc = _run_cli(
            "--out",
            str(out),
            "--encoder",
            "libx264",
            "--seconds",
            "0.25",
            "--width",
            "160",
            "--height",
            "90",
            "--fps",
            "16",
        )
        elapsed = __import__("time").perf_counter() - started
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", "replace"))
        self.assertLess(elapsed, 20)
        summary = json.loads(proc.stdout.decode("utf-8"))
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["encoders"]["libx264"]["available"], True)
        self.assertEqual(summary["encoders"]["libx264"]["frames"], 4)
        report_path = out / "gpu_probe.json"
        md_path = out / "gpu_probe.md"
        self.assertTrue(report_path.is_file())
        self.assertTrue(md_path.is_file())
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["schema"], "avs-gpu-probe-v1")
        self.assertTrue(report["experiment_only"])
        self.assertFalse(report["default_pipeline_modified"])
        self.assertEqual(report["input"]["frames"], 4)
        self.assertEqual(report["input"]["width"], 160)
        self.assertEqual(report["input"]["height"], 90)
        self.assertTrue(report["input"]["validation"]["ok"])
        expected_encoders = gpu_probe._detect_encoders(shutil.which("ffmpeg") or "ffmpeg")
        self.assertEqual(report["encoders"], expected_encoders)
        self.assertTrue(report["encoders"]["libx264"])
        self.assertEqual(set(report["encoders"]), {"libx264", "h264_nvenc"})
        self.assertEqual(len(report["encoders_result"]), 1)
        row = report["encoders_result"][0]
        self.assertEqual(row["encoder"], "libx264")
        self.assertTrue(row["available"])
        self.assertEqual(row["exit_code"], 0)
        self.assertGreater(row["wall_s"], 0)
        self.assertEqual(row["validation"]["frame_count"], 4)
        self.assertEqual(row["validation"]["pix_fmt"], "yuv420p")
        self.assertEqual(row["streams"]["video"]["width"], 160)
        self.assertEqual(row["streams"]["video"]["height"], 90)
        self.assertEqual(row["streams"]["video"]["avg_frame_rate"], "16/1")
        self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(row["sha256"], _sha256(out / "libx264.mp4"))
        self.assertIsNotNone(row["similarity"]["ssim"])
        self.assertIsNotNone(row["similarity"]["psnr"])
        self.assertGreater(row["similarity"]["ssim"]["all"], 0.8)
        self.assertGreater(row["similarity"]["psnr"]["average"], 20)
        self.assertIn("NVENC", md_path.read_text(encoding="utf-8"))
        self.assertIn("does not integrate NVENC", md_path.read_text(encoding="utf-8"))

    def test_similarity_unavailable_is_marked_unmeasured(self) -> None:
        source = self.root / "source.mkv"
        candidate = self.root / "candidate.mp4"
        source.write_bytes(b"a")
        candidate.write_bytes(b"b")
        failed = subprocess.CompletedProcess(
            args=["ffmpeg"], returncode=1, stdout=b"", stderr=b"filter not found"
        )
        with mock.patch.object(gpu_probe, "_run", return_value=(failed, 0.01)):
            similarity = gpu_probe._measure_similarity(
                "ffmpeg", source, candidate, fps=24
            )
        self.assertIsNone(similarity["ssim"])
        self.assertIsNone(similarity["psnr"])
        self.assertEqual(len(similarity["unmeasured"]), 2)
        self.assertTrue(any("ssim filter unavailable" in item for item in similarity["unmeasured"]))
        self.assertTrue(any("psnr filter unavailable" in item for item in similarity["unmeasured"]))

    def test_both_mode_with_mocked_unavailable_nvenc_still_completes_cpu_path(self) -> None:
        def detect_without_nvenc(_ffmpeg: str) -> dict[str, bool]:
            return {"libx264": True, "h264_nvenc": False}

        with mock.patch.object(gpu_probe, "_detect_encoders", detect_without_nvenc):
            out = self.root / "both-mocked-unavailable"
            report = gpu_probe.run_probe(
                out=out,
                encoder="both",
                seconds=0.125,
                width=160,
                height=90,
                fps=16,
                argv=["--test"],
            )
        cpu = next(row for row in report["encoders_result"] if row["encoder"] == "libx264")
        nvenc = next(
            row for row in report["encoders_result"] if row["encoder"] == "h264_nvenc"
        )
        self.assertTrue(report["ok"])
        self.assertTrue(cpu["available"])
        self.assertFalse(nvenc["available"])
        self.assertIn("not listed", nvenc["error"])


if __name__ == "__main__":
    unittest.main()
