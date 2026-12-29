"""End-to-end integration tests for hybrid-render & music-analyze CLI (M5 + M6)."""

from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from PIL import Image

from avs import media
from avs.contracts import (
    RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
    load_schema,
    sha256_file,
    validate_music_timeline,
    validate_render_artifact_receipt,
)

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    Draft202012Validator = None

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_avs(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return subprocess.run(
        [sys.executable, "-B", "-m", "avs", *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _write_120bpm_wav(path: Path, duration_s: float = 3.0) -> None:
    sr = 48000
    n = int(round(duration_s * sr))
    buf = [0.0] * n
    for i in range(n):
        ts = i / sr
        buf[i] += 0.16 * (0.6 * math.sin(2.0 * math.pi * 220.0 * ts) + 0.4 * math.sin(2.0 * math.pi * 330.0 * ts))
    for k in range(int(duration_s * 2)):
        start = int(round(k * 0.5 * sr))
        for j in range(int(0.05 * sr)):
            if start + j >= n:
                break
            dt = j / sr
            buf[start + j] += 0.65 * math.exp(-dt * 55.0) * math.sin(2.0 * math.pi * 110.0 * dt)
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = bytearray()
    for s in buf:
        v = max(-32767, min(32767, int(round(max(-0.95, min(0.95, s)) * 32767))))
        pcm.extend(struct.pack("<hh", v, v))
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(sr)
        wav.writeframes(bytes(pcm))


def _write_sample_clip(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    media._run(
        "ffmpeg",
        "-nostdin",
        "-y",
        "-xerror",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=640x360:rate=24:duration=1.5",
        "-c:v",
        "libx264",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(path),
    )


def _write_overlay_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGBA", (320, 180), (0, 0, 0, 0))
    for x in range(16, 48):
        for y in range(16, 48):
            im.putpixel((x, y), (255, 210, 80, 160))
    im.save(path, format="PNG")


class HybridRenderCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Path(self.enterContext(tempfile.TemporaryDirectory()))
        _write_120bpm_wav(self.ws / "inputs" / "demo_3s.wav", duration_s=3.0)
        (self.ws / "inputs" / "demo.lrc").write_text(
            "[00:00.20]星河落入深夜的窗台\n"
            "[00:00.20]Starlight lands upon the midnight sill\n"
            "[00:01.60]节拍带我们穿过霓虹\n"
            "[00:01.60]The beat carries us through the neon\n",
            encoding="utf-8",
        )
        _write_sample_clip(self.ws / "inputs" / "clip_local.mp4")
        _write_overlay_png(self.ws / "inputs" / "badge.png")

        # Run CLI music-analyze first
        proc = _run_avs(
            "music-analyze",
            "--workspace",
            str(self.ws),
            "--audio",
            "inputs/demo_3s.wav",
            "--lyrics",
            "inputs/demo.lrc",
            "--fps",
            "24",
            "--bpm-hint",
            "120",
            "--out",
            "work/music_timeline.json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.tl_path = self.ws / "work" / "music_timeline.json"
        self.timeline = json.loads(self.tl_path.read_text(encoding="utf-8"))
        self.assertTrue(validate_music_timeline(self.timeline)["ok"])
        self.tl_sha = sha256_file(self.tl_path)
        self.norm_audio_rel = self.timeline["audio"]["normalized_relpath"]
        self.norm_audio_sha = self.timeline["audio"]["normalized_sha256"]

    def _base_job(self, *, shots: list[dict], aspect: str = "16:9", out_name: str = "final.mp4", clean_name: str | None = "clean.mp4") -> dict:
        w, h = (1920, 1080) if aspect == "16:9" else (1080, 1920)
        return {
            "schema_version": "hybrid_render_job.v1",
            "job_id": "job_test_01",
            "project_id": "proj_test",
            "idempotency_key": "proj_test:job_test_01:v1",
            "render_mode": "hybrid_composite",
            "paid": False,
            "inputs": {
                "audio": {"relpath": self.norm_audio_rel, "sha256": self.norm_audio_sha},
                "music_timeline": {"relpath": "work/music_timeline.json", "sha256": self.tl_sha},
            },
            "output_spec": {
                "aspect_preset": aspect,
                "width": w,
                "height": h,
                "fps": 24,
                "color_space": "bt709",
                "pixel_format": "yuv420p",
                "video_codec": "libx264",
                "crf": 20,
                "audio_codec": "aac",
                "audio_sample_rate_hz": 48000,
                "audio_bitrate_kbps": 192,
                "output_relpath": f"outputs/{out_name}",
                "clean_output_relpath": f"outputs/{clean_name}" if clean_name else None,
            },
            "assets": [
                {
                    "asset_id": "clip_01",
                    "kind": "video",
                    "relpath": "inputs/clip_local.mp4",
                    "sha256": sha256_file(self.ws / "inputs" / "clip_local.mp4"),
                },
                {
                    "asset_id": "badge_01",
                    "kind": "overlay_image",
                    "relpath": "inputs/badge.png",
                    "sha256": sha256_file(self.ws / "inputs" / "badge.png"),
                },
            ],
            "shots": shots,
            "lyrics_overlay": {
                "mode": "overlay_layer",
                "font_family": "PingFang SC",
                "font_asset_id": None,
                "font_size_px": 44,
                "safe_margin_ratio": {"horizontal": 0.08, "vertical": 0.08},
                "position": "bottom_center",
                "colors": {
                    "primary_hex": "#FFFFFF",
                    "secondary_hex": "#D0E2FF",
                    "outline_hex": "#0B1020",
                    "outline_width_px": 3.0,
                    "shadow_opacity": 0.65,
                },
                "animation": "fade",
                "bilingual_layout": "stacked_below",
                "translation_scale": 0.72,
            },
            "qa_policy": {
                "max_cut_beat_offset_ms": 80,
                "black_frame_luma_max": 16.0,
                "max_consecutive_black_frames": 12,
                "freeze_frame_mad_max": 0.5,
                "max_freeze_ms": 2500,
                "silence_db_threshold": -60.0,
                "max_silence_ms": 2500,
                "flash_step_mad": 32.0,
                "require_lyric_safe_margin": True,
                "disk_budget_mb": 256,
                "cleanup_temp_cache": True,
            },
        }

    def test_hybrid_render_with_template_prerendered_clip_and_clean_mv(self) -> None:
        total = self.timeline["timing"]["total_frames"]
        # Pick a cut strictly on a detected beat frame
        beats = self.timeline["beats"]
        cut_frame = next(b["frame"] for b in beats if 18 <= b["frame"] <= total - 18)

        shots = [
            {
                "shot_id": "shot_tpl",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": 0, "end_frame": cut_frame},
                "template_id": "rhythm.spectrum_bars",
                "template_version": "1.0.0",
                "params": {
                    "palette": ["#141E38", "#355C9A", "#7BDFF2"],
                    "seed": 7,
                    "grain": 0.0,
                },
                "overlay_asset_ids": ["badge_01"],
            },
            {
                "shot_id": "shot_clip",
                "kind": "prerendered_clip",
                "timing": {"mode": "frames", "start_frame": cut_frame, "end_frame": total},
                "asset_id": "clip_01",
                "fit": "cover",
                "in_frame": 0,
                "speed": 1.0,
                "loop_policy": "loop",
                "mute_source_audio": True,
                "transition_in": {"kind": "dissolve", "frames": 6},
            },
        ]
        job = self._base_job(shots=shots)
        job_path = self.ws / "jobs" / "ok.json"
        job_path.parent.mkdir(parents=True, exist_ok=True)
        job_path.write_text(json.dumps(job), encoding="utf-8")

        proc = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/ok.json",
            "--receipt",
            "outputs/receipt_ok.json",
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
        receipt = json.loads((self.ws / "outputs" / "receipt_ok.json").read_text(encoding="utf-8"))
        self.assertTrue(validate_render_artifact_receipt(receipt)["ok"])
        if Draft202012Validator is not None:
            schema = load_schema(RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION)
            self.assertEqual(list(Draft202012Validator(schema).iter_errors(receipt)), [])

        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(receipt["exit_code"], 0)
        roles = {a["role"]: a for a in receipt["artifacts"]}
        self.assertIn("final_mv", roles)
        self.assertIn("clean_mv", roles)
        self.assertIn("preview_thumbnail", roles)
        self.assertIn("contact_sheet", roles)
        # Clean MV and final MV must differ because lyrics were overlaid on final_mv only
        self.assertNotEqual(roles["final_mv"]["sha256"], roles["clean_mv"]["sha256"])
        self.assertTrue(receipt["qa"]["beat_cut_sync"]["pass"])
        self.assertTrue(receipt["qa"]["lyric_safe_margin"]["pass"])
        self.assertTrue(receipt["reproducibility"]["temp_cache_cleaned"])
        self.assertEqual(list(self.ws.glob(".avs_hybrid_tmp_*")), [])

    def test_offbeat_cut_returns_exit_code_2_and_flags_rework_shot(self) -> None:
        total = self.timeline["timing"]["total_frames"]
        beats = self.timeline["beats"]
        beat_f = next(b["frame"] for b in beats if 18 <= b["frame"] <= total - 24)
        # Offset by +3 frames at 24fps = +125ms (> 80ms threshold, halfway between 500ms beats)
        offbeat_f = beat_f + 3
        shots = [
            {
                "shot_id": "shot_a",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": 0, "end_frame": offbeat_f},
                "template_id": "atmos.starfield_drift",
                "template_version": "1.0.0",
                "params": {"palette": ["#141E38", "#2B3A67", "#7BDFF2"], "seed": 1, "grain": 0.0},
            },
            {
                "shot_id": "shot_offbeat_b",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": offbeat_f, "end_frame": total},
                "template_id": "rhythm.pulse_rings",
                "template_version": "1.0.0",
                "params": {"palette": ["#141E38", "#2B3A67", "#F25F5C"], "seed": 2, "grain": 0.0},
            },
        ]
        job = self._base_job(shots=shots, out_name="offbeat.mp4", clean_name=None)
        job_path = self.ws / "jobs" / "offbeat.json"
        job_path.parent.mkdir(parents=True, exist_ok=True)
        job_path.write_text(json.dumps(job), encoding="utf-8")

        proc = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/offbeat.json",
            "--receipt",
            "outputs/receipt_offbeat.json",
        )
        self.assertEqual(proc.returncode, 2, f"stderr={proc.stderr}\nstdout={proc.stdout}")
        receipt = json.loads((self.ws / "outputs" / "receipt_offbeat.json").read_text(encoding="utf-8"))
        self.assertTrue(validate_render_artifact_receipt(receipt)["ok"])
        self.assertEqual(receipt["status"], "needs_review")
        self.assertEqual(receipt["exit_code"], 2)
        self.assertFalse(receipt["qa"]["beat_cut_sync"]["pass"])
        self.assertGreaterEqual(receipt["qa"]["beat_cut_sync"]["max_offset_ms"], 100)
        rework_ids = [rw["shot_id"] for rw in receipt["qa"]["rework_shots"]]
        self.assertIn("shot_offbeat_b", rework_ids)

    def test_paid_true_and_ass_burnin_fail_closed_with_receipt_exit_1(self) -> None:
        total = self.timeline["timing"]["total_frames"]
        shots = [
            {
                "shot_id": "shot_only",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": 0, "end_frame": total},
                "template_id": "atmos.soft_organic_gradient",
                "template_version": "1.0.0",
                "params": {"palette": ["#141E38", "#2B3A67", "#7BDFF2"], "seed": 3, "grain": 0.0},
            }
        ]
        # Case 1: paid=true
        paid_job = self._base_job(shots=shots, out_name="paid.mp4", clean_name=None)
        paid_job["paid"] = True
        (self.ws / "jobs").mkdir(exist_ok=True)
        (self.ws / "jobs" / "paid.json").write_text(json.dumps(paid_job), encoding="utf-8")
        proc_paid = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/paid.json",
            "--receipt",
            "outputs/receipt_paid.json",
        )
        self.assertEqual(proc_paid.returncode, 1)
        rec_paid = json.loads((self.ws / "outputs" / "receipt_paid.json").read_text(encoding="utf-8"))
        self.assertTrue(validate_render_artifact_receipt(rec_paid)["ok"])
        self.assertEqual(rec_paid["status"], "failed")
        self.assertEqual(rec_paid["errors"][0]["code"], "paid_mode_forbidden")

        # Case 2: hash mismatch
        bad_hash_job = self._base_job(shots=shots, out_name="badhash.mp4", clean_name=None)
        bad_hash_job["inputs"]["audio"]["sha256"] = "0" * 64
        (self.ws / "jobs" / "badhash.json").write_text(json.dumps(bad_hash_job), encoding="utf-8")
        proc_bh = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/badhash.json",
            "--receipt",
            "outputs/receipt_badhash.json",
        )
        self.assertEqual(proc_bh.returncode, 1)
        rec_bh = json.loads((self.ws / "outputs" / "receipt_badhash.json").read_text(encoding="utf-8"))
        self.assertTrue(validate_render_artifact_receipt(rec_bh)["ok"])
        self.assertEqual(rec_bh["errors"][0]["code"], "asset_hash_mismatch")

        # Case 3: ass_burnin on host without libass fails closed with libass_unavailable
        from avs.lyrics_overlay import has_ffmpeg_libass

        if not has_ffmpeg_libass():
            ass_job = self._base_job(shots=shots, out_name="ass.mp4", clean_name=None)
            ass_job["lyrics_overlay"]["mode"] = "ass_burnin"
            (self.ws / "jobs" / "ass.json").write_text(json.dumps(ass_job), encoding="utf-8")
            proc_ass = _run_avs(
                "hybrid-render",
                "--workspace",
                str(self.ws),
                "--job",
                "jobs/ass.json",
                "--receipt",
                "outputs/receipt_ass.json",
            )
            self.assertEqual(proc_ass.returncode, 1)
            rec_ass = json.loads((self.ws / "outputs" / "receipt_ass.json").read_text(encoding="utf-8"))
            self.assertTrue(validate_render_artifact_receipt(rec_ass)["ok"])
            self.assertEqual(rec_ass["errors"][0]["code"], "libass_unavailable")

    def test_section_ref_and_beat_range_shot_timing_resolution(self) -> None:
        from avs.hybrid_render import _resolve_shots

        total = self.timeline["timing"]["total_frames"]
        sec_id = self.timeline["sections"][0]["id"]
        # Split first section in half with section_ref
        sec_end = self.timeline["sections"][0]["end_frame"]
        job_sec = {
            "shots": [
                {
                    "shot_id": "s_half_0",
                    "timing": {"mode": "section_ref", "section_id": sec_id, "sub_index": 0, "sub_count": 2},
                },
                {
                    "shot_id": "s_half_1",
                    "timing": {"mode": "section_ref", "section_id": sec_id, "sub_index": 1, "sub_count": 2},
                },
                *[
                    {"shot_id": f"s_rest_{i}", "timing": {"mode": "section_ref", "section_id": sec["id"]}}
                    for i, sec in enumerate(self.timeline["sections"][1:], start=1)
                ],
            ]
        }
        resolved = _resolve_shots(job_sec, self.timeline)
        self.assertEqual(resolved[0]["start_frame"], 0)
        self.assertEqual(resolved[1]["end_frame"], sec_end)
        self.assertEqual(resolved[-1]["end_frame"], total)

        # beat_range covering whole timeline from beat 0 to len(beats)
        n_beats = len(self.timeline["beats"])
        if n_beats >= 2 and self.timeline["beats"][0]["frame"] == 0:
            job_beat = {
                "shots": [
                    {"shot_id": "b1", "timing": {"mode": "beat_range", "start_beat": 0, "end_beat": 1}},
                    {"shot_id": "b2", "timing": {"mode": "beat_range", "start_beat": 1, "end_beat": n_beats}},
                ]
            }
            resolved_b = _resolve_shots(job_beat, self.timeline)
            self.assertEqual(resolved_b[0]["start_frame"], 0)
            self.assertEqual(resolved_b[-1]["end_frame"], total)


if __name__ == "__main__":
    unittest.main()
