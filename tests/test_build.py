import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def run(*args):
    return subprocess.run(
        args, capture_output=True, timeout=30, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "edit.json"
        self.cache = self.root / "local cache"
        self.shots = [
            {"id": "a", "color": "#ff0000", "frames": 4, "caption": "旧"},
            {"id": "b", "color": "#0000ff", "frames": 6},
        ]
        self.project = {"version": 1, "width": 320, "height": 180, "fps": 24, "shots": self.shots}

    def cli(self, action, *args, fails=False):
        self.path.write_text(json.dumps(self.project), encoding="utf-8")
        result = run(sys.executable, "-B", "-m", "avs", action, self.path, *args)
        if fails:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertNotIn(b"Traceback", result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def check_report(self, report, states, final):
        self.assertEqual([s["id"] for s in report["shots"]], [s["id"] for s in self.shots])
        self.assertEqual([s["state"] for s in report["shots"]], states)
        self.assertEqual(report["final"]["state"], final)
        keys = [s["key"] for s in report["shots"]]
        self.assertTrue(all(keys) and report["final"]["key"])
        return keys, report["final"]["key"]

    def status(self, states, final="miss"):
        return self.check_report(self.cli("status", "--cache", self.cache), states, final)

    def build(self, name, colors, states, final="built", jobs=2):
        path = self.root / name
        report = self.cli("build", path, "--cache", self.cache, "--jobs", str(jobs))
        self.assertEqual(self.cli("verify", path)["frames"], len(colors))
        frames = run("ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-vf", "scale=1:1",
                     "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        self.assertEqual(frames.returncode, 0, frames.stderr)
        self.assertEqual(len(frames.stdout), 3 * len(colors))
        for i, color in enumerate(colors):
            for channel, value in zip("RGB", frames.stdout[3*i:3*i+3], strict=True):
                self.assertAlmostEqual(value, 255 if channel == color else 0, delta=10,
                                       msg=f"{name} frame {i} channel {channel}")
        return self.check_report(report, states, final)

    def test_incremental_edit_and_read_only_status(self):
        cold = self.status(["miss", "miss"])
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.build("cold.mp4", "RRRRBBBBBB", ["built", "built"]), cold)

        def snapshot():
            return {p: p.stat().st_mtime_ns for p in self.cache.rglob("*")}

        before = snapshot()
        self.assertEqual(self.status(["hit", "hit"], "hit"), cold)
        self.assertEqual(snapshot(), before)
        hot = self.build("hot.mp4", "RRRRBBBBBB", ["hit", "hit"], "hit", jobs=1)
        self.assertEqual(hot, cold)

        self.shots[0]["caption"] = "新"
        caption = self.status(["hit", "hit"])
        self.assertEqual(caption[0], cold[0])
        self.assertNotEqual(caption[1], cold[1])
        self.assertEqual(self.build("sub.mp4", "RRRRBBBBBB", ["hit", "hit"]), caption)

        self.shots[0]["color"] = "#00ff00"
        edit = self.status(["miss", "hit"])
        self.assertNotEqual(edit[0][0], cold[0][0])
        self.assertEqual(edit[0][1], cold[0][1])
        self.assertNotEqual(edit[1], caption[1])
        self.assertEqual(self.build("edit.mp4", "GGGGBBBBBB", ["built", "hit"]), edit)
        original = self.root / "cold.mp4"
        data = original.read_bytes()
        self.cli("build", original, "--cache", self.cache, fails=True)
        self.assertEqual(original.read_bytes(), data)

        self.shots.reverse()
        self.shots[0]["id"] = "renamed"
        self.assertEqual(self.status(["hit", "hit"])[0], edit[0][::-1])
        self.shots[0]["frames"] += 1
        self.status(["miss", "hit"])
        self.project["fps"] = 30
        self.status(["miss", "miss"])

    def test_same_path_source_replacement_and_in_point(self):
        clip = self.root / "source.mp4"
        replacement = self.root / "replacement.mp4"
        self.cli("render", clip)
        self.shots[0]["color"] = "#00ff00"
        self.cli("render", replacement)
        self.project["assets"] = {"src": {"kind": "video", "path": clip.name}}
        self.shots[0] = {"id": "cut", "asset": "src", "in_frame": 2, "frames": 4}
        first = self.build("first.mp4", "RRBBBBBBBB", ["built", "built"])
        self.shots[0]["in_frame"] = 3
        self.status(["miss", "hit"])
        self.shots[0]["in_frame"] = 2
        replacement.replace(clip)
        revised = self.status(["miss", "hit"])
        self.assertNotEqual(first[0][0], revised[0][0])
        self.assertNotEqual(first[1], revised[1])
        self.assertEqual(self.build("second.mp4", "GGBBBBBBBB", ["built", "hit"]), revised)

    def test_job_limits(self):
        target = self.root / "invalid.mp4"
        for count in ("0", "5"):
            with self.subTest(jobs=count):
                self.cli("build", target, "--cache", self.cache, "--jobs", count, fails=True)
                self.assertFalse(target.exists())
