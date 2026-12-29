"""Counterexamples for exact gates, evidence holds and anti-gaming caps."""

import importlib.util
import unittest
from fractions import Fraction as F

from avs.mv_eval_l0 import Ledger, check_timing, loudness, sync_decision
from avs.mv_eval_media import inspect
from avs.mv_eval_score import MAP, QUALITY, aggregate, atom, match_events

EXTRAS = importlib.util.find_spec("numpy")
if EXTRAS:
    import numpy as np

    from avs.mv_eval_audio import check_pcm, correlate, packet_gaps
    from avs.mv_eval_flash import Flash
    from avs.mv_eval_lyrics import Lyrics
    from avs.mv_eval_motion import energy, onsets, repeat, warp
    from avs.mv_eval_visual import area_mean, edge, glitches


def ledger(duration=10000, exceptions=None):
    return Ledger(
        {
            "protocol": {"target_duration_ms": duration},
            "shots": [{"id": "s", "start_ms": 0, "end_ms": duration, "dynamic": True}],
            "exceptions": exceptions or [],
        }
    )


def errors(log):
    return {x["code"] for x in log.events if x["disposition"] == "open"}


def waiver(kind):
    return {"id": "art", "start_ms": 0, "end_ms": 2000, "type": kind, "limit_ms": 2000}


def cuts(beat="1/1"):
    return {
        "beats": [beat],
        "required_cuts": [
            {
                "id": "a",
                "beat_time": beat,
                "design_offset_ms": 0,
                "is_climax": False,
                "shot_id": "s",
            }
        ],
        "rendered_events": [{"id": "a", "frame": 1, "kind": "cut"}],
        "required_motion": [],
    }


