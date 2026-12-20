import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from avs import media, produce, review
from avs.production import _save


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = self.root / "local clips"
        self.library.mkdir()
        self.output = self.root / "take"
        self.brief = {
            "version": 1, "title": "Test", "width": 160, "height": 90, "fps": 12,
            "frames": 72,
            "beats": [
                {"id": "first", "intent": "motion", "tags": ["hook"], "motion": True},
                {"id": "second", "intent": "end", "tags": ["end"], "motion": True},
            ],
        }
        self.components = {}
        for key, source, tag, priority in [
            ("moving", "testsrc2=size=160x90:rate=12", "hook", 1),
            ("still", "color=c=red:s=160x90:r=12", "hook", 10),
            ("closing", "testsrc2=size=160x90:rate=12,hflip", "end", 1),
        ]:
            name = key + ".mp4"
            media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i", source,
                       "-frames:v", "36", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                       self.library / name)
            self.components[key] = {
                "path": name, "tags": [tag], "priority": priority, "frames": 36,
                "width": 160, "height": 90, "fps": 12, "description": key,
            }

    def produce_take(self, repairs=1):
        brief = self.root / "brief.json"
        catalog = self.library / "catalog.json"
        brief.write_text(json.dumps(self.brief), encoding="utf-8")
        catalog.write_text(json.dumps({"version": 1, "components": self.components}),
                           encoding="utf-8")
        return produce(brief, catalog, self.output, cache=self.root / "cache", repairs=repairs)

    def check_round(self, number, report, opening):
        folder = self.output / f"round-{number:02d}"
        result = review(folder / "project.json", folder / "video.mp4")
        self.assertEqual(result["frames"], 72)
        self.assertEqual(report["choices"], {"first": opening, "second": "closing"})
        self.assertEqual(report["findings"], result["findings"])
        expected = [("freeze", ["first"])] if opening == "still" else []
        self.assertEqual([(f["kind"], f["shots"]) for f in result["findings"]], expected)

    def test_repair_preserves_both_takes_and_reuses_unaffected_shot(self):
        report = self.produce_take()
        self.assertEqual(report["state"], "ready")
        before, after = report["rounds"]
        self.check_round(1, before, "still")
        self.check_round(2, after, "moving")
        self.assertEqual([(s["id"], s["state"]) for s in after["shots"]],
                         [("first", "built"), ("second", "hit")])
        self.assertEqual(before["shots"][1]["key"], after["shots"][1]["key"])
        self.assertNotEqual(before["shots"][0]["key"], after["shots"][0]["key"])

        with self.assertRaises((FileExistsError, ValueError)):
            self.produce_take()
        self.check_round(1, before, "still")
        self.check_round(2, after, "moving")

    def test_zero_budget_keeps_unresolved_take(self):
        report = self.produce_take(repairs=0)
        self.assertEqual(report["state"], "needs_review")
        self.assertEqual(len(report["rounds"]), 1)
        self.check_round(1, report["rounds"][0], "still")
        self.assertFalse((self.output / "round-02").exists())

    def test_no_matching_alternative_stops_without_retrying(self):
        self.components["moving"]["tags"] = ["other"]
        report = self.produce_take()
        self.assertEqual(report["state"], "needs_review")
        self.assertEqual(len(report["rounds"]), 1)
        self.check_round(1, report["rounds"][0], "still")
        self.assertFalse((self.output / "round-02").exists())

    def test_rejects_existing_clip_outside_catalog_directory(self):
        (self.library / "still.mp4").rename(self.root / "outside.mp4")
        self.components["still"]["path"] = "../outside.mp4"
        with self.assertRaises(ValueError):
            self.produce_take()
        self.assertFalse(list(self.output.rglob("video.mp4")))

    def test_failed_repair_keeps_validated_original(self):
        (self.library / "moving.mp4").unlink()
        report = self.produce_take()
        self.assertEqual(report["reason"], "repair_failed")
        self.check_round(1, report["rounds"][0], "still")
        self.assertFalse((self.output / "round-02").exists())

    def test_failed_repair_review_write_keeps_only_complete_rounds(self):
        def fail_second_review(path, value):
            if path.name == "review.json" and value["take"] == "round-02":
                path.write_text("{", encoding="utf-8")
                raise OSError("interrupted review write")
            _save(path, value)

        with patch("avs.production._save", fail_second_review):
            report = self.produce_take()
        self.assertEqual(report["reason"], "repair_failed")
        self.assertEqual(report["state"], "needs_review")
        first, = report["rounds"]
        self.check_round(1, first, "still")
        self.assertEqual(json.loads((self.output / "round-01/review.json").read_bytes()), first)
        self.assertFalse((self.output / "round-02").exists())

    def test_ambiguous_choice_does_not_render(self):
        self.components["moving"]["priority"] = 10
        report = self.produce_take()
        self.assertEqual(report["reason"], "selection_required")
        self.assertEqual(report["rounds"], [])
        self.assertFalse(list(self.output.rglob("*.mp4")))

    def test_brief_motion_under_detector_window_requires_review(self):
        self.brief["frames"] = 24
        report = self.produce_take()
        self.assertEqual(report["state"], "needs_review")
        self.assertEqual(report["reason"], "motion_window_too_short")

    def test_stale_media_cannot_replay_decision(self):
        from avs import direct
        from avs.cache import file_hash

        self.components["moving"]["priority"] = 10
        report = self.produce_take()
        choice = self.root / "choice.json"
        clip = self.library / "moving.mp4"
        choice.write_text(json.dumps({
            "fingerprint": report["fingerprint"],
            "choices": {"first": {"component": "moving", "reason": "motion",
                                  "sha256": file_hash(clip)}},
        }), encoding="utf-8")
        brief = self.root / "brief.json"
        catalog = self.library / "catalog.json"
        self.assertFalse(direct(brief, catalog, decisions=choice)["unresolved"])
        clip.write_bytes((self.library / "still.mp4").read_bytes())
        with self.assertRaisesRegex(ValueError, "digest"):
            produce(brief, catalog, self.root / "new", cache=self.root / "cache", decisions=choice)

    def test_creative_verdict_applies_to_one_take_only(self):
        self.components["still"]["priority"] = 0
        self.components["still"]["path"] = "closing.mp4"
        clean = self.produce_take()
        path = self.root / "critique.json"
        comments = {"fingerprint": clean["fingerprint"], "reviews": {
            clean["rounds"][0]["final"]["sha256"]: {
                "verdict": "replace", "shots": ["first"], "reason": "use mirrored diagram"}}}
        path.write_text(json.dumps(comments), encoding="utf-8")
        report = produce(self.root / "brief.json", self.library / "catalog.json",
                         self.root / "change", cache=self.root / "cache", critique=path)
        self.assertEqual(report["state"], "needs_review")
        self.assertEqual(report["reason"], "creative_review_required")
        self.assertEqual(len(report["rounds"]), 2)
        self.assertEqual(report["rounds"][1]["choices"]["first"], "still")
        self.assertIsNone(report["rounds"][1]["critique"])
