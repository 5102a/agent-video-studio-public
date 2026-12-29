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


def _run_avs(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return subprocess.run(
        [sys.executable, "-B", "-m", "avs", *args],
        cwd=str(cwd) if cwd else None,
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


def _write_120bpm_wav(path: Path, duration_s: float = 3.0, *, sample_rate: int = 48000, freq_hz: float = 220.0) -> None:
    sr = sample_rate
    n = int(round(duration_s * sr))
    buf = [0.0] * n
    for i in range(n):
        ts = i / sr
        buf[i] += 0.16 * (0.6 * math.sin(2.0 * math.pi * freq_hz * ts) + 0.4 * math.sin(2.0 * math.pi * 330.0 * ts))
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

    def test_p1_code_motion_forbids_prerendered_clip_and_p2_template_version(self) -> None:
        total = self.timeline["timing"]["total_frames"]
        (self.ws / "jobs").mkdir(exist_ok=True)

        # P1-1: code_motion + prerendered_clip -> exit 1 + code_motion_forbids_prerendered_clip
        bad_mode_job = self._base_job(
            shots=[
                {
                    "shot_id": "clip_illegal",
                    "kind": "prerendered_clip",
                    "timing": {"mode": "frames", "start_frame": 0, "end_frame": total},
                    "asset_id": "clip_01",
                    "fit": "cover",
                    "in_frame": 0,
                    "speed": 1.0,
                    "loop_policy": "loop",
                    "mute_source_audio": True,
                }
            ],
            out_name="illegal_cm.mp4",
            clean_name=None,
        )
        bad_mode_job["render_mode"] = "code_motion"
        (self.ws / "jobs" / "bad_cm.json").write_text(json.dumps(bad_mode_job), encoding="utf-8")
        proc = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/bad_cm.json",
            "--receipt",
            "outputs/receipt_bad_cm.json",
        )
        self.assertEqual(proc.returncode, 1)
        rec = json.loads((self.ws / "outputs" / "receipt_bad_cm.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["errors"][0]["code"], "code_motion_forbids_prerendered_clip")

        # P2-5: unsupported template_version "99.0.0" -> exit 1 + unsupported_template_version
        bad_ver_job = self._base_job(
            shots=[
                {
                    "shot_id": "shot_bad_ver",
                    "kind": "template",
                    "timing": {"mode": "frames", "start_frame": 0, "end_frame": total},
                    "template_id": "atmos.starfield_drift",
                    "template_version": "99.0.0",
                    "params": {"palette": ["#141E38", "#2B3A67", "#7BDFF2"], "seed": 5, "grain": 0.0},
                }
            ],
            out_name="bad_ver.mp4",
            clean_name=None,
        )
        bad_ver_job["render_mode"] = "code_motion"
        (self.ws / "jobs" / "bad_ver.json").write_text(json.dumps(bad_ver_job), encoding="utf-8")
        proc_v = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/bad_ver.json",
            "--receipt",
            "outputs/receipt_bad_ver.json",
        )
        self.assertEqual(proc_v.returncode, 1)
        rec_v = json.loads((self.ws / "outputs" / "receipt_bad_ver.json").read_text(encoding="utf-8"))
        self.assertEqual(rec_v["errors"][0]["code"], "unsupported_template_version")

    def test_p1_2_swapped_audio_and_non_48khz_or_wrong_sample_count_fail_closed(self) -> None:
        total = self.timeline["timing"]["total_frames"]
        (self.ws / "jobs").mkdir(exist_ok=True)
        tpl_shot = [
            {
                "shot_id": "shot_audio_chk",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": 0, "end_frame": total},
                "template_id": "atmos.soft_organic_gradient",
                "template_version": "1.0.0",
                "params": {"palette": ["#141E38", "#2B3A67", "#7BDFF2"], "seed": 11, "grain": 0.0},
            }
        ]

        # 1) Swapped different 48kHz audio with matching inputs.audio.sha256 -> audio_timeline_mismatch
        alt_wav = self.ws / "inputs" / "alt_48k.wav"
        _write_120bpm_wav(alt_wav, duration_s=3.0, sample_rate=48000, freq_hz=310.0)
        alt_sha = sha256_file(alt_wav)
        job_swap = self._base_job(shots=tpl_shot, out_name="swap.mp4", clean_name=None)
        job_swap["render_mode"] = "code_motion"
        job_swap["inputs"]["audio"] = {"relpath": "inputs/alt_48k.wav", "sha256": alt_sha}
        (self.ws / "jobs" / "swap.json").write_text(json.dumps(job_swap), encoding="utf-8")
        p1 = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/swap.json",
            "--receipt",
            "outputs/rec_swap.json",
        )
        self.assertEqual(p1.returncode, 1)
        r1 = json.loads((self.ws / "outputs" / "rec_swap.json").read_text(encoding="utf-8"))
        self.assertEqual(r1["errors"][0]["code"], "audio_timeline_mismatch")

        # 2) Forged timeline pointing normalized_sha256 to a 44.1kHz WAV -> audio_sample_rate_mismatch
        wav_44k = self.ws / "inputs" / "bad_44k.wav"
        _write_120bpm_wav(wav_44k, duration_s=3.0, sample_rate=44100)
        sha_44k = sha256_file(wav_44k)
        forged_tl = json.loads(self.tl_path.read_text(encoding="utf-8"))
        forged_tl["audio"]["normalized_relpath"] = "inputs/bad_44k.wav"
        forged_tl["audio"]["normalized_sha256"] = sha_44k
        forged_tl["lyrics"]["aligned_audio_sha256"] = sha_44k
        forged_tl_path = self.ws / "work" / "tl_44k.json"
        forged_tl_path.write_text(json.dumps(forged_tl), encoding="utf-8")
        job_44k = self._base_job(shots=tpl_shot, out_name="bad44.mp4", clean_name=None)
        job_44k["render_mode"] = "code_motion"
        job_44k["inputs"]["audio"] = {"relpath": "inputs/bad_44k.wav", "sha256": sha_44k}
        job_44k["inputs"]["music_timeline"] = {
            "relpath": "work/tl_44k.json",
            "sha256": sha256_file(forged_tl_path),
        }
        (self.ws / "jobs" / "bad44.json").write_text(json.dumps(job_44k), encoding="utf-8")
        p2 = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/bad44.json",
            "--receipt",
            "outputs/rec_44k.json",
        )
        self.assertEqual(p2.returncode, 1)
        r2 = json.loads((self.ws / "outputs" / "rec_44k.json").read_text(encoding="utf-8"))
        self.assertEqual(r2["errors"][0]["code"], "audio_sample_rate_mismatch")

        # 3) Forged timeline pointing normalized_sha256 to a 48kHz WAV with different sample count
        wav_short = self.ws / "inputs" / "short_48k.wav"
        _write_120bpm_wav(wav_short, duration_s=2.0, sample_rate=48000)
        sha_short = sha256_file(wav_short)
        forged_tl2 = json.loads(self.tl_path.read_text(encoding="utf-8"))
        forged_tl2["audio"]["normalized_relpath"] = "inputs/short_48k.wav"
        forged_tl2["audio"]["normalized_sha256"] = sha_short
        forged_tl2["lyrics"]["aligned_audio_sha256"] = sha_short
        forged_tl2_path = self.ws / "work" / "tl_short.json"
        forged_tl2_path.write_text(json.dumps(forged_tl2), encoding="utf-8")
        job_short = self._base_job(shots=tpl_shot, out_name="short.mp4", clean_name=None)
        job_short["render_mode"] = "code_motion"
        job_short["inputs"]["audio"] = {"relpath": "inputs/short_48k.wav", "sha256": sha_short}
        job_short["inputs"]["music_timeline"] = {
            "relpath": "work/tl_short.json",
            "sha256": sha256_file(forged_tl2_path),
        }
        (self.ws / "jobs" / "short.json").write_text(json.dumps(job_short), encoding="utf-8")
        p3 = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/short.json",
            "--receipt",
            "outputs/rec_short.json",
        )
        self.assertEqual(p3.returncode, 1)
        r3 = json.loads((self.ws / "outputs" / "rec_short.json").read_text(encoding="utf-8"))
        self.assertEqual(r3["errors"][0]["code"], "audio_sample_count_mismatch")

    def test_p1_7_relative_workspace_root_symlink_exits_1_and_writes_no_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as outer:
            outer_path = Path(outer)
            real_ws = outer_path / "real_ws"
            real_ws.mkdir()
            (outer_path / "sub").mkdir()
            ws_link = outer_path / "ws_link"
            os.symlink(real_ws, ws_link)

            for rel_arg in ("./ws_link", "sub/../ws_link"):
                proc = _run_avs(
                    "hybrid-render",
                    "--workspace",
                    rel_arg,
                    "--job",
                    "jobs/missing.json",
                    "--receipt",
                    "outputs/must_not_exist.json",
                    cwd=outer_path,
                )
                self.assertEqual(proc.returncode, 1, f"rel={rel_arg} stderr={proc.stderr}")
                self.assertFalse((real_ws / "outputs" / "must_not_exist.json").exists())
                self.assertFalse((outer_path / "outputs" / "must_not_exist.json").exists())

    def test_p2_2_omitted_and_none_lyrics_overlay_render_cleanly(self) -> None:
        total = self.timeline["timing"]["total_frames"]
        (self.ws / "jobs").mkdir(exist_ok=True)
        shot = [
            {
                "shot_id": "shot_lyr_opt",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": 0, "end_frame": total},
                "template_id": "atmos.horizon_mist",
                "template_version": "1.0.0",
                "params": {"palette": ["#141E38", "#2B3A67", "#7BDFF2"], "seed": 19, "grain": 0.0},
            }
        ]
        # Omitted lyrics_overlay defaults to overlay_layer
        job_omit = self._base_job(shots=shot, out_name="omit_lo.mp4", clean_name=None)
        job_omit["render_mode"] = "code_motion"
        del job_omit["lyrics_overlay"]
        (self.ws / "jobs" / "omit_lo.json").write_text(json.dumps(job_omit), encoding="utf-8")
        p_omit = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/omit_lo.json",
            "--receipt",
            "outputs/rec_omit_lo.json",
        )
        self.assertEqual(p_omit.returncode, 0, p_omit.stderr)
        rec_omit = json.loads((self.ws / "outputs" / "rec_omit_lo.json").read_text(encoding="utf-8"))
        self.assertEqual(rec_omit["qa"]["lyric_safe_margin"]["mode"], "overlay_layer")
        self.assertTrue(rec_omit["qa"]["lyric_safe_margin"]["pass"])

        # Explicit {"mode": "none"} succeeds with checked=False
        job_none = self._base_job(shots=shot, out_name="none_lo.mp4", clean_name=None)
        job_none["render_mode"] = "code_motion"
        job_none["lyrics_overlay"] = {"mode": "none"}
        (self.ws / "jobs" / "none_lo.json").write_text(json.dumps(job_none), encoding="utf-8")
        p_none = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/none_lo.json",
            "--receipt",
            "outputs/rec_none_lo.json",
        )
        self.assertEqual(p_none.returncode, 0, p_none.stderr)
        rec_none = json.loads((self.ws / "outputs" / "rec_none_lo.json").read_text(encoding="utf-8"))
        self.assertEqual(rec_none["qa"]["lyric_safe_margin"]["mode"], "none")
        self.assertFalse(rec_none["qa"]["lyric_safe_margin"]["checked"])

    def test_p2_4_missing_or_unknown_cli_args_exit_1_not_2(self) -> None:
        cases = [
            ("hybrid-render", "--workspace", str(self.ws), "--job", "jobs/x.json"),  # missing --receipt
            ("hybrid-render", "--workspace", str(self.ws), "--receipt", "outputs/r.json"),  # missing --job
            ("hybrid-render", "--job", "jobs/x.json", "--receipt", "outputs/r.json"),  # missing --workspace
            ("hybrid-render", "--workspace", str(self.ws), "--job", "jobs/x.json", "--receipt", "outputs/r.json", "--bogus"),
            ("music-analyze", "--workspace", str(self.ws), "--audio", "inputs/demo_3s.wav"),  # missing --out
            ("music-analyze", "--workspace", str(self.ws), "--out", "work/t.json"),  # missing --audio
            ("music-analyze", "--workspace", str(self.ws), "--audio", "inputs/demo_3s.wav", "--out", "work/t.json", "--fps", "notanint"),
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                proc = _run_avs(*argv)
                self.assertEqual(proc.returncode, 1, f"Expected exit 1, got {proc.returncode}: {proc.stderr}")

    def test_preview_thumbnail_and_contact_sheet_encode_true_format_by_extension(self) -> None:
        import numpy as np
        from avs.hybrid_render import _write_preview_images

        sample_rgb = np.full((180, 320, 3), 96, dtype=np.uint8)
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Direct helper check across .png, .jpg, .jpeg, .webp
            pairs = [
                (d / "thumb.png", d / "sheet.png", b"\x89PNG\r\n\x1a\n", None),
                (d / "thumb.jpg", d / "sheet.jpeg", b"\xff\xd8\xff", None),
                (d / "thumb.webp", d / "sheet.webp", b"RIFF", b"WEBP"),
            ]
            for tp, sp, head, webp_tag in pairs:
                _write_preview_images(
                    thumb_frame=sample_rgb,
                    sheet_samples=[("s1", sample_rgb)],
                    thumb_path=tp,
                    sheet_path=sp,
                    width=320,
                    height=180,
                )
                for fp in (tp, sp):
                    raw = fp.read_bytes()
                    self.assertTrue(raw.startswith(head), f"{fp.name} magic={raw[:12]!r}")
                    if webp_tag is not None:
                        self.assertEqual(raw[8:12], webp_tag, f"{fp.name} magic={raw[:12]!r}")

        # End-to-end CLI render with explicit .png thumbnail and .webp contact sheet
        total = self.timeline["timing"]["total_frames"]
        (self.ws / "jobs").mkdir(exist_ok=True)
        shot = [
            {
                "shot_id": "shot_fmt_chk",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": 0, "end_frame": total},
                "template_id": "atmos.starfield_drift",
                "template_version": "1.0.0",
                "params": {"palette": ["#141E38", "#2B3A67", "#7BDFF2"], "seed": 23, "grain": 0.0},
            }
        ]
        job = self._base_job(shots=shot, out_name="fmt_chk.mp4", clean_name=None)
        job["render_mode"] = "code_motion"
        job["output_spec"]["preview_thumbnail_relpath"] = "outputs/custom_thumb.png"
        job["output_spec"]["preview_sheet_relpath"] = "outputs/custom_sheet.webp"
        (self.ws / "jobs" / "fmt_chk.json").write_text(json.dumps(job), encoding="utf-8")

        proc = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/fmt_chk.json",
            "--receipt",
            "outputs/rec_fmt_chk.json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        png_bytes = (self.ws / "outputs" / "custom_thumb.png").read_bytes()
        webp_bytes = (self.ws / "outputs" / "custom_sheet.webp").read_bytes()
        self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"), f"PNG magic={png_bytes[:8].hex()}")
        self.assertEqual(webp_bytes[:4], b"RIFF")
        self.assertEqual(webp_bytes[8:12], b"WEBP")

        # Also test explicit .jpg thumbnail & .jpg sheet via CLI
        job_jpg = self._base_job(shots=shot, out_name="fmt_jpg.mp4", clean_name=None)
        job_jpg["render_mode"] = "code_motion"
        job_jpg["output_spec"]["preview_thumbnail_relpath"] = "outputs/custom_thumb.jpg"
        job_jpg["output_spec"]["preview_sheet_relpath"] = "outputs/custom_sheet.jpg"
        (self.ws / "jobs" / "fmt_jpg.json").write_text(json.dumps(job_jpg), encoding="utf-8")
        proc_j = _run_avs(
            "hybrid-render",
            "--workspace",
            str(self.ws),
            "--job",
            "jobs/fmt_jpg.json",
            "--receipt",
            "outputs/rec_fmt_jpg.json",
        )
        self.assertEqual(proc_j.returncode, 0, proc_j.stderr)
        jpg_thumb = (self.ws / "outputs" / "custom_thumb.jpg").read_bytes()
        jpg_sheet = (self.ws / "outputs" / "custom_sheet.jpg").read_bytes()
        self.assertTrue(jpg_thumb.startswith(b"\xff\xd8\xff"))
        self.assertTrue(jpg_sheet.startswith(b"\xff\xd8\xff"))


if __name__ == "__main__":
    unittest.main()
