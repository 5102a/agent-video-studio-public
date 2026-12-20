"""Unit tests for the deterministic five-dimension evaluation adapter."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from avs import eval_auto, eval_schema

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64


def complete_inspect() -> dict:
    return {
        "sha256": SHA_A,
        "review": {
            "frames": 120,
            "fps": 24,
            "width": 640,
            "height": 360,
            "plan": "avs-v1:" + SHA_B,
            "findings": [],
        },
        "thresholds": dict(eval_auto.DEFAULT_THRESHOLDS),
        "motion": [
            {
                "shot": "shot01",
                "start": 0,
                "end": 120,
                "mean_mad": 2.4,
                "peak_mad": 3.1,
                "low_motion": False,
                "flashes": [],
            }
        ],
        "loop": {
            "last_step_ssim": 0.95,
            "first_step_ssim": 0.95,
            "seam_ssim": 0.94,
            "drop": 0.01,
            "flagged": False,
        },
        "feed": {"file": "feed.jpg", "columns": 1, "samples": [{"shot": "shot01", "frame": 60}]},
        "text": [
            {
                "kind": "box",
                "shot": "shot01",
                "start": 0,
                "end": 120,
                "x": 40.0,
                "y": 20.0,
                "width": 200.0,
                "height": 50.0,
                "seconds": 5.0,
                "flags": [],
            }
        ],
        "audio": {
            "integrated_lufs": -16.0,
            "target_lufs": -16.0,
            "true_peak_dbtp": -2.0,
            "off_target": False,
            "high_peak": False,
        },
        "unchecked": [],
        "creative_review": "complete",
    }


def complete_rhythm() -> dict:
    return {
        "duration_s": 5.0,
        "requested_bpm": 120.0,
        "bpm": 120.0,
        "method": "adjacent",
        "confidence": 0.9,
        "first_beat_s": 0.5,
        "beats_s": [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5],
        "strong_beats": [],
        "sections": [],
        "interlude_candidates": [],
        "climax_candidates": [],
        "warnings": [],
        "plots": {},
    }


def complete_semantic(*, independent: bool = True, media_sha256: str = SHA_A) -> dict:
    return {
        "version": 1,
        "media_sha256": media_sha256,
        "independent": independent,
        "score": 3,
        "confidence": 0.8,
        "evidence_refs": [
            {
                "time_range": [0.0, 5.0],
                "note": "external semantic review segment",
            }
        ],
        "reason": "Clear story setup and resolution.",
    }


def complete_kwargs() -> dict:
    return {
        "inspect_report": complete_inspect(),
        "rhythm_report": complete_rhythm(),
        "cuts": [1.0, 2.0, 3.0],
        "semantic_review": complete_semantic(),
    }


def gate_status(receipt: dict, gate_id: str) -> str:
    for item in receipt["hard_gates"]["items"]:
        if item["id"] == gate_id:
            return item["status"]
    raise AssertionError(f"gate not present: {gate_id}")


class EvalAutoTests(unittest.TestCase):
    def test_complete_evidence_passes_and_validates_schema(self):
        receipt = eval_auto.build_receipt(**complete_kwargs())

        self.assertEqual(receipt["schema_version"], eval_schema.SCHEMA_VERSION)
        self.assertEqual(receipt["rubric_version"], eval_schema.RUBRIC_VERSION)
        self.assertEqual(receipt["verdict"], "pass")
        self.assertEqual(receipt["hard_gates"]["status"], "pass")
        self.assertTrue(receipt["is_independent"])
        self.assertEqual(receipt["unchecked"], [])
        self.assertIsNotNone(receipt["confidence"])
        self.assertEqual(eval_schema.decide_verdict(receipt)["verdict"], "pass")

        validation = eval_schema.validate_eval_schema(receipt)
        self.assertTrue(validation["ok"], validation["errors"])
        self.assertEqual(
            list(receipt["dimensions"]),
            list(eval_schema.DIMENSIONS),
        )
        for dimension in receipt["dimensions"].values():
            self.assertEqual(dimension["method"], "auto")
            self.assertTrue(dimension["evidence_refs"])
            self.assertIsNotNone(dimension["score"])
            self.assertIsNotNone(dimension["confidence"])
            self.assertTrue(dimension["reason"])
        self.assertLessEqual(receipt["dimensions"]["aesthetic"]["score"], 3)
        self.assertLessEqual(receipt["dimensions"]["aesthetic"]["confidence"], 0.15)

    def test_quality_findings_black_freeze_silence_are_blocking(self):
        for kind in ("black", "freeze", "silence"):
            with self.subTest(kind=kind):
                inspect = complete_inspect()
                inspect["review"]["findings"] = [
                    {"kind": kind, "start": 0.5, "end": 2.0, "shots": ["shot01"]}
                ]
                receipt = eval_auto.build_receipt(**{**complete_kwargs(), "inspect_report": inspect})
                self.assertEqual(receipt["hard_gates"]["status"], "fail")
                self.assertEqual(receipt["verdict"], "replace")
                self.assertEqual(receipt["dimensions"]["technical_hard"]["score"], 0)
                self.assertEqual(gate_status(receipt, f"technical.{kind}"), "fail")
                self.assertEqual(gate_status(receipt, "technical.render_integrity"), "fail")
                self.assertTrue(eval_schema.validate_eval_schema(receipt)["ok"])

    def test_quality_report_findings_are_merged_and_deduplicated(self):
        inspect = complete_inspect()
        inspect["review"].pop("findings")
        quality = {
            "sha256": SHA_A,
            "frames": 120,
            "fps": 24,
            "width": 640,
            "height": 360,
            "findings": [
                {"kind": "black", "start": 0.0, "end": 1.0, "shots": ["shot01"]},
                {"kind": "black", "start": 0.0, "end": 1.0, "shots": ["shot01"]},
            ],
        }
        receipt = eval_auto.build_receipt(
            **{
                **complete_kwargs(),
                "inspect_report": inspect,
                "quality_report": quality,
            }
        )
        self.assertEqual(receipt["dimensions"]["technical_hard"]["score"], 0)
        self.assertEqual(gate_status(receipt, "technical.black"), "fail")
        self.assertEqual(gate_status(receipt, "technical.freeze"), "pass")
        self.assertEqual(receipt["verdict"], "replace")

    def test_stale_quality_report_metadata_is_rejected(self):
        quality = {
            "sha256": SHA_B,
            "frames": 120,
            "fps": 24,
            "width": 640,
            "height": 360,
            "findings": [],
        }
        with self.assertRaisesRegex(eval_auto.EvalAutoError, "sha256"):
            eval_auto.build_receipt(
                **{**complete_kwargs(), "quality_report": quality}
            )
        quality["sha256"] = SHA_A
        quality["frames"] = 121
        with self.assertRaisesRegex(eval_auto.EvalAutoError, "frames"):
            eval_auto.build_receipt(
                **{**complete_kwargs(), "quality_report": quality}
            )

    def test_flash_loop_peak_and_metadata_hard_gates(self):
        cases = []

        inspect = complete_inspect()
        inspect["motion"][0]["flashes"] = [
            {"frame": 60, "into": 40.0, "out": 40.0, "return": 1.0}
        ]
        cases.append(("flash", {"inspect_report": inspect}, "technical.flash"))

        inspect = complete_inspect()
        inspect["loop"]["drop"] = 0.2
        cases.append(("loop", {"inspect_report": inspect}, "spatiotemporal.loop_seam"))

        inspect = complete_inspect()
        inspect["audio"]["true_peak_dbtp"] = 0.5
        cases.append(("peak", {"inspect_report": inspect}, "technical.audio_peak"))

        cases.append(("frames", {"frames": 121}, "technical.frame_count"))
        cases.append(
            ("resolution", {"expected_width": 1280}, "technical.resolution")
        )
        cases.append(("fps", {"fps": 30.0}, "technical.frame_timing"))
        cases.append(("duration", {"duration_s": 6.0}, "technical.frame_timing"))

        for name, overrides, expected_gate in cases:
            with self.subTest(case=name):
                kwargs = {**complete_kwargs(), **overrides}
                receipt = eval_auto.build_receipt(**kwargs)
                self.assertEqual(receipt["verdict"], "replace")
                self.assertEqual(receipt["hard_gates"]["status"], "fail")
                self.assertEqual(gate_status(receipt, expected_gate), "fail")
                self.assertTrue(eval_schema.validate_eval_schema(receipt)["ok"])

    def test_flash_thresholds_cannot_be_overridden_without_history(self):
        with self.assertRaisesRegex(eval_auto.EvalAutoError, "flash thresholds"):
            eval_auto.build_receipt(
                **complete_kwargs(), thresholds={"flash_step_mad": 20.0}
            )

    def test_expected_aspect_formats_and_tolerance(self):
        for aspect in ("16:9", "16/9", 16 / 9, (16, 9), [16, 9]):
            with self.subTest(aspect=aspect):
                receipt = eval_auto.build_receipt(
                    **complete_kwargs(), expected_aspect=aspect
                )
                self.assertEqual(receipt["verdict"], "pass")

        receipt = eval_auto.build_receipt(**complete_kwargs(), expected_aspect="4:3")
        self.assertEqual(receipt["verdict"], "replace")
        self.assertEqual(
            gate_status(receipt, "technical.resolution"), "fail"
        )
        self.assertEqual(receipt["dimensions"]["technical_hard"]["score"], 0)

        receipt = eval_auto.build_receipt(
            **complete_kwargs(),
            expected_aspect="1.78",
            aspect_tolerance=0.01,
        )
        self.assertEqual(receipt["verdict"], "pass")

        bad_aspects = ("", "16:", ":9", "0:9", "16:0", "-16:9", True)
        for bad in bad_aspects:
            with self.subTest(bad=bad), self.assertRaises(eval_auto.EvalAutoError):
                eval_auto.build_receipt(
                    **complete_kwargs(), expected_aspect=bad
                )

    def test_high_dimensions_cannot_average_away_fatal_failure(self):
        inspect = complete_inspect()
        inspect["review"]["findings"] = [
            {"kind": "black", "start": 0.5, "end": 2.0, "shots": ["shot01"]}
        ]
        receipt = eval_auto.build_receipt(**{**complete_kwargs(), "inspect_report": inspect})
        self.assertEqual(receipt["dimensions"]["technical_hard"]["score"], 0)
        self.assertEqual(receipt["dimensions"]["narrative"]["score"], 3)
        self.assertEqual(receipt["dimensions"]["spatiotemporal_consistency"]["score"], 4)
        self.assertEqual(receipt["dimensions"]["av_sync"]["score"], 4)
        self.assertNotEqual(receipt["verdict"], "pass")
        self.assertEqual(receipt["verdict"], "replace")
        evaluation = eval_schema.evaluate_hard_gates(receipt)
        self.assertEqual(evaluation["status"], "fail")
        self.assertIn("gate:technical.render_integrity", evaluation["blocking_failures"])
        self.assertGreater(evaluation["mean_score"], 2.0)

    def test_single_unmeasured_dimension_forces_hold(self):
        cases = [
            (
                "aesthetic",
                {
                    "inspect_report": {
                        **complete_inspect(),
                        "text": [],
                    }
                },
            ),
            (
                "narrative",
                {"semantic_review": None},
            ),
            (
                "spatiotemporal_consistency",
                {
                    "inspect_report": {
                        **complete_inspect(),
                        "motion": [],
                        "loop": None,
                    }
                },
            ),
            (
                "av_sync",
                {"rhythm_report": None, "cuts": None},
            ),
        ]
        for dimension, overrides in cases:
            with self.subTest(dimension=dimension):
                kwargs = {**complete_kwargs(), **overrides}
                receipt = eval_auto.build_receipt(**kwargs)
                self.assertIsNone(receipt["dimensions"][dimension]["score"])
                self.assertIsNone(receipt["dimensions"][dimension]["confidence"])
                self.assertEqual(receipt["verdict"], "hold")
                expected_status = (
                    "fail"
                    if dimension == "narrative"
                    else "unmeasured"
                )
                self.assertEqual(receipt["hard_gates"]["status"], expected_status)
                self.assertTrue(receipt["unchecked"])
                self.assertTrue(eval_schema.validate_eval_schema(receipt)["ok"])

    def test_av_sync_duration_mismatch_and_cut_misalignment_fail(self):
        rhythm = complete_rhythm()
        rhythm["duration_s"] = 5.2
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "rhythm_report": rhythm}
        )
        self.assertEqual(receipt["verdict"], "replace")
        self.assertEqual(receipt["dimensions"]["av_sync"]["score"], 0)
        self.assertEqual(gate_status(receipt, "av_sync.blocking_alignment"), "fail")

        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "cuts": [1.4, 2.4, 3.4]}
        )
        self.assertEqual(receipt["verdict"], "replace")
        self.assertEqual(receipt["dimensions"]["av_sync"]["score"], 0)
        self.assertEqual(gate_status(receipt, "av_sync.cut_beat_alignment"), "fail")

    def test_motion_review_severe_conflicts_and_unmeasured(self):
        review = {
            "identity": {"movie": SHA_A},
            "usage": {"actor": {"considered": 3, "used": [1, 2, 3]}},
            "findings": [{"kind": "constant_action", "shot": 1, "action": "walk"}],
            "unmeasured": [],
        }
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "motion_report": review}
        )
        self.assertEqual(receipt["verdict"], "replace")
        self.assertEqual(
            receipt["dimensions"]["spatiotemporal_consistency"]["score"], 0
        )
        self.assertEqual(gate_status(receipt, "spatiotemporal.motion_review"), "fail")

        review["findings"] = []
        review["unmeasured"] = [[1, "actor"]]
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "motion_report": review}
        )
        self.assertEqual(receipt["verdict"], "hold")
        self.assertEqual(
            gate_status(receipt, "spatiotemporal.motion_review"), "unmeasured"
        )
        self.assertIn(
            "auto: motion review unmeasured items 1", receipt["unchecked"]
        )

    def test_inspect_unchecked_items_are_preserved_and_merged(self):
        inspect = complete_inspect()
        inspect["unchecked"] = [
            "creative verdict",
            "real-time playback and listening",
            "actual glyph bounds and legibility",
        ]
        inspect["creative_review"] = "pending"
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "inspect_report": inspect, "semantic_review": None}
        )
        self.assertEqual(receipt["verdict"], "hold")
        self.assertEqual(receipt["unchecked"][:3], inspect["unchecked"])
        self.assertIn("auto: creative review pending", receipt["unchecked"])
        self.assertIn("auto: narrative semantic evidence missing", receipt["unchecked"])
        self.assertEqual(
            len(receipt["unchecked"]), len(set(receipt["unchecked"]))
        )

    def test_independence_defaults_false_and_cannot_be_self_declared(self):
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "semantic_review": None}
        )
        self.assertFalse(receipt["is_independent"])
        self.assertEqual(receipt["verdict"], "hold")

        external = complete_semantic(independent=False)
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "semantic_review": external}
        )
        self.assertFalse(receipt["is_independent"])
        self.assertEqual(receipt["verdict"], "hold")
        self.assertEqual(receipt["hard_gates"]["status"], "fail")

        with self.assertRaisesRegex(eval_auto.EvalAutoError, "independent=True"):
            eval_auto.build_receipt(
                **{
                    **complete_kwargs(),
                    "semantic_review": external,
                    "independent": True,
                }
            )

        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "independent": False}
        )
        self.assertFalse(receipt["is_independent"])
        self.assertEqual(receipt["verdict"], "hold")

    def test_full_independent_eval_receipt_is_accepted_as_semantic_evidence(self):
        dimensions = {
            "aesthetic": {
                "score": 3,
                "confidence": 0.8,
                "evidence_refs": [{"time_range": [0, 2.5]}],
                "method": "human",
                "reason": "Clear composition.",
            },
            "narrative": {
                "score": 4,
                "confidence": 0.9,
                "evidence_refs": [{"frame_range": [0, 120]}],
                "method": "human",
                "reason": "Clear narrative progression.",
            },
            "spatiotemporal_consistency": {
                "score": 3,
                "confidence": 0.8,
                "evidence_refs": [{"sha256": SHA_A}],
                "method": "human",
                "reason": "Coherent movement.",
            },
            "av_sync": {
                "score": 3,
                "confidence": 0.8,
                "evidence_refs": [{"time_range": [0, 5]}],
                "method": "auto",
                "reason": "Aligned.",
            },
            "technical_hard": {
                "score": 4,
                "confidence": 0.9,
                "evidence_refs": [{"sha256": SHA_B}],
                "method": "auto",
                "reason": "Passes.",
            },
        }
        external = eval_schema.make_eval_receipt(
            blind_id="blind_0123456789abcdef",
            fingerprint=SHA_B,
            media_sha256=SHA_A,
            evaluator_id="independent_reviewer",
            dimensions=dimensions,
            unchecked=[],
            confidence=0.8,
            created_at="2026-12-19T09:00:00.000Z",
        )
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "semantic_review": external}
        )
        self.assertTrue(receipt["is_independent"])
        self.assertEqual(receipt["dimensions"]["narrative"]["score"], 4)
        self.assertEqual(receipt["verdict"], "pass")
        self.assertEqual(
            receipt["dimensions"]["narrative"]["method"], "auto"
        )

    def test_path_leakage_is_rejected_and_original_output_is_not_copied(self):
        inspect = complete_inspect()
        inspect["review"]["output"] = "C:\\private\\take.mp4"
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "inspect_report": inspect}
        )
        dumped = eval_auto.dumps_receipt(receipt)
        self.assertNotIn("C:\\private", dumped)
        self.assertNotIn("take.mp4", dumped)
        self.assertTrue(eval_schema.validate_eval_schema(receipt)["ok"])

        bad_values = (
            "C:\\private\\take.mp4",
            "D:/private/take.mp4",
            "\\\\server\\share\\take.mp4",
            "/tmp/private/take.mp4",
            "~/private/take.mp4",
            "../private/take.mp4",
            "file:///tmp/private.mp4",
        )
        for bad in bad_values:
            with self.subTest(bad=bad):
                semantic = complete_semantic()
                semantic["reason"] = bad
                with self.assertRaises(eval_auto.EvalAutoError):
                    eval_auto.build_receipt(
                        **{**complete_kwargs(), "semantic_review": semantic}
                    )

        for bad in bad_values:
            with self.subTest(evidence_note=bad):
                semantic = complete_semantic()
                semantic["evidence_refs"][0]["note"] = bad
                with self.assertRaises(eval_auto.EvalAutoError):
                    eval_auto.build_receipt(
                        **{**complete_kwargs(), "semantic_review": semantic}
                    )

    def test_forbidden_terms_are_rejected(self):
        semantic = complete_semantic()
        semantic["reason"] = "InternalProject look."
        with self.assertRaisesRegex(eval_auto.EvalAutoError, "forbidden"):
            eval_auto.build_receipt(
                **{
                    **complete_kwargs(),
                    "semantic_review": semantic,
                    "forbidden_terms": ["InternalProject"],
                }
            )

    def test_deterministic_repeated_output_is_byte_identical(self):
        first = eval_auto.dumps_receipt(
            eval_auto.build_receipt(**complete_kwargs())
        )
        second = eval_auto.dumps_receipt(
            eval_auto.build_receipt(**complete_kwargs())
        )
        self.assertEqual(first, second)
        self.assertTrue(first.endswith("}"))
        parsed = json.loads(first)
        self.assertEqual(parsed["verdict"], "pass")

    def test_invalid_json_and_invalid_schedules_raise(self):
        with self.assertRaisesRegex(eval_auto.EvalAutoError, "duplicate"):
            eval_auto.build_receipt(
                '{"sha256": "' + SHA_A + '", "sha256": "' + SHA_A + '"}'
            )
        with self.assertRaisesRegex(eval_auto.EvalAutoError, "non-finite"):
            eval_auto.build_receipt('{"sha256": NaN}')
        with self.assertRaises(eval_auto.EvalAutoError):
            eval_auto.build_receipt(b"\xff\xfe\x00")
        with self.assertRaises(eval_auto.EvalAutoError):
            eval_auto.build_receipt("[]")

        bad_cut_cases = (
            [],
            [1.0, 1.0],
            [2.0, 1.0],
            [-1.0],
            [5.0],
            [0.0],
        )
        for bad_cuts in bad_cut_cases:
            with self.subTest(cuts=bad_cuts), self.assertRaises(eval_auto.EvalAutoError):
                eval_auto.build_receipt(
                    **{**complete_kwargs(), "cuts": bad_cuts}
                )

        bad_subtitles = (
            [{"start": 0, "end": 2, "text": "a"}, {"start": 1, "end": 3, "text": "b"}],
            [{"start": 0, "end": 2, "text": "a", "extra": 1}],
            [{"start": 0, "end": 6, "text": "a"}],
            [{"start": 0, "end": 2, "text": " "}],
        )
        for bad_cues in bad_subtitles:
            with self.subTest(subtitles=bad_cues), self.assertRaises(eval_auto.EvalAutoError):
                eval_auto.build_receipt(
                    **{**complete_kwargs(), "subtitles": bad_cues}
                )

    def test_invalid_semantic_evidence_and_parameter_types_raise(self):
        cases = []

        semantic = complete_semantic(media_sha256=SHA_B)
        cases.append(("sha", {"semantic_review": semantic}))

        semantic = complete_semantic()
        semantic["score"] = 5
        cases.append(("score", {"semantic_review": semantic}))

        semantic = complete_semantic()
        semantic["extra"] = True
        cases.append(("extra", {"semantic_review": semantic}))

        semantic = complete_semantic()
        semantic["evidence_refs"] = [{"note": "no anchor"}]
        cases.append(("anchor", {"semantic_review": semantic}))

        semantic = complete_semantic()
        semantic["independent"] = "yes"
        cases.append(("independent", {"semantic_review": semantic}))

        for name, overrides in cases:
            with self.subTest(case=name), self.assertRaises(eval_auto.EvalAutoError):
                eval_auto.build_receipt(
                    **{**complete_kwargs(), **overrides}
                )

        bad_params = (
            {"fps": 0},
            {"fps": float("nan")},
            {"frames": True},
            {"frames": 0},
            {"duration_s": -1},
            {"expected_width": 0},
            {"mode": "silent"},
            {"created_at": "2026-12-19T09:00:00"},
            {"independent": "yes"},
        )
        for bad in bad_params:
            with self.subTest(bad=bad), self.assertRaises(eval_auto.EvalAutoError):
                eval_auto.build_receipt(**{**complete_kwargs(), **bad})

    def test_audio_duration_argument_and_mismatch(self):
        rhythm = complete_rhythm()
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "rhythm_report": rhythm, "audio_duration_s": 5.0}
        )
        self.assertEqual(receipt["verdict"], "pass")

        with self.assertRaisesRegex(eval_auto.EvalAutoError, "conflicts"):
            eval_auto.build_receipt(
                **{
                    **complete_kwargs(),
                    "rhythm_report": rhythm,
                    "audio_duration_s": 5.5,
                }
            )

    def test_text_box_overflow_fails_aesthetic_gate(self):
        inspect = complete_inspect()
        inspect["text"][0]["x"] = 600.0
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "inspect_report": inspect}
        )
        self.assertEqual(receipt["dimensions"]["aesthetic"]["score"], 1)
        self.assertEqual(gate_status(receipt, "aesthetic.text_geometry"), "fail")
        self.assertEqual(receipt["verdict"], "replace")

    def test_subtitle_timing_proxy_when_no_boxes(self):
        inspect = complete_inspect()
        inspect["text"] = []
        subtitles = [
            {"start": 0.0, "end": 2.0, "text": "first"},
            {"start": 2.5, "end": 4.5, "text": "second"},
        ]
        receipt = eval_auto.build_receipt(
            **{**complete_kwargs(), "inspect_report": inspect, "subtitles": subtitles}
        )
        self.assertEqual(receipt["dimensions"]["aesthetic"]["score"], 3)
        self.assertEqual(
            receipt["dimensions"]["aesthetic"]["confidence"], 0.1
        )
        self.assertEqual(receipt["verdict"], "pass")
        self.assertTrue(eval_schema.validate_eval_schema(receipt)["ok"])

    def test_real_inspect_fixture_remains_hold_and_preserves_unchecked(self):
        fixture = (
            Path(__file__).resolve().parent.parent
            / "outputs"
            / "okr01"
            / "bench"
            / "smoke-20261219-173200"
            / "tier-smoke_seed-0_jobs-1_repeat-1"
            / "inspect"
            / "report.json"
        )
        if not fixture.is_file():
            self.skipTest("optional local inspect fixture is not present")
        with fixture.open("r", encoding="utf-8") as stream:
            source = json.load(stream)
        receipt = eval_auto.build_receipt(fixture)
        self.assertEqual(receipt["verdict"], "hold")
        self.assertFalse(receipt["is_independent"])
        self.assertEqual(
            receipt["unchecked"][: len(source["unchecked"])],
            source["unchecked"],
        )
        self.assertIn("auto: creative review pending", receipt["unchecked"])
        dumped = eval_auto.dumps_receipt(receipt)
        self.assertNotIn(source["review"]["output"], dumped)
        self.assertNotIn("outputs", dumped)
        self.assertTrue(eval_schema.validate_eval_schema(receipt)["ok"])

    def test_cli_writes_once_and_reports_invalid_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inspect_path = root / "inspect.json"
            rhythm_path = root / "rhythm.json"
            cuts_path = root / "cuts.json"
            semantic_path = root / "semantic.json"
            output_path = root / "receipt.json"
            inspect_path.write_text(
                json.dumps(complete_inspect()), encoding="utf-8"
            )
            rhythm_path.write_text(
                json.dumps(complete_rhythm()), encoding="utf-8"
            )
            cuts_path.write_text(
                json.dumps({"version": 1, "cut_times": [1.0, 2.0, 3.0]}),
                encoding="utf-8",
            )
            semantic_path.write_text(
                json.dumps(complete_semantic()), encoding="utf-8"
            )
            argv = [
                str(inspect_path),
                "--rhythm-report",
                str(rhythm_path),
                "--cuts",
                str(cuts_path),
                "--semantic-review",
                str(semantic_path),
                "--output",
                str(output_path),
            ]
            self.assertEqual(eval_auto.main(argv), 0)
            self.assertTrue(output_path.is_file())
            saved = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["verdict"], "pass")
            self.assertTrue(eval_schema.validate_eval_schema(saved)["ok"])

            self.assertEqual(eval_auto.main(argv), 1)
            self.assertEqual(
                json.loads(output_path.read_text(encoding="utf-8")), saved
            )

            self.assertEqual(
                eval_auto.main([str(root / "missing.json")]), 1
            )

            bad_cuts = root / "bad-cuts.json"
            bad_cuts.write_text(
                json.dumps({"version": 1, "cut_times": [2.0, 1.0]}),
                encoding="utf-8",
            )
            self.assertEqual(
                eval_auto.main(
                    [
                        str(inspect_path),
                        "--cuts",
                        str(bad_cuts),
                    ]
                ),
                1,
            )

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks are unsupported")
    def test_symlink_inputs_are_rejected_when_supported(self):
        if os.name == "nt":
            self.skipTest("creating symlinks on Windows may require elevated rights")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target.json"
            target.write_text(json.dumps(complete_rhythm()), encoding="utf-8")
            link = root / "link.json"
            link.symlink_to(target)
            with self.assertRaisesRegex(eval_auto.EvalAutoError, "symlink"):
                eval_auto.build_receipt(
                    **{**complete_kwargs(), "rhythm_report": link}
                )

    def test_no_existing_files_are_modified_by_adapter(self):
        before = {
            path.name: path.read_bytes()
            for path in sorted((Path(__file__).resolve().parent.parent / "avs").glob("*.py"))
            if path.name in {
                "eval_schema.py",
                "inspect_take.py",
                "quality.py",
                "motion_review.py",
                "rhythm.py",
            }
        }
        eval_auto.build_receipt(**complete_kwargs())
        after = {
            path.name: path.read_bytes()
            for path in sorted((Path(__file__).resolve().parent.parent / "avs").glob("*.py"))
            if path.name in before
        }
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
