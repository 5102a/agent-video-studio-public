import json
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from avs import plan, render, verify
from avs.cache import file_hash
from avs.edit_export import export


class EditExportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "source.json"
        self.target = self.root / "export"
        self.cache = self.root / "cache"
        self.doc = {"version": 1, "width": 160, "height": 90, "fps": 29,
                    "shots": [{"id": "a", "color": "#ff0000", "frames": 12}]}
        self.save()

    def save(self):
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")

    def wav(self, name, data, channels=1, rate=48000):
        path = self.root / name
        with wave.open(str(path), "wb") as stream:
            stream.setparams((channels, 2, rate, 0, "NONE", ""))
            stream.writeframes(data)
        return path

    def take(self, tracks, gains, start=2, end=10):
        return export(self.project, tracks, gains, start, end, self.target, self.cache)

    def check_take(self):
        return verify(self.target / "project.json", self.target / "video.mp4")

    def test_trim_video_markers_captions_and_mix_on_frame_clock(self):
        source = self.root / "video.mp4"
        render(self.project, source)
        self.doc.update(
            markers={"cut": 5}, assets={"mix": {"path": "video.mp4", "kind": "video"},
                                        "unused": {"path": "unused.mp4", "kind": "video"}},
            shots=[{"id": "a", "asset": "mix", "in_frame": 1, "until": "cut", "caption": "开头"},
                   {"id": "b", "color": "#00ff00", "frames": 6, "caption": "结尾"},
                   {"id": "c", "asset": "unused", "frames": 1}])
        self.save()
        voice = self.wav("voice.wav", struct.pack("<20000h", *range(20000)))
        music = self.wav("music.wav", struct.pack("<hh", 200, -200) * 20000, 2)
        tracks = {"voice": voice, "music": music, "sfx": voice}
        gains = {"voice": 0, "music": -6.0206, "sfx": None}
        report = self.take(tracks, gains)
        self.assertEqual(report["state"], "succeeded")
        self.assertEqual(report["frames"], 8)
        self.assertEqual(report["sha256"], file_hash(self.target / "video.mp4"))
        with self.assertRaises(FileExistsError):
            self.take(tracks, gains)
        source.unlink()
        self.assertEqual(self.check_take()["codecs"], ["h264", "aac", "mov_text"])
        cut = plan(self.target / "project.json")
        self.assertEqual(len(cut["assets"]), 2)
        self.assertEqual(cut["shots"][0]["in_frame"], 3)
        self.assertEqual([(s["start"], s["end"], s["caption"]) for s in cut["shots"]],
                         [(0, 3, "开头"), (3, 8, "结尾")])
        with wave.open(str(self.target / cut["assets"][cut["audio"]]["path"]), "rb") as sound:
            self.assertEqual(sound.getparams()[:4], (2, 2, 48000, 13242))
            for index in (0, 13241):
                sound.setpos(index)
                self.assertEqual(struct.unpack("<hh", sound.readframes(1)), (3410+index, 3210+index))

    def test_fallback_and_explicit_mute(self):
        self.wav("sound.wav", b"\x00\x10" * 20000, rate=44100)
        self.doc.update(audio="a", assets={"a": {"path": "sound.wav", "kind": "audio"}})
        self.save()
        self.take({}, {}, end=12)
        self.assertEqual(self.check_take()["codecs"], ["h264", "aac"])
        self.target = self.root / "mute"
        self.take({"voice": self.wav("voice.wav", bytes(40000))}, {"voice": None})
        self.assertEqual(self.check_take()["codecs"], ["h264"])
        self.assertEqual(plan(self.target / "project.json")["assets"], {})

    def test_bad_edit_does_not_publish(self):
        for start, end in ((True, 4), (0, 2.5), (0, 13), (-1, 4), (4, 4), (8, 5)):
            with self.assertRaises(ValueError):
                self.take({}, {}, start, end)
        tracks = {"music": self.wav("music.wav", bytes(40000))}
        for gains in ({}, {"voice": 0}, {"music": True}, {"music": float("nan")},
                      {"music": -37}, {"music": 6.1}, {"music": "0"}):
            with self.assertRaises(ValueError):
                self.take(tracks, gains)
        for path in (self.wav("short.wav", bytes(36000)), self.wav("bad.wav", bytes(40000), rate=44100)):
            with self.assertRaises(ValueError):
                self.take({"voice": path}, {"voice": None})
        self.assertFalse(self.target.exists())
