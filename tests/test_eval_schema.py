"""Unit tests for the independent five-dimension evaluation contract."""

from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from avs import eval_schema


def valid_dimensions():
    return {
        "aesthetic": {
            "score": 3,
            "confidence": 0.9,
            "evidence_refs": [{"time_range": [0, 2.5], "note": "opening composition"}],
            "method": "human",
            "reason": "Clear framing and coherent palette.",
        },
        "narrative": {
            "score": 3,
            "confidence": 0.85,
            "evidence_refs": [{"frame_range": [0, 48]}],
            "method": "hybrid",
            "reason": "The setup and payoff are easy to follow.",
        },
        "spatiotemporal_consistency": {
            "score": 3,
            "confidence": 0.88,
            "evidence_refs": [{"frame_range": [12, 36], "sha256": "b" * 64}],
            "method": "human",
            "reason": "Motion and screen direction remain consistent.",
        },
        "av_sync": {
            "score": 3,
            "confidence": 0.9,
            "evidence_refs": [{"time_range": {"start": 0.5, "end": 1.5}}],
            "method": "auto",
            "reason": "Cuts and accents are aligned within tolerance.",
        },
        "technical_hard": {
            "score": 4,
            "confidence": 0.95,
            "evidence_refs": [{"sha256": "c" * 64}],
            "method": "auto",
            "reason": "Decode, frame integrity, and render checks pass.",
        },
    }


def valid_receipt():
    return eval_schema.make_eval_receipt(
        blind_id="blind_0123456789abcdef",
        fingerprint="a" * 64,
        media_sha256="b" * 64,
        evaluator_id="reviewer_alpha",
        dimensions=valid_dimensions(),
        hard_gates=eval_schema.default_hard_gates(),
        unchecked=[],
        confidence=0.9,
        created_at="2026-12-19T09:00:00.000Z",
    )


