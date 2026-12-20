import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from avs import media


def run(*args):
    return subprocess.run(
        args, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class AVSTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "edit plan.json"
        self.output = self.path.with_name("first cut.mp4")
        self.project = {
            "version": 1, "width": 320, "height": 180, "fps": 24,
            "markers": {"beat": 4},
            "shots": [
                {"id": "a", "until": "beat", "color": "#ff0000"},
                {"id": "b", "frames": 6, "color": "#0000ff"},
            ],
        }

    def cli(self, action, *paths, fails=False):
        self.path.write_text(json.dumps(self.project, ensure_ascii=False), encoding="utf-8")
        result = run(sys.executable, "-B", "-m", "avs", action, self.path, *paths)
        if fails:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertNotIn(b"Traceback", result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def media(self, *args):
        result = run(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def check_take(self, path, colors, tracks=()):
        self.assertEqual(self.cli("render", path)["frames"], len(colors))
        self.assertEqual(self.cli("verify", path)["frames"], len(colors))
        probe = self.media("ffprobe", "-v", "error", "-show_streams", "-of", "json", path)
        streams = json.loads(probe)["streams"]
        self.assertCountEqual([s["codec_name"] for s in streams], ["h264", *tracks])
        video = next(s for s in streams if s["codec_type"] == "video")
        self.assertEqual((video["width"], video["height"]), (320, 180))
        self.assertEqual(video["avg_frame_rate"], "24/1")
        rgb = self.media("ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0",
                         "-vf", "scale=1:1", "-fps_mode", "passthrough",
                         "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        self.assertEqual(len(rgb), 3 * len(colors))
        for i, color in enumerate(colors):
            target = {"R": (255, 0, 0), "B": (0, 0, 255)}[color]
            for actual, expected in zip(rgb[3*i:3*i+3], target, strict=True):
                self.assertAlmostEqual(actual, expected, delta=10, msg=f"Frame {i}")

    def test_marker_revision_and_preservation(self):
        plan = self.cli("plan")
        self.assertEqual(plan["frames"], 10)
        intervals = [(s["id"], s["start"], s["end"]) for s in plan["shots"]]
        self.assertEqual(intervals, [("a", 0, 4), ("b", 4, 10)])
        self.check_take(self.output, "RRRRBBBBBB")
        original = self.output.read_bytes()
        self.project["markers"]["beat"] = 2
        self.cli("verify", self.output, fails=True)
        self.cli("render", self.output, fails=True)
        self.check_take(self.path.with_name("revision.mp4"), "RRBBBBBB")
        self.assertEqual(self.output.read_bytes(), original)

    def test_audio_and_soft_caption(self):
        self.project.update(audio="voice", assets={"voice": {"kind": "audio", "path": "song.wav"}})
        self.project["shots"][0]["caption"] = "你好"
        self.assertEqual(self.cli("plan")["frames"], 10)
        self.cli("render", self.output, fails=True)
        self.assertFalse(self.output.exists())
        for samples in (1000, 48000):
            with wave.open(str(self.path.with_name("song.wav")), "wb") as song:
                song.setparams((1, 2, 48000, 0, "NONE", ""))
                song.writeframes(b"\0\0" * samples)
            if samples == 1000:
                self.cli("render", self.output, fails=True)
                self.assertFalse(self.output.exists())
        self.check_take(self.output, "RRRRBBBBBB", ("aac", "mov_text"))
        srt = self.media("ffmpeg", "-v", "error", "-i", self.output, "-map", "0:s:0",
                         "-f", "srt", "-").decode("utf-8")
        self.assertIn("你好", srt)

    def test_video_reuse_and_source_bounds(self):
        self.check_take(self.output, "RRRRBBBBBB")
        self.project["assets"] = {"clip": {"kind": "video", "path": self.output.name}}
        self.project["shots"] = [
            {"id": "tail", "asset": "clip", "in_frame": 7, "frames": 3},
            {"id": "cut", "asset": "clip", "in_frame": 2, "frames": 4},
        ]
        self.check_take(self.path.with_name("reuse.mp4"), "BBBRRBB")
        self.project["shots"][0]["frames"] = 4
        bad = self.path.with_name("overrun.mp4")
        self.cli("render", bad, fails=True)
        self.assertFalse(bad.exists())

    def test_same_path_audio_replacement_invalidates_receipt(self):
        self.project.update(audio="music", assets={"music": {"kind": "audio", "path": "song.wav"}})
        for value in (0, 1):
            with wave.open(str(self.path.with_name("song.wav")), "wb") as song:
                song.setparams((1, 2, 48000, 0, "NONE", ""))
                song.writeframes(bytes([value, 0]) * 48000)
            if value == 0:
                self.cli("render", self.output)
                self.cli("verify", self.output)
        self.cli("verify", self.output, fails=True)

    def test_verify_rejects_shifted_streams_with_matching_plan(self):
        self.project.update(audio="mix", assets={"mix": {"kind": "audio", "path": "mix.wav"}})
        self.project["shots"][1]["frames"] = 20
        with wave.open(str(self.path.with_name("mix.wav")), "wb") as sound:
            sound.setparams((2, 2, 48000, 0, "NONE", ""))
            sound.writeframes(bytes(48000 * 4))
        self.cli("render", self.output)
        for video, audio, shifted in [(0, 1, "audio"), (1, 0, "video")]:
            with self.subTest(shifted=shifted):
                movie = self.path.with_name(shifted + ".mp4")
                self.media("ffmpeg", "-v", "error", "-nostdin", "-n", "-i", self.output,
                           "-itsoffset", "0.5", "-i", self.output, "-map", f"{video}:v",
                           "-map", f"{audio}:a", "-c", "copy", movie)
                with self.assertRaisesRegex(ValueError, shifted):
                    media.verify(self.path, movie)

    def test_render_rechecks_inputs_after_verification(self):
        self.project.update(audio="mix", assets={"mix": {"kind": "audio", "path": "mix.wav"}})
        mix = self.path.with_name("mix.wav")
        with wave.open(str(mix), "wb") as sound:
            sound.setparams((1, 2, 48000, 0, "NONE", ""))
            sound.writeframes(bytes(48000 * 2))
        check = media._check

        def change(*args):
            result = check(*args)
            if target == self.path:
                self.path.write_text(json.dumps(dict(self.project, markers={"beat": 2})))
            else:
                mix.write_bytes(b"changed")
            return result

        for target in (self.path, mix):
            self.path.write_text(json.dumps(self.project))
            with self.subTest(target=target), patch.object(media, "_check", change):
                with self.assertRaisesRegex(ValueError, "changed during render"):
                    media.render(self.path, self.output)
                self.assertFalse(self.output.exists())

    def test_subtitle_revision_preserves_picture(self):
        first, second = self.project["shots"]
        first["caption"] = "一"
        second["caption"] = "旧"
        self.cli("render", self.output)
        second["caption"] = "新"
        self.cli("verify", self.output, fails=True)
        revised = self.output.with_name("edit.mp4")
        self.cli("render", revised)
        self.cli("verify", revised)

        def pixels(path):
            return self.media("ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0",
                              "-f", "hash", "-hash", "sha256", "-")

        self.assertEqual(pixels(self.output), pixels(revised))
        self.assertIn("新", self.media("ffmpeg", "-v", "error", "-i", revised, "-map", "0:s:0",
                                      "-f", "srt", "-").decode("utf-8"))

    def test_frame_rate_mismatch(self):
        self.cli("render", self.output)
        self.project.update(fps=30, assets={"clip": {"kind": "video", "path": self.output.name}},
                            shots=[{"id": "one", "asset": "clip", "frames": 4}])
        self.cli("render", self.output.with_name("wrong-rate.mp4"), fails=True)

    def test_invalid_structure(self):
        base = self.project
        a, b = base["shots"]
        clip = {"kind": "video", "path": "clip.mp4"}
        source = {"id": "v", "asset": "clip", "frames": 2}
        invalid = [
            {"version": True}, {"extra": True}, {"shots": []},
            {"markers": {"beat": True}}, {"shots": [a, dict(b, id="a")]},
            {"shots": [b, a]}, {"shots": [dict(a, until="missing")]},
            {"shots": [{"id": "a", "color": "#ffffff"}]},
            {"shots": [{"id": "a", "frames": 2}]},
            {"shots": [source]}, {"audio": "clip", "assets": {"clip": clip}},
            {"shots": [source], "assets": {"clip": {"kind": "audio", "path": "song.wav"}}},
        ]
        for change in ({"frames": True}, {"frames": 0}, {"frames": 1.5},
                       {"until": "beat"}, {"extra": 1}, {"color": "#xyzxyz"}):
            invalid.append({"shots": [dict(b, **change)]})
        for change in ({"in_frame": -1}, {"in_frame": True}, {"color": "#ffffff"}):
            invalid.append({"assets": {"clip": clip}, "shots": [dict(source, **change)]})
        for path in ("../clip.mp4", str(self.output), "set/CON.mp4", "LPT1/clip.mp4",
                     "take./clip.mp4", "take /clip.mp4", "set//clip.mp4", "set\\clip.mp4"):
            invalid.append({"assets": {"clip": dict(clip, path=path)}, "shots": [source]})
        for change in invalid:
            with self.subTest(patch=change):
                self.project = dict(base, **change)
                self.cli("plan", fails=True)
