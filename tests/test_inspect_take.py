import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from avs import media
from avs.cache import file_hash
from avs.inspect_take import SIDE, _loop, _motion, inspect_take


class InspectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "edit.json"
        self.movie = self.root / "first take.mp4"
        self.output = self.root / "evidence"
        self.boxes = self.project.with_suffix(".text.json")
        self.doc = {
            "version": 1, "width": 64, "height": 96, "fps": 12,
            "shots": [{"id": "a", "frames": 6, "color": "#000000", "caption": "Hello"},
                      {"id": "b", "frames": 6, "color": "#ffffff"}],
        }

    def render(self):
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")
        media.render(self.project, self.movie)

    def inspect(self, **options):
        return inspect_take(self.project, self.movie, self.output, **options)

    def test_evidence_and_pending_critique(self):
        self.render()
        box = {"shot": "a", "start": 1, "end": 4, "x": -1, "y": 2, "width": 64, "height": 16}
        self.boxes.write_text(json.dumps({"boxes": [box]}), encoding="utf-8")
        report = self.inspect(loop=True)
        self.assertEqual(report, json.loads((self.output / "report.json").read_bytes()))
        self.assertEqual(report["sha256"], file_hash(self.movie))
        self.assertTrue(report["loop"]["flagged"])
        self.assertEqual(report["creative_review"], "pending")
        self.assertIsNone(report["audio"])
        self.assertIn("audio: no track", report["unchecked"])
        self.assertEqual(report["text"][0]["flags"], ["short"])
        self.assertEqual(report["text"][1]["flags"],
                         ["overflow_x", "unsafe_x", "unsafe_y", "short"])
        self.assertTrue(all(r["low_motion"] and not r["flashes"] for r in report["motion"]))
        self.assertEqual([s["frame"] for s in report["feed"]["samples"]], [3, 9])
        sheet = self.output / "feed.jpg"
        self.assertTrue(sheet.read_bytes().startswith(b"\xff\xd8"))
        template = json.loads((self.output / "critique.template.json").read_bytes())
        self.assertIsNone(template["fingerprint"])
        self.assertEqual(template["reviews"][report["sha256"]]["verdict"], "hold")
        with self.assertRaises(FileExistsError):
            self.inspect()
        self.assertEqual(report, json.loads((self.output / "report.json").read_bytes()))

    def test_full_sheet_at_shot_limit(self):
        self.doc["shots"] = [{"id": "long", "frames": 192, "color": "#123456"}]
        self.render()
        shots = [{"id": str(i), "start": i * 192 // 128, "end": (i+1) * 192 // 128}
                 for i in range(128)]
        from avs.inspect_take import _feed

        feed, jpeg = _feed(self.movie, shots)
        self.assertEqual([s["frame"] for s in feed["samples"]],
                         [(s["start"] + s["end"]) // 2 for s in shots])
        self.assertEqual(feed["columns"], 8)
        self.assertTrue(jpeg.endswith(b"\xff\xd9"))

    def test_flash_and_relative_loop(self):
        dark, bright = bytes(SIDE**2), bytes([255]) * SIDE**2
        frames = [dark, dark, bright, dark, dark]
        row = _motion({"start": 0, "end": 5, "id": "one"}, frames)
        self.assertEqual([f["frame"] for f in row["flashes"]], [2])
        self.assertFalse(row["low_motion"])
        self.assertAlmostEqual(_loop(frames)["seam_ssim"], 1)
        # Every step is as large as the seam, so low SSIM alone is insufficient.
        self.assertFalse(_loop([dark, bright, dark, bright])["flagged"])

    def test_hold_does_not_mask_one_pixel_or_a_flash(self):
        dark = bytes(SIDE**2)
        small = b"\x01" + dark[1:]
        bright = bytes([255]) * len(dark)
        frames = [dark] * 10 + [small, small, bright, small, small]
        row = _motion({"id": "hold", "start": 0, "end": len(frames)}, frames)
        self.assertEqual([f["frame"] for f in row["flashes"]], [12])
        self.assertAlmostEqual(row["mean_mad"], (510 - 1 / len(dark)) / 14)

    def test_tone(self):
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "sine=frequency=1000:sample_rate=48000:duration=1", self.root / "tone.wav")
        self.doc.update(audio="tone", assets={"tone": {"kind": "audio", "path": "tone.wav"}})
        self.render()
        report = self.inspect(lufs=-14)
        audio = report["audio"]
        self.assertAlmostEqual(audio["integrated_lufs"], -21, delta=2)
        self.assertAlmostEqual(audio["true_peak_dbtp"], -18, delta=3)
        self.assertTrue(audio["off_target"])
        self.assertFalse(audio["high_peak"])
        self.assertIsNone(report["loop"])
        self.assertIn("text geometry: no boxes", report["unchecked"])

    def test_invalid_inputs_and_changed_movie_leave_no_directory(self):
        self.render()
        with self.assertRaises(ValueError):
            self.inspect(lufs=float("nan"))
        self.boxes.write_text('{"boxes": [], "boxes": []}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.inspect()
        self.boxes.write_text('{"boxes": [{"shot":"a","start":0,"end":7,'
                              '"x":0,"y":1,"width":64,"height":1}]}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "end"):
            self.inspect()
        self.boxes.unlink()
        with (
            patch("avs.inspect_take.file_hash", side_effect=["before", "after"]),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.inspect()
        self.assertFalse(self.output.exists())
