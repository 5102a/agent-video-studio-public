import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from avs.media import render, verify
from avs.quality import review


class QualityTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = root / "edit.json"
        self.movie = root / "test take.mp4"
        self.doc = {
            "version": 1, "width": 64, "height": 64, "fps": 12,
            "shots": [
                {"id": "intro", "frames": 6, "color": "#ffffff"},
                {"id": "gap", "frames": 6, "color": "#000000"},
                {"id": "pause", "frames": 6, "color": "#000000"},
                {"id": "end", "frames": 24, "color": "#ff0000"},
            ],
        }

    def findings(self):
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")
        receipt = render(self.project, self.movie)
        result = review(self.project, self.movie)
        findings = result.pop("findings")
        self.assertEqual(result, receipt)
        return findings

    def test_black_across_cut_and_final_hold_without_audio(self):
        self.assertEqual(self.findings(), [
            {"kind": "black", "start": 0.5, "end": 1.5, "shots": ["gap", "pause"]},
            {"kind": "freeze", "start": 1.5, "end": 3.5, "shots": ["end"]},
        ])

    def test_silence_and_black_to_end(self):
        self.doc["shots"] = self.doc["shots"][:3]
        self.doc.update(audio="music", assets={"music": {"kind": "audio", "path": "test.wav"}})
        with wave.open(str(self.project.with_name("test.wav")), "wb") as song:
            song.setparams((1, 2, 48000, 0, "NONE", ""))
            song.writeframes(b"\0\0" * 72000)
        self.assertEqual(self.findings(), [
            {"kind": "silence", "start": 0, "end": 1.5, "shots": ["intro", "gap", "pause"]},
            {"kind": "black", "start": 0.5, "end": 1.5, "shots": ["gap", "pause"]},
        ])

    def test_short_black_is_not_flagged(self):
        self.doc["shots"] = [{"id": "blink", "frames": 5, "color": "#000000"}]
        self.assertEqual(self.findings(), [])

    def test_movie_replaced_after_verification(self):
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")
        render(self.project, self.movie)
        other = self.project.with_name("other.json")
        replacement = self.movie.with_name("other.mp4")
        self.doc["shots"] = [{"id": "white", "frames": 42, "color": "#ffffff"}]
        other.write_text(json.dumps(self.doc), encoding="utf-8")
        render(other, replacement)

        def swap(project, movie):
            receipt = verify(project, movie)
            replacement.replace(movie)
            return receipt

        with (
            patch("avs.quality.media.verify", swap),
            self.assertRaisesRegex(ValueError, "movie changed"),
        ):
            review(self.project, self.movie)
