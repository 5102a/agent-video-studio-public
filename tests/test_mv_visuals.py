"""Regression coverage for the offline MV stages, captions and portrait raster."""

import unittest
from fractions import Fraction
from itertools import combinations

import numpy as np
from PIL import Image, ImageDraw

from avs.contracts import effective_lyrics_overlay
from avs.hybrid_render import _build_audio_states
from avs.lyrics_overlay import LyricOverlayEngine
from avs.mv_eval_flash import Flash, luma
from avs.mv_eval_l0 import Ledger
from avs.mv_eval_lyrics import Lyrics, area
from avs.mv_eval_score import MAP
from avs.mv_eval_visual import edge, hist, reduce_frame, small_region, tv
from avs.mv_templates import render_template_frame

STAGES = (
    "rhythm.spectrum_bars",
    "typo.lyric_focus",
    "rhythm.geometric_tunnel",
    "plate.ken_burns_image",
)
PARAMS = {"palette": ["#11213F", "#6347BC", "#67D9FE"], "seed": 363}
RASTERS = ((1920, 1080), (1080, 1920))


def timeline(fps):
    curve = [float(i % 2) for i in range(64)]
    return {
        "timing": {"fps": fps, "total_frames": 2 * fps},
        "energy_curve": {
            "step_ms": 50,
            "values": curve,
            "band_energy": {"low": curve, "mid": curve[::-1], "high": [0.3] * 64},
        },
        "beats": [{"time_ms": t} for t in range(0, 2000, 500)],
    }


def plate():
    im = Image.new("RGB", (2048, 2048), (43, 83, 90))
    draw = ImageDraw.Draw(im)
    for x in range(0, im.width, 62):
        draw.rectangle((x, 0, x + 29, im.height), (69, 106, 120))
    return im


