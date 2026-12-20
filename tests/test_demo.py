import json
import os
import subprocess
import sys
import tempfile
import unittest
from itertools import pairwise
from pathlib import Path

RED = {"color": "#ff0000", "frames": 4}
BLUE = {"color": "#0000ff", "frames": 6}
PLAN = {"shots": [RED, BLUE]}


def run(*args, env=None):
    return subprocess.run(
        args, env=env, capture_output=True, timeout=30, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class DemoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plan = Path(tmp.name) / "shot plan.json"
        self.output = Path(tmp.name) / "demo clip.mp4"

    def render(self, plan=PLAN, env=None):
        self.assertTrue(Path("demo.py").is_file(), "Missing demo.py entry point")
        self.plan.write_text(json.dumps(plan), encoding="utf-8")
        return run(sys.executable, "-B", "demo.py", self.plan, self.output, env=env)

    def test_silent_h264_and_decoded_frame_order(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["frames"], 10)
        probe = run("ffprobe", "-v", "error", "-show_format", "-show_streams",
                    "-of", "json", self.output)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        info = json.loads(probe.stdout)
        self.assertIn("mp4", info["format"]["format_name"].split(","))
        self.assertEqual(len(info["streams"]), 1)
        stream = info["streams"][0]
        self.assertEqual(stream["codec_name"], "h264")
        self.assertEqual((stream["width"], stream["height"]), (640, 360))
        self.assertEqual(stream["avg_frame_rate"], "24/1")

        decoded = run("ffmpeg", "-v", "error", "-i", self.output, "-vf", "scale=1:1",
                      "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        self.assertEqual(len(decoded.stdout), 10 * 3)
        expected = [(255, 0, 0)] * 4 + [(0, 0, 255)] * 6
        for index, color in enumerate(expected):
            pixel = decoded.stdout[index * 3:index * 3 + 3]
            for actual, target in zip(pixel, color):
                self.assertAlmostEqual(actual, target, delta=10, msg=f"Frame {index}")

    def test_default_animation(self):
        result = run(sys.executable, "-B", "demo.py", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        probe = run("ffprobe", "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=avg_frame_rate,duration", "-of", "json", self.output)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        stream = json.loads(probe.stdout)["streams"][0]
        self.assertEqual(stream["avg_frame_rate"], "24/1")
        self.assertAlmostEqual(float(stream["duration"]), 4.0)

        decoded = run("ffmpeg", "-v", "error", "-i", self.output, "-map", "0:v:0",
                      "-vf", "scale=64:36", "-pix_fmt", "gray", "-fps_mode", "passthrough",
                      "-f", "rawvideo", "-")
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        size = 64 * 36
        self.assertEqual(len(decoded.stdout), 96 * size)
        frames = [decoded.stdout[i:i + size] for i in range(0, len(decoded.stdout), size)]

        def changed(a, b):
            # Ignore small brightness fluctuations from lossy compression.
            return sum(abs(x - y) > 24 for x, y in zip(a, b, strict=True))

        self.assertGreater(max(changed(frames[0], f) for f in frames), size * 0.01)
        largest_step = max(changed(a, b) for a, b in pairwise(frames))
        self.assertLessEqual(changed(frames[-1], frames[0]), 1.5 * largest_step)

    def test_example_palette(self):
        result = run(sys.executable, "-B", "demo.py", "examples/palette.json", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["frames"], 72)
        self.assertGreater(self.output.stat().st_size, 0)

    def test_invalid_plans(self):
        invalid = [{}, {"shots": []}, {"shots": [RED, dict(BLUE, frames=717)]},
                   dict(PLAN, extra=True), {"shots": [dict(RED, extra=True)]}]
        for frames in (0, -1, True, 1.5, "4"):
            invalid.append({"shots": [dict(RED, frames=frames)]})
        for color in ("red", "#fff", "ff0000", "#GG0000", "#ff000000", "#ff0000\n"):
            invalid.append({"shots": [dict(RED, color=color)]})
        for plan in invalid:
            with self.subTest(plan=plan):
                self.assertNotEqual(self.render(plan).returncode, 0)
                self.assertFalse(self.output.exists())

    def test_existing_output_is_preserved(self):
        self.output.write_bytes(b"original")
        self.assertNotEqual(self.render().returncode, 0)
        self.assertEqual(self.output.read_bytes(), b"original")

    def test_missing_ffmpeg(self):
        result = self.render(env=dict(os.environ, PATH=str(self.plan.parent)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"ffmpeg", result.stderr.lower())
        self.assertEqual(list(self.plan.parent.iterdir()), [self.plan])
