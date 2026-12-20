import json
import tempfile
import unittest
from pathlib import Path

from examples.beacon.produce import HERE, breakdown


class BeaconTests(unittest.TestCase):
    def test_local_and_global_costumes(self):
        source = HERE / "cast.json"
        original = breakdown(source)
        self.assertEqual([s["start"] for s in original.values()], list(range(0, 720, 120)))
        self.assertEqual(original["dawn"]["end"], 720)
        self.assertEqual(len({shot["camera"] for shot in original.values()}), 6)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "changes.json"
            cast = json.loads(source.read_text(encoding="utf-8"))
            cast["shots"]["reply"]["overrides"] = {"moss": {"color": "#C294FF"}}
            path.write_text(json.dumps(cast), encoding="utf-8")
            local = breakdown(path)
            self.assertEqual([k for k in local if local[k] != original[k]], ["reply"])
            cast["assets"]["moss"]["params"]["color"] = "#E0FF93"
            path.write_text(json.dumps(cast), encoding="utf-8")
            updated = breakdown(path)
            self.assertEqual([k for k in local if local[k] != updated[k]], ["dusk", "lift", "dawn"])
            self.assertEqual(updated["reply"]["assets"]["moss"]["params"]["color"], "#C294FF")

    def test_rejects_unknown_camera_and_broken_rig(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "invalid.json"
            for key, value in (("camera", "no-such-lens"), ("action", "other"),
                               ("uses", ["moss", "harbor"]), ("overrides", {"pip": {"x": 100}})):
                with self.subTest(key=key):
                    doc = json.loads((HERE / "cast.json").read_text(encoding="utf-8"))
                    doc["shots"]["dusk"][key] = value
                    path.write_text(json.dumps(doc), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        breakdown(path)