class EvalSchemaTests(unittest.TestCase):
    def test_fixed_dimension_order_and_valid_receipt(self):
        self.assertEqual(
            eval_schema.DIMENSIONS,
            (
                "aesthetic",
                "narrative",
                "spatiotemporal_consistency",
                "av_sync",
                "technical_hard",
            ),
        )
        doc = valid_receipt()
        self.assertEqual(doc["schema_version"], "avs.eval_receipt.v1")
        self.assertEqual(doc["verdict"], "pass")
        self.assertEqual(doc["hard_gates"]["status"], "pass")
        result = eval_schema.validate_eval_schema(doc)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(eval_schema.decide_verdict(doc)["verdict"], "pass")

    def test_strict_json_duplicate_key_nan_and_invalid_utf8(self):
        with self.assertRaisesRegex(eval_schema.EvalSchemaError, "duplicate"):
            eval_schema.loads_eval_json('{"a": 1, "a": 2}')
        with self.assertRaises(eval_schema.EvalSchemaError):
            eval_schema.loads_eval_json('{"a": NaN}')
        with self.assertRaises(eval_schema.EvalSchemaError):
            eval_schema.loads_eval_json('{"a": Infinity}')
        with self.assertRaises(eval_schema.EvalSchemaError):
            eval_schema.loads_eval_json(b"\xff\xfe\x00\x00")
        with self.assertRaises(eval_schema.EvalSchemaError):
            eval_schema.loads_eval_json('{"a": ')
        with self.assertRaisesRegex(eval_schema.EvalSchemaError, "exceeds"):
            eval_schema.loads_eval_json('{"a": "' + "x" * 64 + '"}', max_bytes=32)
        for overflow in ('{"a": 1e999}', '{"a": -1e999}', '{"a": 1e309}'):
            with self.assertRaisesRegex(eval_schema.EvalSchemaError, "non-finite"):
                eval_schema.loads_eval_json(overflow)

    def test_rejects_non_dict_missing_unknown_and_invalid_fields(self):
        for bad in (None, [], "receipt", 42):
            result = eval_schema.validate_eval_schema(bad)
            self.assertFalse(result["ok"])
            self.assertTrue(any("JSON object" in item for item in result["errors"]))

        doc = valid_receipt()
        del doc["fingerprint"]
        self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"])

        doc = valid_receipt()
        doc["unexpected"] = True
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("unexpected" in item for item in result["errors"]))

        doc = valid_receipt()
        doc["schema_version"] = "avs.eval_receipt.v2"
        self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"])

    def test_rejects_any_missing_or_unknown_dimension(self):
        for name in eval_schema.DIMENSIONS:
            doc = valid_receipt()
            del doc["dimensions"][name]
            result = eval_schema.validate_eval_schema(doc)
            self.assertFalse(result["ok"], name)
            self.assertTrue(any(name in error for error in result["errors"]), result["errors"])

        doc = valid_receipt()
        doc["dimensions"]["soundtrack"] = copy.deepcopy(doc["dimensions"]["av_sync"])
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("unknown dimensions" in item for item in result["errors"]))

    def test_rejects_invalid_scores_confidences_and_evidence(self):
        for bad_score in (-1, 5, 2.5, True, "3"):
            doc = valid_receipt()
            doc["dimensions"]["aesthetic"]["score"] = bad_score
            self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"], bad_score)

        for bad_confidence in (-0.1, 1.1, float("nan"), float("inf"), True, "0.5"):
            doc = valid_receipt()
            doc["dimensions"]["narrative"]["confidence"] = bad_confidence
            self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"], bad_confidence)

        doc = valid_receipt()
        doc["dimensions"]["aesthetic"]["score"] = None
        doc["dimensions"]["aesthetic"]["confidence"] = 0.5
        self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"])

        doc = valid_receipt()
        doc["dimensions"]["aesthetic"]["evidence_refs"] = []
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("evidence must not be empty" in item for item in result["errors"]))

        doc = valid_receipt()
        doc["dimensions"]["aesthetic"]["evidence_refs"] = [{"note": "no anchor"}]
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("must contain frame_range" in item for item in result["errors"]))

        for bad_sha in ("A" * 64, "a" * 63, "g" * 64, "../" + "a" * 61):
            doc = valid_receipt()
            doc["dimensions"]["technical_hard"]["evidence_refs"] = [{"sha256": bad_sha}]
            self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"], bad_sha)

        doc = valid_receipt()
        doc["dimensions"]["aesthetic"]["evidence_refs"] = [{"frame_range": [10, 10]}]
        self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"])

        doc = valid_receipt()
        doc["dimensions"]["aesthetic"]["evidence_refs"] = [{"time_range": [0, True]}]
        self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"])

    def test_rejects_absolute_paths_backslashes_and_leak_markers(self):
        bad_values = (
            "C:\\Users\\private\\take.mp4",
            "D:/private/take.mp4",
            "D:relative-take.mp4",
            "/home/private/take.mp4",
            "\\\\server\\share\\take.mp4",
            "../private/take.mp4",
            "foo/../bar",
            "foo//bar",
            "foo/./bar",
            "generator_id=model-x",
            "generated by internal-model",
        )
        for bad in bad_values:
            doc = valid_receipt()
            doc["dimensions"]["aesthetic"]["reason"] = bad
            result = eval_schema.validate_eval_schema(doc)
            self.assertFalse(result["ok"], bad)
            self.assertTrue(
                any("not allowed" in item or "not allowed" in item.lower() for item in result["errors"]),
                result["errors"],
            )

        doc = valid_receipt()
        result = eval_schema.validate_eval_schema(
            doc, forbidden_terms=["SecretProject", "internal-model"]
        )
        self.assertTrue(result["ok"])
        doc["dimensions"]["narrative"]["reason"] = "SecretProject opening shot"
        result = eval_schema.validate_eval_schema(
            doc, forbidden_terms=["SecretProject", "internal-model"]
        )
        self.assertFalse(result["ok"])
        self.assertTrue(any("forbidden term" in item for item in result["errors"]))

    def test_rejects_embedded_posix_drive_relative_unc_and_home_paths(self):
        bad_values = (
            "captured at /tmp privately",
            "captured at /etc",
            "captured at /home",
            "captured at /tmp/private",
            "source D:private-take",
            "D:take.mp4",
            "C:/private/take.mp4",
            "C:\\private\\take.mp4",
            "\\\\server\\share\\take.mp4",
            "~/private/take.mp4",
            "~\\private\\take.mp4",
            "file:///tmp/private.mp4",
        )
        for bad in bad_values:
            for placement in ("reason", "evidence_note"):
                doc = valid_receipt()
                if placement == "reason":
                    doc["dimensions"]["aesthetic"]["reason"] = bad
                else:
                    doc["dimensions"]["aesthetic"]["evidence_refs"][0]["note"] = bad
                result = eval_schema.validate_eval_schema(doc)
                self.assertFalse(result["ok"], (bad, placement))
                self.assertTrue(
                    any("not allowed" in item.lower() for item in result["errors"]),
                    (bad, placement, result["errors"]),
                )

        for good in (
            "frames/0001.jpg",
            "evidence/ref.json",
            "media/opening.mp4",
            "Clear framing and coherent palette.",
        ):
            doc = valid_receipt()
            doc["dimensions"]["aesthetic"]["reason"] = good
            result = eval_schema.validate_eval_schema(doc)
            self.assertTrue(result["ok"], (good, result["errors"]))

    def test_nested_unknown_keys_and_nonfinite_numbers_are_rejected(self):
        doc = valid_receipt()
        doc["dimensions"]["aesthetic"]["evidence_refs"][0]["extra"] = "unexpected"
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("unknown keys" in item for item in result["errors"]))

        doc = valid_receipt()
        doc["dimensions"]["narrative"]["evidence_refs"][0]["frame_range"] = {
            "start": 0,
            "end": 48,
            "extra": 1,
        }
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("unknown fields" in item for item in result["errors"]))

        doc = valid_receipt()
        doc["hard_gates"]["items"][0]["extra"] = "unexpected"
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("unknown fields" in item for item in result["errors"]))

        doc = valid_receipt()
        doc["dimensions"]["aesthetic"]["confidence"] = float("inf")
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("non-finite" in item or "finite number" in item for item in result["errors"]))

    def test_unmeasured_dimension_forces_hold_even_with_high_scores(self):
        doc = valid_receipt()
        doc["dimensions"]["narrative"]["score"] = None
        doc["dimensions"]["narrative"]["confidence"] = None
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        evaluation = eval_schema.evaluate_hard_gates(doc)
        self.assertEqual(evaluation["status"], "unmeasured")
        self.assertEqual(evaluation["verdict"], "hold")
        self.assertEqual(evaluation["allowed_verdicts"], ["hold"])
        self.assertGreater(evaluation["mean_score"], 3.0)

    def test_blocking_hard_gate_failure_cannot_be_averaged_away(self):
        doc = valid_receipt()
        doc["dimensions"]["technical_hard"]["score"] = 1
        doc["dimensions"]["aesthetic"]["score"] = 4
        doc["dimensions"]["narrative"]["score"] = 4
        doc["dimensions"]["spatiotemporal_consistency"]["score"] = 4
        doc["dimensions"]["av_sync"]["score"] = 4
        for item in doc["hard_gates"]["items"]:
            if item["id"] == "technical.render_integrity":
                item["status"] = "fail"
                item["detail"] = "render integrity failed"
        doc["hard_gates"]["status"] = "fail"
        doc["verdict"] = "replace"
        result = eval_schema.validate_eval_schema(doc)
        self.assertTrue(result["ok"], result["errors"])
        evaluation = eval_schema.evaluate_hard_gates(doc)
        self.assertEqual(evaluation["status"], "fail")
        self.assertIn("technical.render_integrity", " ".join(evaluation["blocking_failures"]))
        self.assertEqual(evaluation["allowed_verdicts"], ["replace", "hold"])
        self.assertGreater(evaluation["mean_score"], 3.0)

        doc["verdict"] = "pass"
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("not allowed" in item for item in result["errors"]))

        doc["verdict"] = "hold"
        self.assertTrue(eval_schema.validate_eval_schema(doc)["ok"])

    def test_av_sync_failure_and_severe_spatiotemporal_failure_force_fail(self):
        doc = valid_receipt()
        for item in doc["hard_gates"]["items"]:
            if item["id"] == "av_sync.blocking_alignment":
                item["status"] = "fail"
        doc["hard_gates"]["status"] = "fail"
        doc["verdict"] = "replace"
        self.assertTrue(eval_schema.validate_eval_schema(doc)["ok"])

        doc = valid_receipt()
        doc["dimensions"]["spatiotemporal_consistency"]["score"] = 1
        doc["hard_gates"] = eval_schema.default_hard_gates("fail")
        doc["verdict"] = "replace"
        evaluation = eval_schema.evaluate_hard_gates(doc)
        self.assertEqual(evaluation["status"], "fail")
        self.assertIn("spatiotemporal_consistency:severe_score", evaluation["blocking_failures"])
        self.assertTrue(eval_schema.validate_eval_schema(doc)["ok"])

        doc["hard_gates"]["status"] = "pass"
        result = eval_schema.validate_eval_schema(doc)
        self.assertFalse(result["ok"])
        self.assertTrue(any("does not match computed" in item for item in result["errors"]))

    def test_low_hard_dimension_scores_cannot_hide_behind_passing_gate_items(self):
        for dimension_name in ("technical_hard", "av_sync"):
            for low_score in (0, 1):
                doc = valid_receipt()
                doc["dimensions"][dimension_name]["score"] = low_score
                doc["hard_gates"] = eval_schema.default_hard_gates("pass")
                doc["verdict"] = "pass"
                evaluation = eval_schema.evaluate_hard_gates(doc)
                self.assertEqual(evaluation["status"], "fail", (dimension_name, low_score))
                self.assertIn(
                    f"{dimension_name}:severe_score",
                    evaluation["blocking_failures"],
                )
                self.assertNotEqual(evaluation["verdict"], "pass")
                result = eval_schema.validate_eval_schema(doc)
                self.assertFalse(result["ok"], (dimension_name, low_score))
                self.assertTrue(
                    any("does not match computed" in item for item in result["errors"])
                )

                doc["hard_gates"]["status"] = "fail"
                doc["verdict"] = "hold"
                self.assertTrue(eval_schema.validate_eval_schema(doc)["ok"])

    def test_required_gate_unmeasured_blocks_pass(self):
        doc = valid_receipt()
        for item in doc["hard_gates"]["items"]:
            if item["id"] == "technical.media_decode":
                item["status"] = "unmeasured"
        doc["hard_gates"]["status"] = "unmeasured"
        doc["verdict"] = "hold"
        self.assertTrue(eval_schema.validate_eval_schema(doc)["ok"])
        evaluation = eval_schema.evaluate_hard_gates(doc)
        self.assertEqual(evaluation["status"], "unmeasured")
        self.assertEqual(evaluation["allowed_verdicts"], ["hold"])
        self.assertTrue(any("technical.media_decode" in item for item in evaluation["unmeasured"]))

    def test_unchecked_nonempty_forces_hold(self):
        doc = valid_receipt()
        doc["unchecked"] = ["audio was not listened to"]
        doc["hard_gates"]["status"] = "unmeasured"
        doc["verdict"] = "hold"
        self.assertTrue(eval_schema.validate_eval_schema(doc)["ok"])
        evaluation = eval_schema.evaluate_hard_gates(doc)
        self.assertEqual(evaluation["verdict"], "hold")
        self.assertIn("unchecked:nonempty", evaluation["unmeasured"])

    def test_independence_and_timestamp_are_enforced(self):
        doc = valid_receipt()
        doc["is_independent"] = False
        self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"])

        for bad_time in ("2026-12-19T09:00:00", "not-a-time", 123):
            doc = valid_receipt()
            doc["created_at"] = bad_time
            self.assertFalse(eval_schema.validate_eval_schema(doc)["ok"], bad_time)

    def test_cli_exit_codes_for_valid_and_invalid_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = root / "good.json"
            bad = root / "bad.json"
            good.write_text(json.dumps(valid_receipt()), encoding="utf-8")
            broken = valid_receipt()
            broken["dimensions"]["aesthetic"]["score"] = 99
            bad.write_text(json.dumps(broken), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = eval_schema.main([str(good)])
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            out = io.StringIO()
            with redirect_stdout(out):
                code = eval_schema.main([str(bad)])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out.getvalue())["ok"])

            dup = root / "dup.json"
            dup.write_text('{"a": 1, "a": 2}', encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = eval_schema.main([str(dup)])
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(out.getvalue())["errors"])


if __name__ == "__main__":
    unittest.main()