class VisualTests(unittest.TestCase):
    def test_default_bilingual_layout_contrast_and_coverage(self):
        for w, h in RASTERS:
            for fps in (24, 30):
                with self.subTest(w=w, fps=fps):
                    line = {
                        "id": "a",
                        "start_frame": 0,
                        "end_frame": fps,
                        "text": "H",
                        "translation": "High tide",
                    }
                    engine = LyricOverlayEngine(
                        width=w,
                        height=h,
                        fps=fps,
                        lyrics_lines=[line],
                        overlay_spec=effective_lyrics_overlay({}),
                    )
                    item = engine.laid_out[0]
                    self.assertTrue(engine.evaluate_safe_margins()["pass"])
                    self.assertGreaterEqual(item.font_size, 60)
                    self.assertLess(area(item.union_bbox) / (w * h), 0.16)
                    self.assertTrue(item.rows[1].is_translation)
                    # Exercise both cases: visual legibility over a white
                    # source and A09 against the untouched template raster.
                    light = np.full((h, w, 3), 255, np.uint8)
                    card = engine.composite_on_rgb(light, fps // 2)
                    l, t, r, b = item.union_bbox
                    self.assertLess(luma(card[t + 6, (l + r) // 2]), 0.05)
                    self.assertGreater(luma(card[t:b, l:r]).max(), 0.90)
                    bg = render_template_frame(
                        STAGES[0],
                        width=w,
                        height=h,
                        frame_idx=fps // 2,
                        shot_len=fps,
                        params=PARAMS,
                        audio_state={"fps": fps},
                    )
                    final = engine.composite_on_rgb(bg, fps // 2)
                    # The solid vertical stroke of H is measured from the actual mask.
                    x, y, u, v = item.rows[0].bbox
                    mask = luma(final[y:v, x:u]) > 0.85
                    core = np.lib.stride_tricks.sliding_window_view(mask, (5, 3)).all((2, 3))
                    r, c = np.argwhere(core)[0]
                    stroke = [x + c, y + r, x + c + 3, y + r + 5]
                    bundle = {
                        "protocol": {"target_duration_ms": 1000},
                        "exceptions": [],
                        "shots": [],
                        "ui_regions": [],
                        "protected_regions": [
                            {"start_ms": 0, "end_ms": 1000, "box": [0, 0, 10, 10]}
                        ],
                        "lyrics": {
                            "lines": [
                                {
                                    "id": "a",
                                    "text": "H",
                                    "graphemes": ["H"],
                                    "start_ms": 0,
                                    "end_ms": 1000,
                                    "read_start_ms": 0,
                                    "read_end_ms": 1000,
                                }
                            ],
                            "layouts": [
                                {
                                    "line_id": "a",
                                    "text": "H",
                                    "start_frame": 0,
                                    "end_frame": fps,
                                    "plate": item.union_bbox,
                                    "plate_alpha": 247 / 255,
                                    "alpha": 1,
                                    "glyphs": [stroke],
                                    "baseline": [x, y],
                                    "planned_baseline": [x, y],
                                }
                            ],
                        },
                    }
                    log = Ledger(bundle)
                    measure = Lyrics(log, bundle, (w, h))
                    measure.frame(fps // 2, 500, 540, final, bg, 5)
                    atoms = {a["id"]: a for a in measure.finish("cpu")}
                    self.assertGreaterEqual(atoms["A09"]["raw_value"], 7)
                    self.assertGreaterEqual(atoms["A09"]["normalized_0_100"], 90)
                    self.assertLess(atoms["U03"]["raw_value"], 0.16)
                    self.assertFalse(log.events)
                    self.assertEqual(log.observed["G06"]["overflow_px"], 0)

    def test_wrapped_glass_and_fade(self):
        for w, h in RASTERS:
            engine = LyricOverlayEngine(
                width=w,
                height=h,
                fps=30,
                overlay_spec={},
                lyrics_lines=[
                    {
                        "id": "x",
                        "text": "月光洒落远处的山谷" * 3,
                        "translation": "A long night along the shoreline " * 3,
                        "start_frame": 15,
                        "end_frame": 90,
                    }
                ],
            )
            box = engine.laid_out[0].union_bbox
            self.assertLess(area(box) / (w * h), 0.16)
            self.assertTrue(engine.evaluate_safe_margins()["pass"])
            alphas = [
                engine.render_full_rgba_frame(i).getchannel("A").getextrema()[1]
                for i in range(10, 21)
            ]
            self.assertEqual(alphas, sorted(alphas))
            self.assertEqual((alphas[0], alphas[-1]), (0, 255))
            self.assertLess(max(np.diff(alphas)), 64)

    def test_sharpness_and_separation(self):
        art = plate()
        for w, h in RASTERS:
            samples = []
            for tid in STAGES:
                rgb = render_template_frame(
                    tid,
                    width=w,
                    height=h,
                    frame_idx=175,
                    shot_len=450,
                    params=PARAMS,
                    plate_image=art,
                )
                full = [0, 0, w, h]
                reduced = reduce_frame(rgb, full)
                self.assertEqual(reduced.shape, (h // 6, w // 6, 3))
                samples.append(hist(reduced))
                focus = [w // 2 - 216, round(0.32 * h), w // 2 + 216, round(0.55 * h)]
                subject = small_region(reduced, full, focus)
                strength = edge(subject @ np.array([0.2126, 0.7152, 0.0722]))
                self.assertGreaterEqual(MAP["A06"](strength), 60, (w, tid, strength))
            for a, b in combinations(samples, 2):
                self.assertGreater(tv(a, b), 0.15)

    def test_opening_card_timing_and_bounds(self):
        for w, h in RASTERS:
            for fps in (24, 30):

                def scene(frame, title, *, width=w, height=h, rate=fps):
                    params = {**PARAMS, "grain": 0, "vignette": 0}
                    if title:
                        params.update(title_text="MIDNIGHT SIGNAL", subtitle_text="AFTERGLOW")
                    return render_template_frame(
                        STAGES[2],
                        width=width,
                        height=height,
                        frame_idx=frame,
                        shot_len=5 * rate,
                        params=params,
                        audio_state={"fps": rate},
                    )

                on, off = scene(fps, True), scene(fps, False)
                ys, xs = np.nonzero(np.any(on != off, axis=2))
                self.assertGreaterEqual(xs.min(), 0.05 * w)
                self.assertLess(xs.max(), 0.95 * w)
                self.assertGreaterEqual(ys.min(), 0.08 * h)
                self.assertLess(ys.max(), 0.88 * h)
                self.assertLess((np.ptp(xs) + 1) * (np.ptp(ys) + 1) / (w * h), 0.16)
                self.assertGreater(luma(on).max(), 0.95)
                np.testing.assert_array_equal(scene(4 * fps, True), scene(4 * fps, False))

    def test_flash_counter_and_audio_drive(self):
        art = plate().resize((360, 360))
        for fps in (24, 30):
            states = _build_audio_states(timeline(fps))
            self.assertLess(np.max(np.abs(np.diff([a["low"] for a in states]))), 0.3)
            np.testing.assert_allclose(
                [a["track_progress"] for a in states], np.linspace(0, 1, fps * 2)
            )
            self.assertTrue(np.all(np.diff([a["travel"] for a in states]) > 0))
            self.assertNotEqual(states[1]["low"], states[1]["mid"])
            for tid in STAGES:
                with self.subTest(tid=tid, fps=fps):
                    check = Flash()
                    for i, state in enumerate(states):
                        rgb = render_template_frame(
                            tid,
                            width=320,
                            height=180,
                            frame_idx=i,
                            shot_len=2 * fps,
                            params=PARAMS,
                            plate_image=art,
                            audio_state=state,
                        )
                        check.frame(Fraction(i, fps), rgb)
                    self.assertFalse(check.unknown)
                    for counter in (check.general, check.general_area, check.red, check.red_area):
                        self.assertLessEqual(counter.maximum, 1)

    def test_default_motion_survives_qa_thumbnail(self):
        # A moving detail may vanish entirely in the renderer's 48px scan.
        # Sample consecutive pairs throughout a long shot without lyrics,
        # transitions, drift or any other extra source of movement.
        for w, h, fps in ((320, 180, 30), (180, 320, 24)):
            art = plate().resize((2 * w, 2 * h))
            for tid in STAGES:
                motions = [None]
                if tid == STAGES[-1]:
                    motions.extend(("push_in", "pull_out", "pan_left", "pan_right"))
                for motion in motions:
                    with self.subTest(tid=tid, motion=motion, fps=fps):
                        params = PARAMS.copy()
                        if motion:
                            params["camera"] = {"motion": motion, "amount": 0.014}
                        steps = []
                        for start in range(0, 5 * fps, fps // 2):
                            pair = []
                            for i in (start, start + 1):
                                rgb = render_template_frame(
                                    tid,
                                    width=w,
                                    height=h,
                                    frame_idx=i,
                                    shot_len=5 * fps,
                                    params=params,
                                    plate_image=art,
                                    audio_state={"fps": fps},
                                )
                                thumb = (
                                    Image.fromarray(rgb)
                                    .convert("L")
                                    .resize((48, 48), Image.Resampling.BOX)
                                )
                                pair.append(np.asarray(thumb, dtype="f"))
                            steps.append(np.abs(pair[1] - pair[0]).mean())
                        for i in range(len(steps) - 3):
                            self.assertGreater(max(steps[i : i + 4]), 0.5)

    def test_sleeve_progress_does_not_restart_at_a_cut(self):
        for fps in (24, 30):
            states = _build_audio_states(timeline(fps))
            line = []
            for i in (0, fps - 1, fps):
                frame = render_template_frame(
                    "typo.lyric_focus",
                    width=640,
                    height=360,
                    frame_idx=i % fps,
                    shot_len=fps,
                    params=PARAMS,
                    audio_state=states[i],
                )
                y = int(360 - 1.5 * 0.062 * 360)
                line.append(frame[y, 160:240].mean())
            self.assertGreater(line[1], line[0] + 40)
            self.assertAlmostEqual(line[2], line[1], delta=5)

    def test_ken_burns_subpixel_direction_and_aliases(self):
        ramp = np.tile(np.arange(256, dtype=np.uint8), (144, 1))
        art = Image.fromarray(ramp).convert("RGB")

        def camera(motion, i):
            return render_template_frame(
                STAGES[-1],
                width=256,
                height=144,
                frame_idx=i,
                shot_len=900,
                params={**PARAMS, "camera": {"motion": motion, "amount": 0.2}, "vignette": 0},
                plate_image=art,
            )

        for a, b in (("push_in", "zoom_in"), ("pull_out", "zoom_out")):
            np.testing.assert_array_equal(camera(a, 300), camera(b, 300))
        for direction, sign in (("pan_left", -1), ("pan_right", 1)):
            self.assertGreater(
                sign * (camera(direction, 899).mean() - camera(direction, 0).mean()), 20
            )
        self.assertGreater(camera("push_in", 899)[:, 0].mean(), camera("push_in", 0)[:, 0].mean())
        # A one-code-per-pixel ramp quantizes tiny shifts away in 8-bit RGB.
        # Resolve them on a sharp edge where an integer crop would hold still.
        art.paste((255, 255, 255), (36, 0, 80, 144))
        self.assertFalse(np.array_equal(camera("push_in", 450), camera("push_in", 451)))
