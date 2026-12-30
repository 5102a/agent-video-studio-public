"""Real, offline MP4 conformance tests for the hybrid compositor."""
from __future__ import annotations

import json
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from avs import ingest_normalizer as ingest
from avs import media
from avs.contracts import ContractError, hybrid_plan_stamp
from avs.hybrid_render import _finish_encoder, _start_mp4_encoder, _verify_encoded_video


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.ws = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.ws / "asset.mp4"

    def make_clip(self, source, filters="null"):
        media._run(
            "ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i", source,
            "-vf", filters, "-fps_mode", "passthrough", "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", str(self.path),
        )

    def read(self, indices, fps=24, budget=8 << 20, **kwargs):
        shot = {"shot_id": "clip", "fit": "cover", **kwargs}
        return list(ingest.clip_frames(
            self.path, shot, indices, width=160, height=90, fps=fps,
            temp_dir=self.ws, budget_bytes=budget,
        ))

    def test_cfr_portrait_landscape_and_anamorphic_bounds(self):
        for size, rate, sar, extent in [
            ("1280x720", 16, "1", (160, 90)),
            ("720x1280", 25, "1", (50, 90)),
            ("1024x576", 30, "1", (160, 90)),
            ("1920x1080", 24, "1", (160, 90)),
            ("1080x1920", 30, "1", (50, 90)),
            ("720x576", 25, "16/15", (120, 90)),
            ("320x180", 16, "2", (160, 46)),
        ]:
            with self.subTest(size=size, fps=rate, sar=sar):
                self.make_clip(f"color=white:s={size}:r={rate}:d=1", f"setsar={sar}")
                for fps in (24, 30):
                    self.assertEqual(ingest.count_frames(self.path, fps), fps)
                    full, = self.read([fps - 1], fps)
                    self.assertEqual(full.shape, (90, 160, 3))
                    self.assertGreaterEqual(full.min(), 235)
                    padded, = self.read([0], fps, fit="contain")
                    w, h = extent
                    x, y = (160 - w) // 2, (90 - h) // 2
                    mask = np.zeros((90, 160), bool)
                    mask[y:y + h, x:x + w] = True
                    np.testing.assert_array_equal(padded[:, :, 0] >= 235, mask)
                    self.assertFalse(padded[~mask].any())

    def test_cover_preserves_center_and_contain_preserves_edges(self):
        self.make_clip(
            "color=white:s=320x90:r=24:d=1",
            "drawbox=x=0:y=0:w=80:h=90:c=red:t=fill,"
            "drawbox=x=240:y=0:w=80:h=90:c=blue:t=fill",
        )
        cropped, = self.read([0])
        self.assertGreater(cropped[:, 2:-2].min(), 240)
        padded, = self.read([0], fit="contain")
        self.assertGreater(padded[45, 5, 0], 220)
        self.assertGreater(padded[45, -5, 2], 220)
        self.assertFalse(padded[:22].any())
        self.assertFalse(padded[-22:].any())

    def test_vfr_uses_timestamps_and_last_packet_duration(self):
        # Retain the last frame so the source duration remains exactly one second.
        self.make_clip("testsrc2=s=1024x576:r=30:d=1", "select='lt(n,10)+mod(n,2)'")
        pts = json.loads(media._run(
            "ffprobe", "-show_entries", "frame=pts", "-of", "json", str(self.path),
        ))["frames"]
        self.assertGreater(len(set(np.diff([s["pts"] for s in pts]))), 1)
        for fps in (24, 30):
            self.assertEqual(ingest.count_frames(self.path, fps), fps)
            frames = self.read(list(range(fps)), fps)
            self.assertEqual(len(frames), fps)
            self.assertFalse(np.array_equal(frames[0], frames[-1]))
            np.testing.assert_array_equal(self.read([fps - 1], fps)[0], frames[-1])
            if fps == 30:
                np.testing.assert_array_equal(frames[11], frames[12])
                self.assertFalse(np.array_equal(frames[12], frames[13]))

    def test_trim_speed_and_replay_are_exact_on_decoded_pixels(self):
        self.make_clip("nullsrc=s=160x90:r=24:d=1", "geq=lum='30+8*N':cb=128:cr=128")
        reference = self.read(list(range(24)))
        self.assertTrue(np.all(np.diff([int(f[0, 0, 0]) for f in reference]) > 0))
        for policy, speed, end, expected in [
            ("once", 1, 20, [3, 4, 5, 6]),
            ("once", 0.5, 6, [3, 3, 4, 4, 5, 5]),
            ("once", 2, 8, [3, 5, 7]),
            ("once", 0.25, 4, [3, 3, 3, 3]),
            ("once", 4, None, [3, 7, 11, 15, 19, 23]),
            ("loop", 1, 6, [3, 4, 5, 3, 4, 5, 3]),
            ("loop", 2, 8, [3, 5, 7, 3, 5, 7]),
            ("ping_pong", 1, 6, [3, 4, 5, 4, 3, 4, 5]),
            ("ping_pong", 1, 4, [3, 3, 3, 3]),
            ("hold_last", 1, 6, [3, 4, 5, 5, 5, 5]),
        ]:
            with self.subTest(policy=policy, speed=speed, end=end):
                shot = {
                    "shot_id": "s",
                    "in_frame": 3,
                    "out_frame": end,
                    "speed": speed,
                    "loop_policy": policy,
                }
                indices = ingest.frame_indices(shot, 24, len(expected))
                self.assertEqual(indices, expected)
                actual = self.read(indices)
                for frame, i in zip(actual, expected, strict=True):
                    np.testing.assert_array_equal(frame, reference[i])
        with self.assertRaisesRegex(ContractError, "budget"):
            self.read([0, 1, 0], budget=1)
        self.assertEqual(list(self.ws.iterdir()), [self.path])

    def test_bounded_grade_and_black_matte(self):
        self.make_clip("color=c=0x604030:s=160x180:r=24:d=1")

        def sample(**grade):
            frame, = self.read([1], fit="contain", color_grade=grade)
            self.assertFalse(frame[:, :40].any())
            return frame[45, 80].astype(int)

        base = sample()
        np.testing.assert_array_equal(sample(tint_hex=None, contrast=1, exposure_ev=0), base)
        np.testing.assert_allclose(sample(exposure_ev=1), 2 * base, atol=1)
        self.assertLess(np.ptp(sample(saturation=0)), 3)
        self.assertLess(sample(contrast=1.5).mean(), base.mean())
        tinted = sample(tint_hex="#FF0000")
        self.assertEqual(tinted[0], base[0])
        self.assertTrue((tinted[1:] < base[1:]).all())

    def test_raw_golden_digests_role_vectors_and_muxer_tags(self):
        # Raw file digests of golden_hybrid_render_job.v1.json and
        # golden_music_timeline.v1.json. No machine-specific fixture path.
        digests = {
            "job": "0b01dfb0e9ded7fcdd1a4e66908123970d860857b1f2c2a08adeb9389b72164d",
            "music_timeline": "30a0224df0b5a0f0c9d3677c9c86d66cb655bff94d07a4c0e10290e0c0b20eac",
            "audio": "05045248105521fdf69ef14b62791b7a9f3b862e5e1a35daa46eae142b16fde7",
        }
        expected = {
            "final_mv": "avs-hybrid-v1:8b930830e4c45e19dbb547f70550d42251aae78a8c76748179890ecfd7992651",
            "clean_mv": "avs-hybrid-v1:833eba44bd7a082ed769a60e57065c84fe4498eec5c5cb6f78cce7583bab9f17",
        }
        audio = self.ws / "mux_test.wav"
        with wave.open(str(audio), "wb") as wav:
            wav.setparams((2, 2, 48000, 0, "NONE", ""))
            wav.writeframes(bytes(2 * 2 * 4000))
        for role, stamp in expected.items():
            self.assertEqual(hybrid_plan_stamp(role, digests), stamp)
            path = self.ws / f"{role}.mp4"
            proc, err = _start_mp4_encoder(
                output_path=path, audio_path=audio, width=160, height=90, fps=24,
                total_frames=2, crf=18, audio_bitrate_kbps=192, plan_stamp=stamp,
            )
            proc.stdin.write(bytes(160 * 90 * 3 * 2))
            _finish_encoder(proc, err, role)
            _verify_encoded_video(path, stamp, fps=24, frames=2)
            tag = media._run("ffprobe", "-show_entries", "format_tags=comment",
                             "-of", "default=nw=1:nk=1", str(path)).strip()
            self.assertEqual(tag, stamp.encode())
        self.assertNotIn(hybrid_plan_stamp("shot_clip", digests), expected.values())
        with self.assertRaises(ContractError) as caught:
            _verify_encoded_video(self.ws / "clean_mv.mp4", expected["final_mv"], fps=24, frames=2)
        self.assertEqual(caught.exception.code, "plan_stamp_mismatch")
