import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from avs import media, render

SCRIPT = (Path(__file__).resolve().parents[1]
          / ".agents/skills/avs-quality-review/scripts/evidence.py")
spec = importlib.util.spec_from_file_location("skill_evidence", SCRIPT)
skill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skill)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = root / "edit.json"
        self.movie = root / "take & test.mp4"
        self.sheet = root / "sheet %03d.jpg"
        self.doc = {
            "version": 1, "width": 64, "height": 64, "fps": 12,
            "shots": [
                {"id": "blink", "frames": 1, "color": "#ff0000"},
                {"id": "gap", "frames": 6, "color": "#000000"},
                {"id": "tail", "frames": 2, "color": "#ffffff"},
            ],
        }
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")

    def test_review_and_sheet_follow_timeline_order(self):
        receipt = render(self.project, self.movie)
        result = skill.evidence(self.project, self.movie, [7, 3, 1, 3], self.sheet)
        self.assertEqual(result["plan"], receipt["plan"])
        self.assertEqual(result["sha256"], hashlib.sha256(self.movie.read_bytes()).hexdigest())
        self.assertEqual(result["findings"][0]["shots"], ["gap"])
        self.assertEqual(result["samples"], [
            {"frame": n, "shot": shot} for n, shot in [
                (0, "blink"), (1, "gap"), (3, "gap"), (4, "gap"), (6, "gap"),
                (7, "tail"), (8, "tail"),
            ]
        ])
        self.assertEqual(result["sheet"], {"path": str(self.sheet), "columns": 3, "rows": 3})
        # Decode the actual JPEG, checking the centers of the seven occupied tiles.
        pixels = media._run("ffmpeg", "-nostdin", "-f", "mjpeg", "-i", self.sheet,
                            "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        width = 3 * 320 + 2 * 4
        self.assertEqual(len(pixels), width * width * 3)
        for i, expected in enumerate([(255, 0, 0)] + [(0, 0, 0)] * 4 + [(255, 255, 255)] * 2):
            row, col = divmod(i, 3)
            offset = ((row * 324 + 160) * width + col * 324 + 160) * 3
            for channel, value in enumerate(expected):
                self.assertAlmostEqual(pixels[offset + channel], value, delta=12)

    def test_reject_bad_indices_and_existing_output_before_decode(self):
        for frame in (-1, 9, True):
            with self.assertRaisesRegex(ValueError, "--at"):
                skill.evidence(self.project, self.movie, [frame])
        self.sheet.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "fresh"):
            skill.evidence(self.project, self.movie, sheet=self.sheet)
        self.assertEqual(self.sheet.read_bytes(), b"keep")

    def test_many_samples_require_no_sheet(self):
        self.doc["shots"][1]["frames"] = 40
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")
        render(self.project, self.movie)
        before = set(self.project.parent.iterdir())
        result = skill.evidence(self.project, self.movie, range(43))
        self.assertNotIn("sheet", result)
        self.assertEqual(len(result["samples"]), 43)
        with self.assertRaisesRegex(ValueError, "omit --sheet"):
            skill.evidence(self.project, self.movie, range(43), self.sheet)
        self.assertEqual(set(self.project.parent.iterdir()), before)

    def test_changed_movie_never_publishes_sheet(self):
        render(self.project, self.movie)
        with (
            patch.object(skill, "file_hash", side_effect=["before", "after"]),
            self.assertRaisesRegex(ValueError, "movie changed"),
        ):
            skill.evidence(self.project, self.movie, sheet=self.sheet)
        self.assertFalse(self.sheet.exists())