class TestGates(unittest.TestCase):
    def test_exact_cut_and_extra_event(self):
        for target, expected in [("92/100", "none"), ("9199/10000", "rework")]:
            log = ledger()
            check_timing(log, cuts(target), [F(0), F(1)], [0, 0.1], [])
            self.assertEqual(log.finish()["action"], expected)
        b = cuts()
        b["rendered_events"] = [
            {"id": "a", "frame": 1, "kind": "dissolve", "weights": [0.49, 0.5, 1]}
        ]
        log = ledger()
        check_timing(log, b, [0, F(1, 2), F(1), F(3, 2)], [0, 1, 1, 1], [])
        self.assertFalse(log.events)
        accents = [{"type": "cut", "beat_time": "1/1"}]
        self.assertEqual(MAP["A01"](match_events([(F(1), "cut")], accents)), 100)
        self.assertAlmostEqual(
            MAP["A01"](match_events([(F(1), "cut"), (F(2), "cut")], accents)), 200 / 3
        )
        self.assertLess(
            MAP["A01"](match_events([(F(i, 30), "cut") for i in range(90)], accents)), 3
        )
        self.assertEqual(MAP["A01"](match_events([], accents)), 0)
        self.assertIsNone(match_events([], []))

    def test_zero_required_and_missing_climax(self):
        b = cuts()
        b["required_cuts"][0]["is_climax"] = True
        log = ledger()
        check_timing(log, b, [0, 1], [0, 0], [])
        self.assertEqual(errors(log), {"E_CUT_MISS", "E_CUT_SYSTEM"})
        b["required_motion"] = b.pop("required_cuts")
        b["required_cuts"] = []
        log = ledger()
        check_timing(log, b, [0, 1], [0, 1], [])
        self.assertIn("E_MOTION_80", errors(log))
        b["required_motion"] = []
        log = ledger()
        check_timing(log, b, [0, 1], [0, 1], [])
        self.assertEqual(log.finish()["action"], "hold")

    def test_combined_cut_and_motion_targets(self):
        b = cuts()
        motion = dict(b["required_cuts"][0], id="m", beat_time="2/1")
        b["required_motion"] = [motion]
        b["rendered_events"].append({"id": "m", "frame": 2, "kind": "motion"})

        def measure(peaks=(2,)):
            log = ledger()
            check_timing(log, b, [F(0), F(1), F(2)], [0, 1, 1], peaks)
            return log

        motion["design_offset_ms"] = 80
        log = measure()
        self.assertEqual(log.finish()["result"], "pass")
        self.assertEqual(log.observed["G01"]["errors_ms"], {"a": "0", "m": "-80"})
        motion["design_offset_ms"] = -80.1
        log = measure()
        self.assertEqual(log.finish()["action"], "rework")
        self.assertEqual(errors(log), {"E_MOTION_80"})
        self.assertEqual(log.events[0]["value"], 80.1)
        self.assertEqual(
            log.observed["G01"],
            {
                "required": 2,
                "missing": 0,
                "over_80": 1,
                "max_abs_ms": 80.1,
                "errors_ms": {"a": "0", "m": "801/10"},
            },
        )
        self.assertEqual(measure([]).observed["G01"]["missing"], 1)
        motion["design_offset_ms"] = 0
        b["required_cuts"] = []
        self.assertEqual(measure().finish()["result"], "pass")
        b["rendered_events"][1]["kind"] = "cut"
        self.assertEqual(errors(measure()), {"E_MOTION_80"})
        b["rendered_events"] = None
        self.assertEqual(measure().finish()["action"], "hold")

    def test_combined_escalation_denominator(self):
        b = cuts()
        target = b["required_cuts"][0]
        b["required_motion"] = [dict(target, id=f"m{i}") for i in range(12)]
        b["rendered_events"] = [{"id": f"m{i}", "kind": "motion", "frame": 1} for i in range(1, 12)]
        b["required_motion"][1]["design_offset_ms"] = 120
        # One missing cut, one missing motion, one late target. Only 3/12 upgrades.
        for total, expected in [(13, "rework"), (12, "whole_fail")]:
            log = ledger()
            check_timing(log, b, [F(0), F(1)], [0, 1], [1])
            observed = log.observed["G01"]
            self.assertEqual(
                (observed["required"], observed["missing"], observed["over_80"]), (total, 2, 1)
            )
            self.assertEqual(observed["max_abs_ms"], 120)
            self.assertEqual(log.finish()["action"], expected)
            self.assertEqual("E_CUT_SYSTEM" in errors(log), total == 12)
            self.assertEqual(
                [e["code"] for e in log.events[:3]], ["E_CUT_MISS", "E_MOTION_80", "E_MOTION_80"]
            )
            b["required_motion"].pop()

    def test_sync_independent_of_perfect_cut(self):
        for residuals, expected in [
            ([45] * 3, "E_AV_OFFSET"),
            ([0, 25, 50], "E_AV_DRIFT"),
            ([0, 41, 0], "E_AV_LOCAL"),
        ]:
            log = ledger()
            check_timing(log, cuts(), [0, F(1)], [0, 1], [])
            self.assertFalse(log.events)
            sync_decision(log, [F(1), F(5), F(9)], residuals)
            self.assertIn(expected, errors(log))
            self.assertEqual(
                log.finish()["action"], "rework" if expected == "E_AV_LOCAL" else "whole_fail"
            )
        log = ledger()
        sync_decision(log, [F(1), F(5), F(9)], [0, 20, 40])
        self.assertFalse(log.events)
        sync_decision(log, [F(1), F(8), F(9)], [0, 20, 40])
        self.assertEqual(log.finish()["status"], "pending")

    def test_exception_union_and_escalation(self):
        log = ledger(exceptions=[waiver("black")])
        log.visual("black", 0, 2200)
        self.assertEqual([e["disposition"] for e in log.events], ["waived", "open"])
        self.assertEqual(log.finish()["action"], "rework")
        log = ledger()
        log.shots = [
            {"id": str(j), "start_ms": j * 1000, "end_ms": (j + 1) * 1000} for j in range(10)
        ]
        for i in (100, 1200, 2300):
            log.visual("black", i, i + 40)
        self.assertEqual(log.finish()["action"], "whole_fail")
        log = ledger()
        for i in (100, 700):
            log.visual("black", i, i + 500)
        self.assertEqual(log.finish()["action"], "whole_fail")

    def test_loudness(self):
        log = ledger()
        loudness(log, -15, [-9], [-2, -2])
        self.assertFalse(log.events)
        loudness(log, -12.99, [-8.99], [-2, -1.999])
        self.assertEqual(errors(log), {"E_TRUE_PEAK", "E_LUFS_I", "E_LUFS_S"})
        self.assertEqual(log.finish()["action"], "rework")
        loudness(log, -14, [-10], [0, -1])
        self.assertIn("E_AUDIO_MASTER", errors(log))
        log = ledger()
        loudness(log, float("-inf"), [], [])
        self.assertEqual(log.finish()["action"], "whole_fail")

    def test_false_cfr_and_transfer(self):
        for fps in (24, 30):
            video = {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1920,
                "height": 1080,
                "profile": "High",
                "sample_aspect_ratio": "1:1",
                "field_order": "progressive",
                "pix_fmt": "yuv420p",
                "color_range": "tv",
                "color_primaries": "bt709",
                "color_transfer": "bt709",
                "color_space": "bt709",
                "avg_frame_rate": f"{fps}/1",
                "duration": "30",
                "time_base": "1/90000",
            }
            audio = {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "profile": "LC",
                "sample_rate": "48000",
                "channels": 2,
                "duration": "30",
            }
            frames = [{"stream_index": 0, "pts": i * 90000 // fps} for i in range(30 * fps)]
            info = {
                "format": {"format_name": "mp4", "tags": {"major_brand": "isom"}},
                "streams": [video, audio],
                "packets": [
                    {"stream_index": 0, "size": 30000000},
                    {"stream_index": 1, "size": 720000},
                ],
                "frames": frames,
            }
            log = ledger(30000)
            frames[40]["pts"] += 1
            inspect(log, info, "a" * 64, fps)
            self.assertFalse(log.events)
            frames[40]["pts"] += 1
            video["color_transfer"] = "smpte2084"
            inspect(log, info, "a" * 64, fps)
            self.assertEqual(errors(log), {"E_VIDEO_SPEC", "E_VFR"})
            self.assertEqual(log.finish()["action"], "whole_fail")

    def test_caps_and_missing(self):
        for key, raw, group, limit, cap in [
            ("U01", 0, "T", 0, 55),
            ("U02", 1, "T", 0, 55),
            ("A06", 0, "T", 40, 60),
            ("U03", 0.35, "L", 0, 60),
        ]:
            atoms = [{"id": k, "normalized_0_100": 100} for k in QUALITY if k != key] + [
                atom(key, raw, "cpu")
            ]
            result = aggregate(atoms)
            self.assertEqual(result["groups"][group], limit)
            self.assertEqual(result["cap"], cap)
            self.assertLessEqual(result["offline_score"], cap)
            if key.startswith("U0") and key != "U03":
                self.assertEqual(result["g"], 0)
            atoms[-1] = atom(key, 1, "cpu", 0, 0)
            self.assertIsNone(aggregate(atoms)["offline_score"])
            self.assertEqual(aggregate(atoms)["status"], "partial")


@unittest.skipUnless(EXTRAS, "optional art dependencies")
class TestSignals(unittest.TestCase):
    def test_waived_and_unapproved_black(self):
        for approved in (True, False):
            log = ledger(exceptions=[waiver("black")] if approved else [])
            glitches(
                log,
                [F(i, 30) for i in range(10)],
                [False] + [True] * 5 + [False] * 4,
                [0.1] * 10,
                [],
            )
            self.assertEqual(log.events[0]["code"], "E_BLACK")
            self.assertEqual(log.events[0]["disposition"], "waived" if approved else "open")
            self.assertEqual(log.finish()["result"], "pass" if approved else "fail")
            self.assertEqual(log.observed["G03"]["unapproved_black_frames"], 0 if approved else 5)
        log = ledger()
        glitches(log, [F(i, 30) for i in range(61)], [False] * 61, [0] * 61, [])
        self.assertEqual(errors(log), {"E_FREEZE"})
        self.assertEqual(log.finish()["action"], "whole_fail")

    def test_glitch_counts_after_partial_waivers(self):
        pts = [F(i, 30) for i in range(90)]
        black = [3 <= i < 9 or i == 40 for i in range(90)]
        mad = [0 if 1 <= i < 24 or 31 <= i < 54 else 0.5 for i in range(90)]
        outer = [(3, 4), (5, 7), (42, 43)]

        def measure(exceptions):
            log = ledger(3000, exceptions)
            glitches(log, pts, black, mad, outer)
            obs = log.observed["G03"]
            self.assertEqual(obs["black_frames"], 7)
            return (obs["unapproved_black_frames"], obs["freeze_ms"], obs["flash_glitches"])

        self.assertEqual(measure([]), (7, 1600, 3))
        self.assertEqual(
            measure([waiver(k) for k in ("black", "freeze", "flash_glitch")]), (0, 0, 0)
        )
        self.assertEqual(
            measure(
                [
                    dict(waiver("black"), limit_ms=200),
                    dict(waiver("black"), id="inside", start_ms=210, end_ms=220),
                    dict(waiver("freeze"), start_ms=100, limit_ms=300),
                    dict(waiver("flash_glitch"), limit_ms=150),
                    dict(waiver("flash_glitch"), id="partial", start_ms=180, end_ms=195),
                ]
            ),
            (4, 1300, 2),
        )

    def test_freeze_30fps_exact_frame_span(self):
        pts = [F(i, 30) for i in range(30)]
        for frames in (23, 24, 25):
            for first in (0, 30 - frames):
                log = ledger(1000)
                mad = [0.002 if first < i < first + frames else 0.5 for i in range(30)]
                glitches(log, pts, [False] * 30, mad, [])
                self.assertEqual("E_FREEZE" in errors(log), frames >= 24)
                expected = frames * 1000 / 30 if frames >= 24 else 0
                self.assertEqual(log.observed["G03"]["freeze_ms"], expected)
                if frames == 24:
                    self.assertEqual(log.events[0]["start_ms"], first * 1000 // 30)
                    self.assertEqual(log.events[0]["end_ms"], first * 1000 // 30 + 800)

    def test_full_raster_flash_and_red(self):
        for label, a, b in [("general", [65] * 3, [200] * 3), ("red", [255, 0, 0], [0, 140, 0])]:
            log = ledger(exceptions=[waiver("flash_glitch")])
            scan = Flash()
            for i in range(9):
                image = np.full((8, 8, 3), 80, "u1")
                image[7, 7] = a if i % 2 == 0 else b
                scan.frame(F(i, 10), image)
            scan.finish(log)
            self.assertEqual(log.observed["G04"][f"max_{label}_per_s"], 4)
            self.assertEqual(log.observed["G04"][f"max_{label}_area_per_s"], 0)
            self.assertEqual(log.observed["G04"]["area_review"], "blocked")
            self.assertIn("E_FLASH_RISK", errors(log))
            self.assertEqual(log.finish()["action"], "whole_fail")
        scan = Flash()
        for i in range(9):
            scan.brightness(F(i, 4), np.array([float(i % 2)]))
        self.assertLessEqual(scan.general.maximum, 3)

    def test_area_review_pending_and_failure_priority(self):
        scan = Flash()
        log = ledger()
        scan.frame(F(0), np.zeros((2, 2, 3), "u1"))
        scan.frame(F(1, 30), np.full((2, 2, 3), [255, 0, 0], "u1"))
        scan.finish(log)
        self.assertEqual(log.observed["G04"]["area_review"], "pending")
        self.assertEqual(log.finish()["action"], "hold")
        for blocked in (False, True):
            log = ledger()
            log.pending("G04", "untrusted SDR conversion")
            scan = Flash()
            for i in range(9 if blocked else 7):
                scan.frame(F(i, 30), np.full((2, 2, 3), 200 if i % 2 else 65, "u1"))
            scan.finish(log)
            self.assertEqual(
                log.observed["G04"]["area_review"], "blocked" if blocked else "pending"
            )
            self.assertEqual(log.finish()["action"], "whole_fail" if blocked else "hold")

    def test_moving_flashes_require_area_review(self):
        for label, a, b in [("general", [65] * 3, [200] * 3), ("red", [255, 0, 0], [0, 140, 0])]:
            # Four disjoint stripes. No individual pixel completes more than one pair.
            for rate, expected in [(10, "blocked"), (6, "clear")]:
                scan = Flash()
                log = ledger()
                for i in range(9):
                    image = np.full((8, 8, 3), a, "u1")
                    if i % 2:
                        image[:, i - 1 : i + 1] = b
                    scan.frame(F(i, rate), image)
                scan.finish(log)
                obs = log.observed["G04"]
                self.assertEqual(getattr(scan, label).maximum, 1)
                self.assertEqual(obs[f"max_{label}_area_per_s"], 4 if rate == 10 else 3)
                self.assertEqual(obs["area_review"], expected)
                if rate == 10:
                    self.assertEqual(log.finish()["action"], "whole_fail")
                    self.assertEqual(errors(log), {"E_FLASH_RISK"})
                    self.assertEqual(log.events[0]["asset_id"], "full-raster")
                else:
                    self.assertEqual(log.finish()["result"], "pass")

    def test_opposing_regions_and_separate_bursts(self):
        log = ledger()
        scan = Flash()
        for start in (0, 3):
            for i in range(9):
                # Equal areas brighten and darken. The global mean is constant.
                frame = np.full((8, 8, 3), 65, "u1")
                frame[:, i % 4 * 2 : i % 4 * 2 + 2] = 200
                scan.frame(start + F(i, 10), frame)
        scan.finish(log)
        self.assertLess(scan.general.maximum, 4)
        self.assertEqual(
            [(e["start_ms"], e["end_ms"]) for e in log.events], [(0, 801), (2801, 3801)]
        )
        self.assertEqual(log.observed["G04"]["max_general_per_s"], 4)

    def test_audio_defects(self):
        ref = np.full((48000, 2), 0.1)
        ref[:4800] = 0
        out = ref.copy()
        log = ledger()
        check_pcm(log, ref, out)
        self.assertFalse(log.events)
        out[6000:8880, 1] = 0
        out[1200, 1] = 1
        for i in (10000, 12000, 14000):
            out[i : i + 3, 0] = -1
        check_pcm(log, ref, out)
        self.assertEqual(errors(log), {"E_DROPOUT", "E_CLIP", "E_POP"})
        self.assertEqual(log.observed["G05"]["clip_clusters"], 3)
        self.assertEqual(log.finish()["action"], "whole_fail")
        log = ledger(1000)
        packet_gaps(
            log,
            {
                "streams": [{"index": 0, "codec_type": "audio", "time_base": "1/1000"}],
                "packets": [{"stream_index": 0, "pts": 20, "duration": 980}],
            },
            0,
        )
        self.assertIn("E_DROPOUT", errors(log))

    def test_correlation_and_ambiguity(self):
        ref = np.random.default_rng(3).normal(size=(96000, 2))
        self.assertEqual(correlate(ref, np.roll(ref, 2160, axis=0), 12000)[0], 2160)
        self.assertIsNone(correlate(ref * 0, ref, 12000))
        loop = np.tile(ref[:2400], (40, 1))
        self.assertIsNone(correlate(loop, loop, 12000))

    def test_temporal_features(self):
        samples = np.array([0, 3, 0]).reshape(1, 3, 1)
        np.testing.assert_allclose(area_mean(samples, 1, 2).ravel(), [1, 1])
        frames = [np.full((18, 32, 3), i % 5) for i in range(40)]
        self.assertEqual(repeat(frames, [True] * 40), [1] * 20)
        self.assertEqual(energy([0] * 50, list(range(50)), 50), (0, "constant_motion"))
        self.assertIsNone(energy(range(49), range(49), 50)[0])
        self.assertEqual(onsets([0, 1, 2, 2, 3, 3], [F(i, 30) for i in range(6)], []), [1])
        y = np.zeros((180, 320))
        self.assertEqual(edge(y), 0)
        self.assertEqual(MAP["A06"](edge(y)), 0)
        self.assertEqual(warp(y, y)[1].max(), 0)
        textured = np.random.default_rng(2).random(y.shape)
        good, motion, _ = warp(textured, np.roll(textured, 2, axis=1))
        self.assertEqual(np.median(motion[good]), 2)
        self.assertFalse(warp(textured, textured, np.ones_like(y))[0].any())

    def test_occlusion_big_plate_and_text(self):
        line = {
            "id": "line",
            "text": "A",
            "graphemes": ["A"],
            "start_ms": 0,
            "end_ms": 1000,
            "read_start_ms": 0,
            "read_end_ms": 1000,
        }
        layout = {
            "line_id": "line",
            "start_frame": 0,
            "end_frame": 30,
            "text": "X",
            "alpha": 1,
            "glyphs": [[1, 1, 10, 10]],
            "plate_alpha": 0.5,
            "plate": [0, 0, 1920, 540],
            "baseline": [0, 0],
            "planned_baseline": [0, 0],
        }
        bundle = {
            "lyrics": {"lines": [line], "layouts": [layout]},
            "ui_regions": [],
            "protected_regions": [{"start_ms": 0, "end_ms": 1000, "box": [100, 100, 200, 200]}],
        }
        log = ledger()
        lyrics = Lyrics(log, bundle)
        lyrics.frame(0, 0, 33, None, None, 0)
        atoms = lyrics.finish("cpu")
        self.assertEqual(errors(log), {"E_LYR_OCCLUDE", "E_LYR_BOUNDS", "E_LYR_TEXT"})
        self.assertEqual(atoms[-1]["normalized_0_100"], 0)
        self.assertEqual(log.finish()["action"], "whole_fail")
