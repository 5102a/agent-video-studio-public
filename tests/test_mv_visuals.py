"""Regression coverage for the offline MV stages, captions and portrait raster."""

import unittest
from fractions import Fraction
from itertools import combinations
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from avs.contracts import effective_lyrics_overlay
from avs.hybrid_render import _build_audio_states
from avs.lyrics_overlay import LyricOverlayEngine
from avs.mv_eval_flash import Flash, luma
from avs.mv_eval_l0 import Ledger
from avs.mv_eval_lyrics import Lyrics, area
from avs.mv_eval_score import MAP
from avs.mv_eval_visual import edge, hist, reduce_frame, small_region, tv
from avs.mv_templates import render_template_frame
from avs.mv_templates._base import StageExposure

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
    def test_sidecar_tiles_only_the_painted_fill(self):
        for w, h in RASTERS:
            for translation in (None, "Over the bridge"):
                with self.subTest(width=w, translation=translation):
                    source = {
                        "id": "L01",
                        "text": "末班车驶过桥",
                        "translation": translation,
                        "start_ms": 1001,
                        "end_ms": 4999,
                        "start_frame": 30,
                        "end_frame": 150,
                    }
                    spec = effective_lyrics_overlay({})
                    spec["colors"].update(
                        secondary_hex="#FFFFFF", outline_hex="#000000", outline_width_px=6
                    )
                    engine = LyricOverlayEngine(
                        width=w, height=h, fps=30, lyrics_lines=[source], overlay_spec=spec
                    )
                    doc = engine.export_layouts()
                    self.assertEqual(
                        set(doc), {"schema_version", "width", "height", "fps", "lines"}
                    )
                    self.assertEqual(doc["schema_version"], "avs.lyrics_layouts.v1")
                    self.assertEqual((doc["width"], doc["height"], doc["fps"]), (w, h, 30))
                    (row,) = doc["lines"]
                    self.assertEqual(
                        set(row), {"line_id", "text", "start_ms", "end_ms", "plate", "glyphs"}
                    )
                    self.assertEqual((row["line_id"], row["text"]), ("L01", source["text"]))
                    self.assertEqual((row["start_ms"], row["end_ms"]), (1001, 4999))
                    patch = engine.render_full_rgba_frame(72)
                    self.assertEqual(row["plate"], list(patch.getbbox()))
                    l, t, r, b = row["plate"]
                    self.assertTrue(0 <= l < r <= w and 0 <= t < b <= h)
                    self.assertLess(area(row["plate"]) / (w * h), 0.16)
                    # Independently reconstruct only the white foreground at
                    # its true origin. A container or a stroke cannot pass.
                    mask = Image.new("L", (r - l, b - t))
                    item = engine.laid_out[0]
                    for part in item.rows:
                        font = engine.secondary_font if part.is_translation else engine.primary_font
                        ImageDraw.Draw(mask).text(
                            (part.x - l, part.y - t),
                            part.text,
                            font=font,
                            fill=255,
                            stroke_width=int(font.size <= 56),
                        )
                    fill = np.asarray(mask.filter(ImageFilter.GaussianBlur(0.56))) >= 230
                    measured = np.zeros_like(fill, dtype=int)
                    self.assertTrue(row["glyphs"])
                    for box in row["glyphs"]:
                        self.assertTrue(all(type(value) is int for value in box))
                        x, y, u, v = box
                        self.assertTrue(l <= x < u <= r and t <= y < v <= b)
                        self.assertGreater(min(u - x, v - y), 2)
                        self.assertTrue(fill[y - t : v - t, x - l : u - l].all())
                        measured[y - t + 1 : v - t - 1, x - l + 1 : u - l - 1] += 1
                    cores = np.lib.stride_tricks.sliding_window_view(fill, (3, 3)).all((2, 3))
                    np.testing.assert_array_equal(measured[1:-1, 1:-1], cores)
                    self.assertTrue(
                        (np.asarray(patch.crop(row["plate"]))[measured > 0, :3] >= 229).all()
                    )
                    for part in item.rows:
                        self.assertTrue(measured[part.bbox[1] - t : part.bbox[3] - t].any())

    def test_sidecar_requires_overlay_and_nonblank_cues(self):
        cue = {"id": "a", "text": "Test", "start_frame": 0, "end_frame": 30}
        for mode, lines in (
            ("none", [cue]),
            ("overlay_layer", []),
            ("overlay_layer", [dict(cue, text="  ")]),
        ):
            engine = LyricOverlayEngine(
                width=1920, height=1080, fps=30, lyrics_lines=lines, overlay_spec={"mode": mode}
            )
            self.assertIsNone(engine.export_layouts())
        with patch("avs.lyrics_overlay.has_ffmpeg_libass", return_value=True):
            engine = LyricOverlayEngine(
                width=1920,
                height=1080,
                fps=30,
                lyrics_lines=[cue],
                overlay_spec={"mode": "ass_burnin"},
            )
            self.assertIsNone(engine.export_layouts())

    def test_stage_exposure_restarts_at_each_shot(self):
        black = np.zeros((8, 12, 3), dtype="uint8")
        white = np.full_like(black, 255)
        for photo, bound in ((False, 0.06), (True, 0.04)):
            limiter = StageExposure()
            previous = limiter.apply(black, plate=photo)
            for target in [white] * 120 + [black] * 120:
                frame = limiter.apply(target, plate=photo)
                self.assertLess(np.abs(luma(frame) - luma(previous)).max(), bound)
                previous = frame
            np.testing.assert_array_equal(StageExposure().apply(white, plate=photo), white)

    def test_low_gain_stages_with_fast_envelopes(self):
        # Same slow speed and very fine grain as the production presets.
        # The source envelope alternates between zero and full scale.
        setups = (
            ("rhythm.spectrum_bars", 0.02, 0.72, 0.23, "static"),
            ("rhythm.pulse_rings", 0.02, 0.72, 0.17, "static"),
            ("rhythm.geometric_tunnel", 0.01, 1.08, 0.31, "push_in"),
            ("typo.lyric_focus", 0.015, 0.55, 0.15, "static"),
            ("plate.ken_burns_image", 0.055, 0.65, 0.19, "pan_right"),
            ("plate.ken_burns_image", 0.055, 0.65, 0.19, "pull_out"),
        )
        for tid, grain, speed, gain, camera in setups:
            with self.subTest(tid=tid, camera=camera):
                photo = tid.startswith("plate.")
                w, h = (180, 320) if camera == "pull_out" else (320, 180)
                params = {
                    **PARAMS,
                    "seed": 2147483647,
                    "speed": speed,
                    "grain": grain,
                    "motion_intensity": gain,
                    "camera": {"motion": camera, "amount": 0.22},
                    "audio_reactive": {"enabled": tid.startswith("rhythm."), "smoothing": 0},
                }
                shots = [
                    {
                        "shot": {"template_id": tid, "params": params},
                        "start_frame": 0,
                        "end_frame": 60,
                    }
                ]
                states = _build_audio_states(timeline(30), shots)
                if tid.startswith("rhythm."):
                    for band in ("rms", "low", "mid", "onset", "beat_pulse"):
                        steps = np.diff([state[band] for state in states])
                        self.assertLessEqual(np.abs(steps).max(), 0.045001)
                        self.assertGreater(np.ptp(steps), 0)
                art = plate().resize((2 * w, 2 * h))
                exposure = StageExposure()
                flashes = Flash()
                previous = None
                mad, thumbnails = [], []
                for i, state in enumerate(states):
                    sleeve = tid == "typo.lyric_focus"
                    if sleeve:
                        state["center_lyrics"] = True
                        if i == 30:
                            params = {**params, "seed": 42}
                    frame = render_template_frame(
                        tid,
                        width=w,
                        height=h,
                        frame_idx=i % 30 if sleeve else i,
                        shot_len=180,
                        params=params,
                        audio_state=state,
                        plate_image=art,
                        exposure=exposure,
                    )
                    flashes.frame(Fraction(i, 30), frame)
                    thumb = (
                        Image.fromarray(frame).convert("L").resize((48, 48), Image.Resampling.BOX)
                    )
                    thumbnails.append(np.asarray(thumb, dtype="f"))
                    if previous is not None:
                        diff = np.abs(frame.astype("f") - previous) / 255
                        mad.append(diff.mean())
                        if tid.startswith("rhythm.") or photo:
                            bound = 0.04 if photo else 0.06
                            self.assertLess(diff.max(), bound)
                            self.assertLess(np.abs(luma(frame) - luma(previous)).max(), bound)
                    previous = frame
                self.assertGreater(min(mad), 0.002)
                self.assertLess(max(mad), 0.020)
                if tid == "typo.lyric_focus":
                    self.assertGreaterEqual(min(mad), 0.005)
                self.assertGreater(np.mean(np.abs(np.diff(thumbnails, axis=0))), 0.5)
                self.assertFalse(flashes.unknown)
                self.assertEqual(flashes.red.maximum, 0)
                self.assertLessEqual(flashes.general.maximum, 1)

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
