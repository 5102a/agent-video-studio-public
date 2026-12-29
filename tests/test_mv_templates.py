"""Tests for Mode B 14-template deterministic MV visual engine (M3)."""

from __future__ import annotations

import hashlib
import unittest

import numpy as np
from PIL import Image

from avs.contracts import TEMPLATE_ALLOWLIST, ContractError
from avs.mv_templates import TEMPLATE_CATALOG_VERSION, list_templates, render_template_frame


def _make_sample_plate() -> Image.Image:
    yy = np.linspace(40, 220, 360, dtype=np.uint8)[:, None]
    xx = np.linspace(30, 210, 640, dtype=np.uint8)[None, :]
    r = np.broadcast_to(xx, (360, 640))
    g = np.broadcast_to(yy, (360, 640))
    b = np.full((360, 640), 140, dtype=np.uint8)
    return Image.fromarray(np.stack([r, g, b], axis=-1), mode="RGB")


class MvTemplatesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plate = _make_sample_plate()
        self.audio_state = {
            "rms": 0.62,
            "onset": 0.78,
            "beat_pulse": 0.85,
            "low": 0.72,
            "mid": 0.55,
            "high": 0.44,
        }

    def test_catalog_contains_exact_14_templates(self) -> None:
        self.assertEqual(TEMPLATE_CATALOG_VERSION, "1.0.0")
        catalog = list_templates()
        self.assertEqual(len(catalog), 14)
        self.assertEqual(tuple(row["template_id"] for row in catalog), TEMPLATE_ALLOWLIST)

    def test_reject_non_allowlisted_template(self) -> None:
        with self.assertRaises(ContractError) as ctx:
            render_template_frame(
                "custom.exec_code",
                width=320,
                height=180,
                frame_idx=0,
                shot_len=24,
                params={"palette": ["#112233", "#445566"], "seed": 1},
            )
        self.assertEqual(ctx.exception.code, "unknown_template_id")

    def test_all_14_templates_random_seek_determinism_and_motion(self) -> None:
        params = {
            "palette": ["#141E38", "#355C9A", "#7BDFF2", "#F7EDE2"],
            "seed": 77,
            "motion_intensity": 1.0,
            "density": 0.65,
            "speed": 1.1,
            "grain": 0.0,
            "vignette": 0.2,
            "audio_reactive": {"enabled": True, "source": "rms", "gain": 1.0},
            "camera": {"motion": "push_in", "amount": 0.12},
            "title_text": "MIDNIGHT SIGNAL",
            "subtitle_text": "PHASE 1 DEMO",
        }
        for tid in TEMPLATE_ALLOWLIST:
            with self.subTest(template_id=tid):
                # Render out-of-order frames twice and assert exact pixel SHA-256 identity
                f17_a = render_template_frame(
                    tid,
                    width=320,
                    height=180,
                    frame_idx=17,
                    shot_len=48,
                    params=params,
                    audio_state=self.audio_state,
                    plate_image=self.plate,
                )
                f03_a = render_template_frame(
                    tid,
                    width=320,
                    height=180,
                    frame_idx=3,
                    shot_len=48,
                    params=params,
                    audio_state=self.audio_state,
                    plate_image=self.plate,
                )
                f17_b = render_template_frame(
                    tid,
                    width=320,
                    height=180,
                    frame_idx=17,
                    shot_len=48,
                    params=params,
                    audio_state=self.audio_state,
                    plate_image=self.plate,
                )
                self.assertEqual(f17_a.shape, (180, 320, 3))
                self.assertEqual(f17_a.dtype, np.uint8)
                h1 = hashlib.sha256(f17_a.tobytes()).hexdigest()
                h2 = hashlib.sha256(f17_b.tobytes()).hexdigest()
                self.assertEqual(h1, h2, f"{tid} not bit-deterministic across random seek")

                # Must animate (non-frozen) and remain safely non-black
                mad = float(np.mean(np.abs(f17_a.astype(np.float32) - f03_a.astype(np.float32))))
                self.assertGreater(mad, 0.5, f"{tid} appears static (MAD={mad})")
                mean_luma = float(np.mean(f17_a))
                self.assertGreater(mean_luma, 18.0, f"{tid} too dark (luma={mean_luma})")

    def test_full_hd_16x9_and_9x16_dimensions(self) -> None:
        params = {
            "palette": ["#162447", "#1F4068", "#E43F5A"],
            "seed": 9,
            "grain": 0.0,
        }
        for tid in ("atmos.starfield_drift", "rhythm.spectrum_bars", "typo.kinetic_title", "plate.ken_burns_image"):
            for w, h in ((1920, 1080), (1080, 1920)):
                frame = render_template_frame(
                    tid,
                    width=w,
                    height=h,
                    frame_idx=10,
                    shot_len=48,
                    params=params,
                    audio_state=self.audio_state,
                    plate_image=self.plate,
                )
                self.assertEqual(frame.shape, (h, w, 3))


if __name__ == "__main__":
    unittest.main()
