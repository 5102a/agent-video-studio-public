"""Tests for 80ms beat-cut QA gate, media probe, anomaly detection, and v1 receipt (M6)."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from avs import media
from avs.contracts import (
    RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
    load_schema,
    validate_render_artifact_receipt,
)
from avs.mv_qa import (
    build_render_receipt,
    evaluate_beat_cut_sync,
    probe_media,
    run_mv_qa,
)

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    Draft202012Validator = None


def _make_test_mp4(path: Path, *, vf: str, duration_s: float = 3.0, fps: int = 24) -> None:
    media._run(
        "ffmpeg",
        "-nostdin",
        "-y",
        "-xerror",
        "-f",
        "lavfi",
        "-i",
        f"{vf}:size=320x180:rate={fps}:duration={duration_s}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration_s}",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        str(path),
    )


class MvQaTests(unittest.TestCase):
    def test_beat_cut_sync_pass_within_80ms_and_fail_at_125ms(self) -> None:
        beats = [
            {"index": i, "time_ms": i * 500, "frame": i * 12}
            for i in range(10)
        ]
        # Cuts at frames 24 (1000ms) and 49 (2042ms, 42ms off beat 2000ms) -> pass
        on_beat = [
            {"shot_id": "s1", "start_frame": 0, "end_frame": 24},
            {"shot_id": "s2", "start_frame": 24, "end_frame": 49},
            {"shot_id": "s3", "start_frame": 49, "end_frame": 96},
        ]
        res_ok = evaluate_beat_cut_sync(on_beat, beats, fps=24, threshold_ms=80)
        self.assertTrue(res_ok["pass"])
        self.assertEqual(res_ok["cuts_evaluated"], 2)
        self.assertLessEqual(res_ok["max_offset_ms"], 80)
        self.assertEqual(res_ok["outliers"], [])

        # Cut at frame 51 = 2125ms (125ms off beat 2000ms) -> fail on shot s3
        off_beat = [
            {"shot_id": "s1", "start_frame": 0, "end_frame": 24},
            {"shot_id": "s2", "start_frame": 24, "end_frame": 51},
            {"shot_id": "s3", "start_frame": 51, "end_frame": 96},
        ]
        res_bad = evaluate_beat_cut_sync(off_beat, beats, fps=24, threshold_ms=80)
        self.assertFalse(res_bad["pass"])
        self.assertEqual(res_bad["max_offset_ms"], 125)
        self.assertEqual(len(res_bad["outliers"]), 1)
        self.assertEqual(res_bad["outliers"][0]["shot_id"], "s3")
        self.assertEqual(res_bad["outliers"][0]["cut_frame"], 51)
        self.assertEqual(res_bad["outliers"][0]["offset_ms"], 125)

    def test_probe_media_and_black_frame_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "black.mp4"
            _make_test_mp4(mp4, vf="color=c=black", duration_s=2.0, fps=24)
            probe = probe_media(mp4, compute_pcm_sha256=True)
            self.assertEqual(probe["width"], 320)
            self.assertEqual(probe["height"], 180)
            self.assertEqual(probe["fps_int"], 24)
            self.assertEqual(probe["frame_count"], 48)
            self.assertEqual(probe["audio_sample_rate_hz"], 48000)
            self.assertIsNotNone(probe["pcm_sha256"])

            fake_job = {
                "output_spec": {"width": 320, "height": 180, "fps": 24},
                "qa_policy": {
                    "max_cut_beat_offset_ms": 80,
                    "black_frame_luma_max": 16.0,
                    "max_consecutive_black_frames": 6,
                    "freeze_frame_mad_max": 0.5,
                    "max_freeze_ms": 1000,
                    "silence_db_threshold": -60.0,
                    "max_silence_ms": 2000,
                    "flash_step_mad": 32.0,
                    "require_lyric_safe_margin": False,
                },
            }
            fake_tl = {
                "timing": {"fps": 24, "total_frames": 48},
                "beats": [{"index": 0, "time_ms": 0, "frame": 0}],
                "lyrics": {"lines": []},
            }
            resolved = [{"shot_id": "s1", "start_frame": 0, "end_frame": 48}]
            _, qa = run_mv_qa(
                mp4_path=mp4,
                job=fake_job,
                timeline=fake_tl,
                resolved_shots=resolved,
                lyric_safe_margin={
                    "checked": False,
                    "mode": "none",
                    "pass": None,
                    "min_horizontal_margin_ratio": None,
                    "min_vertical_margin_ratio": None,
                    "overflow_line_ids": [],
                },
            )
            self.assertTrue(qa["anomalies"]["black_frames"]["detected"])
            self.assertTrue(qa["anomalies"]["freeze_frames"]["detected"])
            self.assertFalse(qa["verify_ok"])
            self.assertEqual(len(qa["rework_shots"]), 1)
            self.assertIn("black_frame", qa["rework_shots"][0]["reasons"])
            self.assertIn("freeze_frame", qa["rework_shots"][0]["reasons"])

    def test_receipt_builder_emits_schema_valid_statuses(self) -> None:
        receipt = build_render_receipt(
            job_id="job_qa_1",
            project_id="proj_qa",
            idempotency_key="proj_qa:job_qa_1:v1",
            input_job_sha256="a" * 64,
            timeline_sha256="b" * 64,
            render_mode="code_motion",
            paid=False,
            status="failed",
            started_at="2026-12-29T12:00:00.000Z",
            next_action="fix_job_input",
            errors=[
                {
                    "code": "paid_mode_forbidden",
                    "severity": "blocker",
                    "message": "Phase 1 forbids paid=true",
                    "retryable": False,
                }
            ],
            render_elapsed_ms=25,
            peak_temp_disk_mb=0.0,
            temp_cache_cleaned=True,
        )
        self.assertEqual(receipt["exit_code"], 1)
        self.assertTrue(validate_render_artifact_receipt(receipt)["ok"])
        if Draft202012Validator is not None:
            schema = load_schema(RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION)
            self.assertEqual(list(Draft202012Validator(schema).iter_errors(receipt)), [])


if __name__ == "__main__":
    unittest.main()
