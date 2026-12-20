"""Unit tests for the `avs.receipt.v1` contract and strict JSON helpers."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from avs import receipt


class ReceiptContractTests(unittest.TestCase):
    def test_status_and_exit_code_mapping(self) -> None:
        expected = {
            "ok": 0,
            "failed": 1,
            "needs_review": 2,
            "abstain": 2,
        }
        self.assertEqual(receipt.EXIT_CODES, expected)
        for status, code in expected.items():
            doc = receipt.make_receipt("avs.test", status)
            self.assertEqual(doc["schema_version"], "avs.receipt.v1")
            self.assertEqual(doc["command"], "avs.test")
            self.assertEqual(doc["status"], status)
            self.assertEqual(doc["exit_code"], code)
            self.assertIn("next_action", doc)
            if status == "ok":
                self.assertIsNone(doc["next_action"])
            else:
                self.assertTrue(doc["next_action"])
            result = receipt.validate_receipt(doc)
            self.assertTrue(result["ok"], result["errors"])

    def test_deterministic_fields_and_roundtrip(self) -> None:
        kwargs = {
            "started_at": "2026-12-19T09:00:00.000Z",
            "elapsed_s": 0.25,
            "tool_versions": {"python": "3.12.10"},
            "inputs": [{"role": "root", "path": "."}],
            "artifacts": [{"path": "out/report.json", "sha256": "a" * 64}],
            "metrics": {"count": 3, "ratio": 0.5, "clean": True},
            "findings": [
                {
                    "code": "sample_warning",
                    "severity": "warning",
                    "message": "Non-blocking note",
                    "path": "docs/note.md",
                    "line": 2,
                    "dimension": "structure",
                }
            ],
            "warnings": ["minor note"],
            "error": None,
            "next_action": None,
        }
        first = receipt.make_receipt("avs.sample", "ok", **kwargs)
        second = receipt.make_receipt("avs.sample", "ok", **kwargs)
        self.assertEqual(first, second)
        self.assertEqual(receipt.dumps_receipt(first), receipt.dumps_receipt(second))
        parsed = receipt.loads_strict_json(receipt.dumps_receipt(first))
        self.assertEqual(parsed, first)

    def test_exit_code_mismatch_and_bool_rejected(self) -> None:
        with self.assertRaises(ValueError):
            receipt.make_receipt("avs.test", "ok", exit_code=1)
        with self.assertRaises(ValueError):
            receipt.make_receipt("avs.test", "failed", exit_code=0)
        with self.assertRaises(ValueError):
            receipt.make_receipt("avs.test", "ok", exit_code=False)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            receipt.make_receipt("avs.test", "failed", exit_code=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            receipt.make_receipt("avs.test", "ok", elapsed_s=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            receipt.make_receipt("avs.test", "unknown")

    def test_validate_rejects_missing_and_unknown_top_level_fields(self) -> None:
        doc = receipt.make_receipt("avs.test", "ok")
        del doc["warnings"]
        res_missing = receipt.validate_receipt(doc)
        self.assertFalse(res_missing["ok"])
        self.assertTrue(any("warnings" in err for err in res_missing["errors"]))

        doc_missing_action = receipt.make_receipt("avs.test", "ok")
        del doc_missing_action["next_action"]
        res_missing_action = receipt.validate_receipt(doc_missing_action)
        self.assertFalse(res_missing_action["ok"])
        self.assertTrue(
            any("next_action" in err for err in res_missing_action["errors"])
        )

        doc2 = receipt.make_receipt("avs.test", "ok")
        doc2["unexpected_key"] = 123
        res_unknown = receipt.validate_receipt(doc2)
        self.assertFalse(res_unknown["ok"])
        self.assertTrue(any("unexpected_key" in err for err in res_unknown["errors"]))

    def test_next_action_contract_defaults_and_validation(self) -> None:
        ok_doc = receipt.make_receipt("avs.test", "ok")
        self.assertIsNone(ok_doc["next_action"])
        self.assertTrue(receipt.validate_receipt(ok_doc)["ok"])

        for hint in ("inspect output", "rerun with --verbose"):
            hinted = receipt.make_receipt("avs.test", "ok", next_action=hint)
            self.assertEqual(hinted["next_action"], hint)
            self.assertTrue(receipt.validate_receipt(hinted)["ok"])

        for status, expected_action in (
            ("failed", "fix_error"),
            ("needs_review", "review_input"),
            ("abstain", "abstain"),
        ):
            doc = receipt.make_receipt("avs.test", status)
            self.assertEqual(doc["next_action"], expected_action)
            self.assertTrue(receipt.validate_receipt(doc)["ok"])

        retryable = receipt.make_receipt(
            "avs.test",
            "failed",
            error={"code": "transient", "message": "try later", "retryable": True},
        )
        self.assertEqual(retryable["next_action"], "retry")
        self.assertTrue(receipt.validate_receipt(retryable)["ok"])

        for bad_action in (123, True, 1.5, [], {}, ""):
            bad_doc = receipt.make_receipt("avs.test", "ok")
            bad_doc["next_action"] = bad_action
            res = receipt.validate_receipt(bad_doc)
            self.assertFalse(res["ok"], f"expected failure for next_action={bad_action!r}")
            with self.assertRaises(ValueError):
                receipt.make_receipt("avs.test", "ok", next_action=bad_action)

        for status in ("failed", "needs_review", "abstain"):
            for bad_action in (
                None,
                "",
                "   ",
                "pass",
                "passed",
                "ok",
                "ready",
                "success",
                "done",
                "none",
                "null",
                "noop",
                "no-op",
                "no_action",
                "no action needed",
                "PASS",
                " Ready! ",
            ):
                doc = receipt.make_receipt("avs.test", status)
                doc["next_action"] = bad_action
                res = receipt.validate_receipt(doc)
                self.assertFalse(
                    res["ok"],
                    f"expected failure for status={status!r}, next_action={bad_action!r}",
                )
                self.assertTrue(
                    any("next_action" in err for err in res["errors"]), res["errors"]
                )

        for action in ("fix_error", "review_input", "abstain", "retry", "fix_input"):
            doc = receipt.make_receipt("avs.test", "failed", next_action=action)
            self.assertTrue(receipt.validate_receipt(doc)["ok"], action)

    def test_validate_rejects_non_finite_and_invalid_types(self) -> None:
        for bad_elapsed in (math.nan, math.inf, -math.inf, -0.1, False, "0"):
            doc = receipt.make_receipt("avs.test", "ok")
            doc["elapsed_s"] = bad_elapsed
            res = receipt.validate_receipt(doc)
            self.assertFalse(res["ok"], f"expected failure for elapsed_s={bad_elapsed!r}")

        doc = receipt.make_receipt("avs.test", "ok")
        doc["metrics"] = {"score": float("nan")}
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc = receipt.make_receipt("avs.test", "ok")
        doc["metrics"] = {"items": (1, 2)}
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc = receipt.make_receipt("avs.test", "ok")
        doc["exit_code"] = False
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc = receipt.make_receipt("avs.test", "ok")
        doc["started_at"] = "2026-12-19"
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        for bad_root in (None, [], "string", 42):
            res = receipt.validate_receipt(bad_root)
            self.assertFalse(res["ok"])

    def test_validate_rejects_circular_reference_without_crashing(self) -> None:
        doc = receipt.make_receipt("avs.test", "ok")
        loop: dict[str, object] = {}
        loop["self"] = loop
        doc["metrics"] = loop
        res = receipt.validate_receipt(doc)
        self.assertFalse(res["ok"])
        self.assertTrue(any("circular" in err for err in res["errors"]))

    def test_validate_findings_and_error_shape(self) -> None:
        doc = receipt.make_receipt("avs.test", "failed")
        doc["findings"] = [{"code": "x", "severity": "critical", "message": "bad"}]
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc["findings"] = [{"code": "x", "severity": "blocker", "message": "bad", "line": True}]
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc["findings"] = [{"code": "x", "severity": "blocker", "message": "bad", "extra": 1}]
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc["findings"] = [{"code": "x", "severity": "blocker", "message": "bad"}]
        doc["error"] = {"code": "err", "message": "boom"}
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc["error"] = {"code": "err", "message": "boom", "retryable": 0}
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc["error"] = {"code": "err", "message": "boom", "retryable": False, "extra": True}
        self.assertFalse(receipt.validate_receipt(doc)["ok"])

        doc["error"] = {"code": "err", "message": "boom", "retryable": False}
        self.assertTrue(receipt.validate_receipt(doc)["ok"])

    def test_validate_rejects_absolute_or_traversal_paths(self) -> None:
        for bad_path in ("../escape.txt", "/etc/passwd", "C:/Users/private/a.mp4", "a\\b.txt"):
            doc = receipt.make_receipt("avs.test", "ok")
            doc["inputs"] = [{"path": bad_path}]
            self.assertFalse(receipt.validate_receipt(doc)["ok"], bad_path)

            doc2 = receipt.make_receipt("avs.test", "ok")
            doc2["artifacts"] = [bad_path]
            self.assertFalse(receipt.validate_receipt(doc2)["ok"], bad_path)

    def test_strict_json_rejects_duplicate_keys_nan_and_invalid_utf8(self) -> None:
        with self.assertRaises(ValueError):
            receipt.loads_strict_json('{"a": 1, "a": 2}')
        with self.assertRaises(ValueError):
            receipt.loads_strict_json('{"x": NaN}')
        with self.assertRaises(ValueError):
            receipt.loads_strict_json('{"x": Infinity}')
        with self.assertRaises(ValueError):
            receipt.loads_strict_json(b"\xff\xfe\x00\x00")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dup.json"
            path.write_text('{"k": 1, "k": 2}', encoding="utf-8")
            with self.assertRaises(ValueError):
                receipt.load_json_file(path)
            big = Path(tmp) / "big.json"
            big.write_text('{"a": "' + "x" * 64 + '"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                receipt.load_json_file(big, max_bytes=32)

    def test_validate_rejects_unhashable_status_and_severity(self) -> None:
        for bad_val in ([], {}, 123, None, True):
            doc = receipt.make_receipt("avs.test", "ok")
            doc["status"] = bad_val
            res = receipt.validate_receipt(doc)
            self.assertFalse(res["ok"], f"expected failure for status={bad_val!r}")
            self.assertTrue(any("status:" in err for err in res["errors"]), res["errors"])

            doc2 = receipt.make_receipt("avs.test", "failed")
            doc2["findings"] = [{"code": "x", "severity": bad_val, "message": "bad"}]
            res2 = receipt.validate_receipt(doc2)
            self.assertFalse(res2["ok"], f"expected failure for severity={bad_val!r}")
            self.assertTrue(any("severity:" in err for err in res2["errors"]), res2["errors"])

            with self.assertRaises(ValueError):
                receipt.make_receipt("avs.test", bad_val)  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            receipt.detect_tool_versions(([],))  # type: ignore[arg-type]

    def test_detect_tool_versions_handles_missing_tools(self) -> None:
        with mock.patch("avs.receipt.shutil.which", return_value=None):
            versions = receipt.detect_tool_versions(("python", "ffmpeg", "ffprobe"))
        self.assertIn("python", versions)
        self.assertNotIn("ffmpeg", versions)
        self.assertNotIn("ffprobe", versions)
        with self.assertRaises(ValueError):
            receipt.detect_tool_versions(("not_allowed",))


if __name__ == "__main__":
    unittest.main()
