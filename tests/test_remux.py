"""Exact-file and conservative fallback checks for cached picture reuse."""
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from avs import build, media, remux, verify
from avs.cache import file_hash


class RemuxTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "edit.json"
        self.cache = self.root / "cache"
        self.doc = {
            "version": 1, "width": 320, "height": 180, "fps": 29,
            "assets": {"v": {"kind": "video", "path": "input.mp4"},
                       "a": {"kind": "audio", "path": "audio.wav"}},
            "audio": "a", "shots": [{"id": "clip", "asset": "v", "frames": 45,
                                     "caption": "First"}],
        }

    def seed(self):
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "testsrc2=s=320x180:r=29:d=2", "-c:v", "libx264", self.root / "input.mp4")
        self.audio(1)
        return self.take("first")

    def audio(self, value):
        with wave.open(str(self.root / "audio.wav"), "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", ""))
            out.writeframes(bytes([value, 0, 0, 0]) * 48000)

    def take(self, name, **kw):
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")
        path = self.root / (name + ".mp4")
        report = build(self.project, path, cache=self.cache, **kw)
        self.assertEqual(verify(self.project, path)["plan"], report["plan"])
        return report

    def test_caption_and_audio_match_full_encode(self):
        first = self.seed()
        self.doc["shots"][0]["caption"] = "新字幕"
        for index in (1, 2):
            if index == 2:
                self.audio(42)
            with patch.object(media, "_assemble", wraps=media._assemble) as full:
                report = self.take(f"edit-{index}")
            full.assert_not_called()
            self.assertNotEqual(first["final"]["sha256"], report["final"]["sha256"])
            reference = self.root / f"full-{index}.mp4"
            build(self.project, reference, cache=self.root / f"cold-{index}")
            self.assertEqual(file_hash(reference), report["final"]["sha256"])

    def test_incompatible_header_and_corrupt_prior_use_full_assembly(self):
        first = self.seed()
        self.doc["shots"][0]["caption"] = "Second"
        with patch.object(remux, "_header", side_effect=ValueError("unsupported")), \
                patch.object(media, "_assemble", wraps=media._assemble) as normal:
            self.take("fallback")
            normal.assert_called_once()
        for path in self.cache.rglob("*.mp4"):
            path.write_bytes(bytes(path.stat().st_size))
        Path(first["journal"]).write_bytes(b"invalid")
        self.doc["shots"][0]["caption"] = "Third"
        with patch.object(remux, "_copy", side_effect=AssertionError("corrupt input")):
            self.take("third")

    def test_changed_packet_timing_is_not_reused(self):
        self.seed()
        self.doc["shots"][0]["caption"] = "Different"
        with (
            patch.object(remux, "_packets", side_effect=[b"pts=1", b"pts=2"]) as read,
            patch.object(media, "_assemble", wraps=media._assemble) as normal,
        ):
            self.take("regenerated")
            self.assertEqual(read.call_count, 2)
            normal.assert_called_once()

    def test_invalid_box_does_not_cross_its_parent(self):
        movie = self.root / "bad.mp4"
        for size in (0, 1, 7, 10_000):
            movie.write_bytes(size.to_bytes(4, "big") + b"moov" + bytes(40))
            with self.assertRaises(ValueError):
                remux._header(movie)
