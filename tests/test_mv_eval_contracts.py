"""Frozen exchange example and negative contract checks, also runnable without extras."""

import hashlib
import importlib.util
import json
import unittest
from fractions import Fraction

from avs.mv_eval_contracts import BUNDLE, RECORD, _schema, manifest_digest, validate_mv_eval_record
from avs.mv_eval_score import MAP, aggregate, efficiency

# Delimit synthetic digest words so they cannot be mistaken for credentials.
EXAMPLE = """{
  "schema_version": "mv_eval_record.v1",
  "record_id": "rec-07-v2",
  "synthetic": true,
  "task": {
    "id": "job-07",
    "batch_id": "pilot-01",
    "sample_id": "d07-r2",
    "direction_id": "D07",
    "direction": "叙事与图形交织",
    "mode": "C",
    "segment_id": "music-fixture-01@0-30",
    "seed": 701,
    "attempt": 2,
    "prior_sample_id": "d07-r1",
    "models": [{"role":"video","id":"demo-video","version":"1.0"},{"role":"code","id":"demo-code","version":"2.0"},{"role":"renderer","id":"demo-render","version":"1.1"}]
  },
  "protocol": {
    "protocol_version": "MV30-SDR-v1",
    "gate_version": "gate.1.0.0",
    "metric_version": "metric.1.0.0",
    "rubric_version": "bars.zh.1",
    "pair_version": "ring.1",
    "manifest_id": "mf-07-r2",
    "manifest_sha256": "bed27968~0114cac1~7b672a87~88f336f4~3f7c4a9a~8214d948~71e0f06c~3af6b917",
    "tool_lock_id": "demo-cpu.1",
    "exception_ids": []
  },
  "artifact": {
    "sha256": "f41ebc6d~019833c2~318a637d~04b15f32~0d6dc39a~48a99b32~126cf2cd~735140ef",
    "duration_ms": 30000,
    "audio_duration_ms": 30000,
    "container": "mp4",
    "video": {
      "codec": "h264",
      "profile": "High",
      "width": 1920,
      "height": 1080,
      "sar": "1:1",
      "scan": "progressive",
      "fps": "30/1",
      "timing": "CFR",
      "time_base": "1/90000",
      "pix_fmt": "yuv420p",
      "color_range": "tv",
      "primaries": "bt709",
      "transfer": "bt709",
      "matrix": "bt709",
      "bitrate_bps": 8400000
    },
    "audio": {"codec":"aac","profile":"LC","sample_rate_hz":48000,"channels":2,"bitrate_bps":224000}
  },
  "efficiency": {
    "currency": "CNY",
    "cost_policy": "incremental-demo-v1",
    "budget_cost": 10,
    "budget_s": 600,
    "total_cost": 10,
    "cost_per_s": 0.3333333333,
    "wall_s": 600,
    "quota_units": 0,
    "labor_min": 2,
    "first_pass": false,
    "reworked": true,
    "attempts": [{"id":"a1","generation":5,"render":1,"delivery":0,"other":0,"l0":"fail"},{"id":"a2","generation":2,"render":1,"delivery":1,"other":0,"l0":"pass"}],
    "critical_path_s": {"queue":50,"generation":260,"render":140,"rework_wait":80,"qc":70}
  },
  "l0": {
    "status": "complete",
    "result": "pass",
    "action": "none",
    "checks": [
      {"id":"G00","result":"pass","action":"none","error_codes":[],"observed":{"hash_ok":true,"decode_errors":0,"segment_ok":true},"evidence_id":"qc-07-0"},
      {"id":"G01","result":"pass","action":"none","error_codes":[],"observed":{"required":6,"missing":0,"max_abs_ms":0,"over_80":0},"evidence_id":"qc-07-1"},
      {"id":"G02","result":"pass","action":"none","error_codes":[],"observed":{"anchor_times_s":[1,5,10,15,20,25,29],"residual_ms":[10,10,10,10,10,10,10],"drift_ms":0,"lip_required":false},"evidence_id":"qc-07-2"},
      {"id":"G03","result":"pass","action":"none","error_codes":[],"observed":{"unapproved_black_frames":0,"freeze_ms":0,"flash_glitches":0},"evidence_id":"qc-07-3"},
      {"id":"G04","result":"pass","action":"none","error_codes":[],"observed":{"max_general_per_s":1,"max_red_per_s":0,"area_review":"clear"},"evidence_id":"qc-07-4"},
      {"id":"G05","result":"pass","action":"none","error_codes":[],"observed":{"gap_ms":0,"missing_packet_ms":0,"clip_clusters":0,"pops":0},"evidence_id":"qc-07-5"},
      {"id":"G06","result":"pass","action":"none","error_codes":[],"observed":{"overflow_px":0,"overlap_max":0,"protected_max":0.02,"missing_lines":0,"text_match":true},"evidence_id":"qc-07-6"},
      {"id":"G07","result":"pass","action":"none","error_codes":[],"observed":{"i_lufs":-14.2,"s_max_lufs":-10.6,"tp_dbtp":-2.3},"evidence_id":"qc-07-7"},
      {"id":"G08","result":"pass","action":"none","error_codes":[],"observed":{"frames":900,"max_pts_error_ticks":0,"duration_delta_ms":0,"spec_match":true},"evidence_id":"qc-07-8"}
    ],
    "events": []
  },
  "l1": {
    "status": "complete",
    "evidence_id": "features-07",
    "coverage_min": 0.94,
    "atoms": [
      {"id":"A01","raw_value":{"events":20,"targets":20,"cuts":8,"motion":12,"matched_cuts":6,"matched_motion":10,"weight_sum":16},"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A02","raw_value":0.45,"normalized_0_100":75,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A03","raw_value":0.02,"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A04","raw_value":0.11,"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A05","raw_value":0.13,"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A06","raw_value":0.084,"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A07","raw_value":0.04,"normalized_0_100":90,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A08","raw_value":0.75,"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A09","raw_value":4,"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A10","raw_value":7.2,"normalized_0_100":80,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"A11","raw_value":0.003,"normalized_0_100":90,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"U01","raw_value":0.6,"normalized_0_100":100,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"U02","raw_value":0.12,"normalized_0_100":100,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"U03","raw_value":0.11,"normalized_0_100":100,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"E01","raw_value":10,"normalized_0_100":66.666667,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"E02","raw_value":0.3333333333,"normalized_0_100":66.666667,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"E03","raw_value":600,"normalized_0_100":66.666667,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"E04","raw_value":1,"normalized_0_100":0,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"},
      {"id":"E05","raw_value":0,"normalized_0_100":0,"tool_version":"demo-cpu.1","category_offline_or_vlm":"offline"}
    ],
    "groups": {"R":80,"E":75,"T":80,"V":83,"L":82},
    "g": 1,
    "cap": 92,
    "offline_score": 80.25,
    "vlm": {"enabled":false,"status":"disabled","atoms":[]}
  },
  "l2": {
    "review_id": "rev-07",
    "reviewer": "owner",
    "blind_id": "anon-K7",
    "status": "sealed",
    "scores": {"V":4,"R":5,"L":4,"N":3,"W":4},
    "total": 77.5,
    "elapsed_s": 85,
    "novelty": "yes",
    "recognized": false,
    "failures": [{"id":"SEQ03","severity":"major","module":"片段编排","start_ms":18000,"end_ms":22000,"source":"owner"}],
    "note": "副歌第二次图形循环没有新变化，保留第一次。",
    "pair_ids": ["pair-01","pair-10","pair-11"],
    "owner_decision": "rework"
  },
  "ranking": {"snapshot_id":"bt-demo-01","node":0,"pairs":3,"score":70.2,"ci95":[40.41,70.81],"rank":1,"rank_ci95":[1,9],"bootstrap":"fixed_parametric","draws":2000,"seed":20261230,"lambda":1},
  "calibration": {"calibration_version":"cal.1.0.0","weights":{"R":0.25,"E":0.15,"T":0.2,"V":0.2,"L":0.2},"calibrated_score":80.25,"state":"prior"},
  "attribution": [{"source":"owner","ref":"SEQ03","priority":1,"action":"将第二次循环改为回应首段的形态变化，保留音乐和字轨。"},{"source":"offline","ref":"A02","priority":2,"action":"核对强弱段运动曲线，复做前不直接放大运动。"}],
  "audit": {
    "started_at": "2026-12-28T02:00:00Z",
    "qc_at": "2026-12-28T02:10:00Z",
    "sealed_at": "2026-12-28T03:01:25Z",
    "pairs_sealed_at": "2026-12-28T04:40:00Z",
    "revealed_at": "2026-12-28T04:41:00Z",
    "computed_at": "2026-12-28T04:42:00Z",
    "decided_at": "2026-12-28T04:45:00Z",
    "supersedes_id": null
  }
}
""".replace("~", "")


