"""Cold FFV1 batches must keep independent cache keys and checkpoints."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from avs import build, media, status, verify
from avs.cache import Cache, file_hash


class SegmentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "100% test"
        self.root.mkdir()
        self.project = self.root / "edit.json"
        self.cache = self.root / "cache"
        self.src = self.root / "source.mp4"
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "testsrc2=s=160x90:r=24:d=3", "-c:v", "libx264", self.src)
        self.shots = [{"id": f"s{i}", "asset": "video", "in_frame": i*12+3, "frames": 12}
                      for i in range(4)]
        self.save()

    def save(self):
        self.project.write_text(json.dumps({
            "version": 1, "width": 160, "height": 90, "fps": 24,
            "assets": {"video": {"kind": "video", "path": self.src.name}},
            "shots": self.shots,
        }), encoding="utf-8")

    def test_segment_output_and_independent_fallback(self):
        movie = self.root / "movie.mp4"
        with patch.object(media, "_render_shot", side_effect=AssertionError("not batched")):
            first = build(self.project, movie, cache=self.cache)
        self.assertEqual(verify(self.project, movie)["frames"], 48)
        copy = self.root / "fallback.mp4"
        with patch.object(media, "_render_segments", side_effect=ValueError("unsupported")):
            second = build(self.project, copy, cache=self.root / "other")
        events = [json.loads(line) for line in Path(second["journal"]).read_bytes().splitlines()]
        starts = [x["id"] for x in events if x["task"] == "shot" and x["state"] == "started"]
        self.assertEqual(starts, [s["id"] for s in self.shots])
        self.assertEqual(first["shots"], second["shots"])
        self.assertEqual(file_hash(movie), file_hash(copy))

    def test_partial_commit_survives_interruption(self):
        original = Cache._commit
        count = 0

        def interrupt(*args):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("commit interrupted")
            return original(*args)

        out = self.root / "take.mp4"
        with patch.object(Cache, "_commit", side_effect=interrupt), self.assertRaises(OSError):
            build(self.project, out, cache=self.cache)
        self.assertFalse(out.exists())
        journal, = self.cache.rglob("*.jsonl")
        events = [json.loads(line) for line in journal.read_bytes().splitlines()]
        self.assertIn(("segments", "failed"), [(e["task"], e["state"]) for e in events])
        self.assertEqual([e["id"] for e in events if e["state"] == "built"], ["s0"])
        states = status(self.project, cache=self.cache)["shots"]
        self.assertEqual([s["state"] for s in states], ["hit", "miss", "miss", "miss"])
        result = build(self.project, out, cache=self.cache)
        self.assertEqual([s["state"] for s in result["shots"]], ["hit", "built", "built", "built"])

    def test_gap_or_unaligned_cut_does_not_batch(self):
        self.shots[0]["frames"] = 11
        self.shots[1]["frames"] = 13
        self.shots[1]["in_frame"] -= 1
        self.save()
        with patch.object(media, "_render_segments", side_effect=AssertionError("unaligned")):
            build(self.project, self.root / "unaligned.mp4", cache=self.cache)
