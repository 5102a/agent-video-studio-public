"""Offline director contracts. No media or model is required."""

import json
import tempfile
import unittest
from pathlib import Path

from avs.director import direct


class DirectorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.beat = {"id": "hook", "intent": "Open", "tags": ["wheel", "hook"]}
        self.brief = {"version": 1, "title": "Spin", "width": 1280, "height": 720,
                      "fps": 24, "frames": 12, "beats": [self.beat]}
        self.clip = {"path": "media/a.mp4", "width": 640, "height": 360, "fps": 24,
                     "frames": 12, "description": "Wide", "tags": ["hook", "wheel", "blue"]}
        self.clips = {"a": self.clip}
        self.catalog = {"version": 1, "components": self.clips}

    def save(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def plan(self, proposal=None):
        decisions = self.save("choices.json", proposal) if proposal is not None else None
        return direct(self.save("brief.json", self.brief), self.save("catalog.json", self.catalog),
                      decisions=decisions)

    def test_hard_filters_precede_priority(self):
        for key, override in (("short", {"frames": 11}), ("slow", {"fps": 12}),
                              ("square", {"height": 640}), ("partial", {"tags": ["hook"]})):
            self.clips[key] = {**self.clip, "priority": 99, **override}
        self.clips["z"] = {**self.clip, "priority": 1}
        self.beat.update(caption="开场", motion=True)
        self.catalog["audio"] = "media/score.wav"
        result = self.plan()
        self.assertEqual(result["audio"], "media/score.wav")
        shot, = result["shots"]
        self.assertEqual(shot["candidates"], ["z", "a"])
        self.assertEqual((shot["selected"], shot["route"]), ("z", "rule"))
        self.assertEqual(shot["caption"], "开场")
        self.assertTrue(shot["motion"])
        del self.clips["a"], self.clips["z"]
        with self.assertRaisesRegex(ValueError, "hook"):
            self.plan()

    def test_tie_requires_review_and_fresh_eligible_choice(self):
        self.clips["b"] = {**self.clip, "path": "b.mp4"}
        self.clips["short"] = {**self.clip, "frames": 1}
        result = self.plan()
        shot, = result["shots"]
        self.assertEqual(result["unresolved"], ["hook"])
        self.assertEqual((shot["route"], shot["selected"]), ("review", None))
        self.assertFalse(shot["motion"])
        self.assertNotIn("caption", shot)
        self.catalog["components"] = dict(reversed(self.clips.items()))
        self.assertEqual(self.plan(), result)
        choice = {"component": "b", "reason": "Closer framing"}
        proposal = {"fingerprint": result["fingerprint"], "choices": {"hook": choice}}
        resolved = self.plan(proposal)
        self.assertEqual(resolved["unresolved"], [])
        shot, = resolved["shots"]
        self.assertEqual((shot["route"], shot["selected"], shot["reason"]),
                         ("agent", "b", "Closer framing"))
        for choices in ({"missing": choice}, {"hook": {**choice, "component": "short"}},
                        {"hook": {**choice, "reason": " "}}, {"hook": {**choice, "path": "a"}}):
            with self.subTest(choices=choices), self.assertRaises(ValueError):
                self.plan({**proposal, "choices": choices})
        self.beat["intent"] = "Close"
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.plan(proposal)
        self.beat["intent"] = "Open"
        self.clip["description"] = "Revised"
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.plan(proposal)

    def test_frame_apportionment(self):
        for frames, weights, expected in ((8, [1, 1, 1], [3, 3, 2]), (12, [1, 3], [3, 9]),
                                          (9, [100000, 1, 1], [7, 1, 1]), (2, [1, 99], [1, 1])):
            self.brief.update(frames=frames, beats=[{**self.beat, "id": str(i), "weight": w}
                                                    for i, w in enumerate(weights)])
            shots = self.plan()["shots"]
            self.assertEqual([s["frames"] for s in shots], expected)
            self.assertEqual([0] + [s["end"] for s in shots], [s["start"] for s in shots] + [frames])
        self.brief["frames"] = 1
        with self.assertRaises(ValueError):
            self.plan()

    def test_invalid_data(self):
        for obj, field, value in (
                (self.brief, "version", True), (self.brief, "width", 641),
                (self.brief, "beats", [self.beat, self.beat]), (self.beat, "weight", False),
                (self.beat, "weight", 0), (self.beat, "motion", 1), (self.beat, "tags", []),
                (self.beat, "caption", "a --> b"), (self.beat, "tags", ["bad tag"]),
                (self.clip, "tags", ["hook", "hook", "wheel"]), (self.clip, "priority", True),
                (self.clip, "path", "../a.mp4"), (self.clip, "path", "CON.mp4"),
                (self.clip, "path", "C:/a.mp4"), (self.catalog, "audio", "music.mp4"),
                (self.catalog, "cmd", "never")):
            before = obj.copy()
            try:
                obj[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    self.plan()
            finally:
                obj.clear()
                obj.update(before)

    def test_reject_duplicate_keys_and_oversized_inputs(self):
        path = self.root / "brief.json"
        catalog = self.save("catalog.json", self.catalog)
        valid = json.dumps(self.brief)
        for data in ('{"version": 1,' + valid[1:], valid + " " * 1024**2):
            path.write_text(data, encoding="utf-8")
            with self.assertRaises(ValueError):
                direct(path, catalog)