class TestContracts(unittest.TestCase):
    def test_manifest_integral_floats_and_preserved_types(self):
        integer = {"protocol": {"n": 1}, "rows": [{"grid": [0, 1, -2]}]}
        baseline = b'{"protocol":{"n":1},"rows":[{"grid":[0,1,-2]}]}'
        self.assertEqual(manifest_digest(integer), hashlib.sha256(baseline).hexdigest())
        decimal = {
            "protocol": {"n": 1.0, "manifest_sha256": "ignored"},
            "rows": [{"grid": [-0.0, 1.0, -2.0]}],
        }
        self.assertEqual(manifest_digest(decimal), manifest_digest(integer))
        self.assertIs(type(decimal["rows"][0]["grid"][1]), float)
        self.assertIn("manifest_sha256", decimal["protocol"])
        mixed = dict(decimal, values=[True, False, 0.5, 0.0])
        expected = baseline[:-1] + b',"values":[true,false,0.5,0]}'
        self.assertEqual(manifest_digest(mixed), hashlib.sha256(expected).hexdigest())
        for invalid in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ValueError):
                manifest_digest(dict(integer, values=[invalid]))

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "requires numerical detector")
    def test_dense_flash_receipt_size(self):
        import numpy as np

        from avs.mv_eval import attribution
        from avs.mv_eval_flash import Flash
        from avs.mv_eval_l0 import Ledger
        from avs.mv_eval_visual import glitches

        # Use numerical matrices only. Include the other gates, L1 and per-event
        # attribution in the serialized size, not just the detector's hit count.
        rec = json.loads(EXAMPLE)
        log = Ledger(
            {
                "protocol": {"target_duration_ms": 30000},
                "shots": [{"id": "s", "start_ms": 0, "end_ms": 30000, "dynamic": True}],
                "exceptions": [],
            }
        )
        for check in rec["l0"]["checks"]:
            if check["id"] not in ("G03", "G04"):
                log.observed[check["id"]] = check["observed"]
        scan = Flash()
        pts = [Fraction(i, 30) for i in range(900)]
        for i, t in enumerate(pts):
            scan.frame(t, np.full((8, 8, 3), [255, 0, 0] if i % 2 else [225] * 3, "u1"))
        scan.finish(log)
        outer = [(i, i + 1) for i in range(1, 899)]
        glitches(log, pts, [False] * 900, [0.0] + [0.7] * 899, outer)
        rec["l0"] = log.finish()
        rec["efficiency"]["attempts"][-1]["l0"] = rec["l0"]["result"]
        rec["attribution"] = attribution(rec["l0"], rec["l1"]["atoms"])
        rec["l2"] = rec["ranking"] = None
        validate_mv_eval_record(rec)
        if importlib.util.find_spec("jsonschema"):
            from jsonschema import Draft202012Validator

            Draft202012Validator(_schema(RECORD)).validate(rec)
        self.assertEqual(log.observed["G03"]["flash_glitches"], 898)
        g04 = rec["l0"]["checks"][4]
        self.assertEqual(g04["action"], "whole_fail")
        self.assertEqual(g04["error_codes"], ["E_FLASH_RISK"])
        self.assertEqual(g04["observed"]["area_review"], "blocked")
        self.assertEqual(len(log.events), 3)
        risks = [e for e in log.events if e["code"] == "E_FLASH_RISK"]
        self.assertEqual([e["unit"] for e in risks], ["general/s", "red/s"])
        for event in risks:
            self.assertEqual((event["start_ms"], event["end_ms"], event["value"]), (0, 29934, 15))
        payload = json.dumps(rec, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        self.assertLess(len(payload.encode()), 64 * 1024)

    def test_blueprint(self):
        rec = json.loads(EXAMPLE)
        self.assertEqual(validate_mv_eval_record(rec), rec)
        self.assertEqual(rec["record_id"], "rec-07-v2")
        self.assertEqual(rec["l2"]["total"], 77.5)
        self.assertEqual(rec["ranking"]["score"], 70.2)
        self.assertEqual(rec["l2"]["owner_decision"], "rework")
        summary = aggregate(rec["l1"]["atoms"])
        self.assertEqual(
            summary,
            {
                "status": "complete",
                "groups": {"R": 80, "E": 75, "T": 80, "V": 83, "L": 82},
                "g": 1,
                "cap": 92,
                "offline_score": 80.25,
            },
        )
        for x in rec["l1"]["atoms"][:14]:
            self.assertAlmostEqual(MAP[x["id"]](x["raw_value"]), x["normalized_0_100"])
        b = {
            "protocol": {"target_duration_ms": 30000, "tool_lock_id": "demo"},
            "efficiency_input": rec["efficiency"],
        }
        eff, atoms = efficiency(b, "pass", 30)
        self.assertEqual(eff["total_cost"], 10)
        self.assertEqual(eff["wall_s"], 600)
        self.assertAlmostEqual(eff["cost_per_s"], 1 / 3)
        self.assertEqual([x["raw_value"] for x in atoms[3:]], [1, 0])
        b["efficiency_input"]["attempts"][0]["other"] = None
        self.assertIsNone(efficiency(b, "pass", 30)[0]["total_cost"])

    @unittest.skipUnless(importlib.util.find_spec("jsonschema"), "optional independent validator")
    def test_draft(self):
        from jsonschema import Draft202012Validator

        for k in (BUNDLE, RECORD):
            Draft202012Validator.check_schema(_schema(k))
        self.assertEqual(
            list(Draft202012Validator(_schema(RECORD)).iter_errors(json.loads(EXAMPLE))), []
        )

    def test_tampering(self):
        for change in [
            lambda r: r.update(extra=1),
            lambda r: r["l1"]["atoms"][0].update(id="A02"),
            lambda r: r["l0"]["checks"][0].update(id="G01"),
            lambda r: r["l1"]["vlm"].update(enabled=True),
            lambda r: r["l1"].update(offline_score=99),
            lambda r: r["l1"].update(coverage_min=float("nan")),
            lambda r: r["task"].update(attempt=True),
            lambda r: r.update(artifact=None),
            lambda r: r["l0"].update(action="rework"),
            lambda r: r["efficiency"].update(total_cost=0),
            lambda r: r["ranking"].update(ci95=[90, 1]),
            lambda r: r["audit"].update(revealed_at=r["audit"]["qc_at"]),
        ]:
            doc = json.loads(EXAMPLE)
            change(doc)
            with self.assertRaises(ValueError):
                validate_mv_eval_record(doc)
