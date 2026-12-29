"""Tests for Pillow RGBA dynamic bilingual lyrics overlay (M4)."""

from __future__ import annotations

import unittest
from unittest import mock

import numpy as np

from avs.contracts import ContractError
from avs.lyrics_overlay import (
    LyricOverlayEngine,
    has_ffmpeg_libass,
    require_lyrics_backend,
    resolve_font_spec,
)


def _sample_lines() -> list[dict]:
    return [
        {
            "index": 1,
            "id": "lyr_001",
            "start_ms": 500,
            "end_ms": 3500,
            "start_frame": 12,
            "end_frame": 84,
            "text": "星河落入深夜静谧的窗台，我们沿着节拍奔赴黎明",
            "translation": "Starlight falls onto the quiet midnight windowsill as we chase the dawn on beat",
        },
        {
            "index": 2,
            "id": "lyr_002",
            "start_ms": 4000,
            "end_ms": 7000,
            "start_frame": 96,
            "end_frame": 168,
            "text": "心跳与鼓点在城市夜空中同步共振",
            "translation": "Heartbeats resonate in sync with the drums across the neon skyline",
        },
    ]


def _base_spec(**overrides) -> dict:
    spec = {
        "mode": "overlay_layer",
        "font_family": "PingFang SC",
        "font_asset_id": None,
        "font_size_px": 44,
        "safe_margin_ratio": {"horizontal": 0.08, "vertical": 0.08},
        "position": "bottom_center",
        "colors": {
            "primary_hex": "#FFFFFF",
            "secondary_hex": "#C8DCFF",
            "outline_hex": "#0B1020",
            "outline_width_px": 3.0,
            "shadow_opacity": 0.65,
        },
        "animation": "fade",
        "bilingual_layout": "stacked_below",
        "translation_scale": 0.72,
    }
    spec.update(overrides)
    return spec


class LyricsOverlayTests(unittest.TestCase):
    def test_font_resolver_discovers_cjk_font_on_macos(self) -> None:
        path, idx, name = resolve_font_spec("PingFang SC")
        self.assertIsNotNone(path)
        self.assertGreaterEqual(idx, 0)
        self.assertTrue(name)

    def test_ass_burnin_fails_closed_when_libass_unavailable(self) -> None:
        with mock.patch("avs.lyrics_overlay.has_ffmpeg_libass", return_value=False):
            with self.assertRaises(ContractError) as ctx:
                require_lyrics_backend("ass_burnin")
            self.assertEqual(ctx.exception.code, "libass_unavailable")
            with self.assertRaises(ContractError) as ctx2:
                LyricOverlayEngine(
                    width=1920,
                    height=1080,
                    fps=24,
                    lyrics_lines=_sample_lines(),
                    overlay_spec=_base_spec(mode="ass_burnin"),
                )
            self.assertEqual(ctx2.exception.code, "libass_unavailable")

    def test_portrait_9x16_wraps_long_bilingual_lines_inside_safe_margin(self) -> None:
        engine = LyricOverlayEngine(
            width=1080,
            height=1920,
            fps=24,
            lyrics_lines=_sample_lines(),
            overlay_spec=_base_spec(font_size_px=46),
        )
        report = engine.evaluate_safe_margins()
        self.assertTrue(report["checked"])
        self.assertEqual(report["mode"], "overlay_layer")
        self.assertTrue(report["pass"], report)
        self.assertGreaterEqual(report["min_horizontal_margin_ratio"], 0.08)
        self.assertGreaterEqual(report["min_vertical_margin_ratio"], 0.08)
        self.assertEqual(report["overflow_line_ids"], [])
        # Verify wrapping produced multiple rows for long line on 1080px canvas
        self.assertGreater(len(engine.laid_out[0].rows), 2)
        # Verify word spaces are preserved across wrapped English rows
        eng_rows = [r.text for r in engine.laid_out[0].rows if r.is_translation]
        self.assertTrue(eng_rows)
        self.assertIn("Starlight falls", " ".join(eng_rows))

    def test_all_animations_and_bilingual_layouts_composite_cleanly(self) -> None:
        base_frame = np.full((360, 640, 3), 40, dtype=np.uint8)
        for anim in ("none", "fade", "slide_up", "karaoke_fill", "word_pop", "typewriter"):
            for layout in ("stacked_below", "stacked_above", "side_by_side", "none"):
                with self.subTest(anim=anim, layout=layout):
                    engine = LyricOverlayEngine(
                        width=640,
                        height=360,
                        fps=24,
                        lyrics_lines=_sample_lines()[:1],
                        overlay_spec=_base_spec(
                            font_size_px=22,
                            animation=anim,
                            bilingual_layout=layout,
                        ),
                    )
                    # Inactive frame remains untouched
                    inactive = engine.composite_on_rgb(base_frame, frame_idx=0)
                    self.assertTrue(np.array_equal(inactive, base_frame))
                    # Active frame modifies pixels
                    active = engine.composite_on_rgb(base_frame, frame_idx=24)
                    self.assertEqual(active.shape, base_frame.shape)
                    self.assertFalse(np.array_equal(active, base_frame))

    def test_overflow_detection_flags_oversized_unbreakable_text(self) -> None:
        lines = [
            {
                "index": 1,
                "id": "lyr_overflow",
                "start_ms": 0,
                "end_ms": 2000,
                "start_frame": 0,
                "end_frame": 48,
                "text": "SUPERLONGUNBREAKABLETOKENWITHOUTANYSPACESORBREAKS1234567890",
                "translation": None,
            }
        ]
        engine = LyricOverlayEngine(
            width=640,
            height=360,
            fps=24,
            lyrics_lines=lines,
            overlay_spec=_base_spec(
                font_size_px=64,
                safe_margin_ratio={"horizontal": 0.15, "vertical": 0.10},
            ),
        )
        report = engine.evaluate_safe_margins()
        self.assertFalse(report["pass"])
        self.assertIn("lyr_overflow", report["overflow_line_ids"])

    def test_none_mode_skips_safe_margin_check(self) -> None:
        engine = LyricOverlayEngine(
            width=640,
            height=360,
            fps=24,
            lyrics_lines=_sample_lines(),
            overlay_spec={"mode": "none"},
        )
        report = engine.evaluate_safe_margins()
        self.assertEqual(report["mode"], "none")
        self.assertFalse(report["checked"])
        self.assertIsNone(report["pass"])
        _ = has_ffmpeg_libass()  # smoke probe returns bool


if __name__ == "__main__":
    unittest.main()
