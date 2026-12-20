import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from avs import build, media, status, verify
from avs.cache import Cache, file_hash


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = root / "checkpoint"
        self.project = root / "edit.json"
        self.take = root / "take.mp4"
        self.shots = [{"id": "a", "color": "#ff0000", "frames": 1},
                      {"id": "b", "color": "#0000ff", "frames": 1},
                      {"id": "again", "color": "#ff0000", "frames": 1}]
        self.write(29)

    def write(self, fps):
        doc = {"version": 1, "width": 96, "height": 54, "fps": fps, "shots": self.shots}
        self.project.write_text(json.dumps(doc), encoding="utf-8")

    def test_hard_exit_then_restart(self):
        # Exit inside the second producer, bypassing Python cleanup just like a lost worker.
        program = """
import os, sys
from avs import build, media
original = media._render_shot
def interrupted(doc, shot, source, stage):
    if shot["id"] == "b":
        stage.write_bytes(b"unfinished")
        os._exit(23)
    original(doc, shot, source, stage)
media._render_shot = interrupted
build(sys.argv[1], sys.argv[2], cache=sys.argv[3])
"""
        proc = subprocess.run(
            [sys.executable, "-B", "-c", program, self.project, self.take, self.cache],
            capture_output=True, timeout=30, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(proc.returncode, 23, proc.stderr)
        self.assertFalse(self.take.exists())
        before = status(self.project, cache=self.cache)
        self.assertEqual([s["state"] for s in before["shots"]], ["hit", "miss", "hit"])
        report = build(self.project, self.take, cache=self.cache)
        self.assertEqual([s["state"] for s in report["shots"]], ["hit", "built", "reused"])
        self.assertEqual(verify(self.project, self.take)["frames"], 3)

    def test_corruption_and_published_copy_isolation(self):
        report = build(self.project, self.take, cache=self.cache)
        key = report["shots"][0]["key"]
        clip, = self.cache.rglob(key + ".mkv")
        clip.write_bytes(bytes(clip.stat().st_size))
        self.take.write_bytes(b"user edit")
        self.assertEqual(status(self.project, cache=self.cache)["shots"][0]["state"], "miss")
        fresh = self.take.with_name("second.mp4")
        repair = build(self.project, fresh, cache=self.cache)
        self.assertEqual(repair["shots"][0]["state"], "built")
        self.assertEqual(repair["shots"][1]["state"], "hit")
        self.assertEqual(repair["final"]["state"], "hit")
        self.assertEqual(file_hash(fresh), report["final"]["sha256"])
        self.assertEqual(self.take.read_bytes(), b"user edit")
        record, = self.cache.rglob(report["final"]["key"] + ".json")
        record.write_text("{", encoding="ascii")
        self.assertEqual(status(self.project, cache=self.cache)["final"]["state"], "miss")
        rebuilt = build(self.project, self.take.with_name("third.mp4"), cache=self.cache)
        self.assertEqual(rebuilt["final"]["state"], "built")

    def test_failed_assembly_and_input_change(self):
        original = media._assemble

        def change(*args):
            original(*args)
            self.write(30)

        with patch.object(media, "_assemble", change), self.assertRaisesRegex(ValueError, "changed"):
            build(self.project, self.take, cache=self.cache)
        self.assertFalse(self.take.exists())
        journal, = self.cache.rglob("*.jsonl")
        events = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[-1]["state"], "failed")
        self.write(29)
        self.assertEqual(status(self.project, cache=self.cache)["final"]["state"], "miss")
        report = build(self.project, self.take, cache=self.cache)
        self.assertEqual([s["state"] for s in report["shots"]], ["hit", "hit", "reused"])

    def test_replaced_checkpoint_before_assembly(self):
        from avs import jobs

        collect = jobs._shots

        def tamper(*args):
            report, clips = collect(*args)
            clips[0].path.write_bytes(clips[1].path.read_bytes())
            return report, clips

        with patch.object(jobs, "_shots", tamper), self.assertRaisesRegex(ValueError, "cached shot"):
            build(self.project, self.take, cache=self.cache)
        self.assertFalse(self.take.exists())
        self.assertEqual(status(self.project, cache=self.cache)["final"]["state"], "miss")

    def test_journal_failure_after_publication(self):
        open_file = Path.open

        def limited(path, *args, **kwargs):
            if path.suffix == ".jsonl" and self.take.exists():
                raise OSError("no room for another event")
            return open_file(path, *args, **kwargs)

        with patch.object(Path, "open", limited):
            result = build(self.project, self.take, cache=self.cache)
        self.assertTrue(result["warnings"])
        self.assertEqual(file_hash(self.take), result["final"]["sha256"])
        journal = Path(result["journal"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(journal[-1])["state"], "publishing")

    def test_short_clip_never_commits_bad_shot(self):
        source = self.take.with_name("short.mp4")
        media.render(self.project, source)
        doc = json.loads(self.project.read_text(encoding="utf-8"))
        doc["assets"] = {"clip": {"kind": "video", "path": source.name}}
        doc["shots"] = [{"id": "tooLong", "asset": "clip", "frames": 4}]
        self.project.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "tooLong"):
            build(self.project, self.take, cache=self.cache)
        self.assertFalse(self.take.exists())
        self.assertEqual(status(self.project, cache=self.cache)["shots"][0]["state"], "miss")

    def test_project_directory_transaction(self):
        from avs.cache import new_project

        output = self.take.with_suffix("")
        with self.assertRaisesRegex(ValueError, "incomplete"), new_project(output, self.cache) as tmp:
            (tmp / "asset").write_bytes(b"partial")
            raise ValueError("incomplete")
        self.assertFalse(output.exists())
        with new_project(output, self.cache) as tmp:
            (tmp / "asset").write_bytes(b"ready")
        with self.assertRaises(FileExistsError), new_project(output, self.cache):
            self.fail("entered existing output")
        self.assertEqual((output / "asset").read_bytes(), b"ready")

    def test_single_writer(self):
        cache = Cache(self.cache)
        spec = {"recipe": "exclusive"}

        def first(stage):
            with self.assertRaises(OSError):
                cache.run(spec, ".wav", lambda p: self.fail("double execution"))
            stage.write_bytes(b"only producer")

        cache.run(spec, ".wav", first)
        self.assertEqual(cache.lookup(spec, ".wav").state, "hit")

    def test_single_frame_boundaries(self):
        for fps in (24, 119):
            with self.subTest(fps=fps):
                self.write(fps)
                path = self.take.with_name(f"rate-{fps}.mp4")
                build(self.project, path, cache=self.cache, jobs=2)
                raw = media._run("ffmpeg", "-nostdin", "-i", path, "-vf", "scale=1:1",
                                 "-pix_fmt", "rgb24", "-fps_mode", "passthrough", "-f", "rawvideo", "-")
                self.assertEqual(len(raw), 9)
                self.assertTrue(raw[0] > 240 and raw[5] > 240 and raw[6] > 240)
