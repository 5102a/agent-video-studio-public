import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from avs.cast import resolve_cast


class CastTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name) / "project.json"
        self.path = Path(folder.name) / "cast.json"
        self.project.write_text(json.dumps({
            "version": 1, "width": 640, "height": 360, "fps": 24, "markers": {"cut": 12},
            "shots": [{"id": "a", "color": "#000000", "until": "cut"},
                      {"id": "b", "color": "#ffffff", "frames": 6}],
        }), encoding="utf-8")
        self.doc = {
            "version": 1,
            "assets": {
                "sun": {"kind": "character", "version": 2,
                        "params": {"color": "gold", "x": 0, "lit": True}},
                "dock": {"kind": "set", "version": 1, "params": {}},
                "star": {"kind": "prop", "version": 1, "params": {}},
            },
            "shots": {
                "b": {"uses": ["sun", "dock"], "camera": "near", "action": "wait"},
                "a": {"uses": ["sun", "dock", "star"], "camera": "wide", "action": "meet",
                      "overrides": {"sun": {"color": "red", "x": -1.25}}},
            },
        }

    def resolve(self, doc):
        self.path.write_text(json.dumps(doc), encoding="utf-8")
        return resolve_cast(self.path, self.project)

    def test_timeline_and_isolated_overrides(self):
        result = self.resolve(self.doc)
        self.assertEqual(list(result), ["a", "b"])
        self.assertEqual(result["b"], {
            "id": "b", "start": 12, "end": 18, "width": 640, "height": 360, "fps": 24,
            "camera": "near", "action": "wait",
            "assets": {k: self.doc["assets"][k] for k in ("sun", "dock")},
        })
        self.assertEqual(result["a"]["assets"]["sun"], {
            "kind": "character", "version": 2, "params": {"color": "red", "x": -1.25, "lit": True},
        })
        result["a"]["assets"]["dock"]["params"]["x"] = 1
        self.assertEqual(result["b"]["assets"]["dock"]["params"], {})

    def test_invalid_structure_and_references(self):
        for field, values in {
            "version": [True, 2],
            "extra": [0],
            "assets": [[], {}],
            "assets.star.version": [True, 0, -1, 1.5],
            "assets.star.kind": ["video", [], "set"],
            "assets.star.path": ["source.py"],
            "assets.star.params": [[], {"bad id": 0}, {"x": None}, {"x": {}}, {"x": float("inf")}],
            "shots": [[], {}],
            "shots.extra": [self.doc["shots"]["a"]],
            "shots.a.camera": ["", "bad id"],
            "shots.a.action": [None, "run()"],
            "shots.a.script": ["source.py"],
            "shots.a.uses": ["dock", [], ["sun"], ["dock", "dock"], ["dock", "missing"], [[]]],
            "shots.a.overrides": [None, {"sun": []}, {"missing": {}}],
            "shots.a.overrides.sun": [{"new": 1}, {"lit": 1}, {"x": False}, {"color": 1},
                                      {"x": float("nan")}, {"x": []}],
            "shots.b.overrides": [{"star": {}}],
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    doc = deepcopy(self.doc)
                    *parts, key = field.split(".")
                    target = doc
                    for part in parts:
                        target = target[part]
                    target[key] = value
                    with self.assertRaises(ValueError):
                        self.resolve(doc)

    def test_duplicate_keys_and_input_limit(self):
        raw = json.dumps(self.doc)
        for invalid in (raw.replace('"x": 0', '"x": 0, "x": 1'), raw + " " * 1048576):
            self.path.write_text(invalid, encoding="utf-8")
            with self.assertRaises(ValueError):
                resolve_cast(self.path, self.project)
