"""Offline score and real FFmpeg mix checks."""

import json
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from avs.sound import mix


class SoundTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.manifest = self.root / "mix.json"
        self.out = self.root / "mix.wav"

    def score(self, tracks, **options):
        doc = {"version": 1, "duration": 1, "tracks": tracks}
        self.manifest.write_text(json.dumps({**doc, **options}), encoding="utf-8")
        return mix(self.manifest, self.out)

    def test_reflections_tail_and_synth_voices(self):
        events = [{"kind": name, "duration": .1, "start": i * .15}
                  for i, name in enumerate(("pad", "keys", "bass", "bell"))]
        self.score([{"role": "music", "events": events, "room": .7}])
        with wave.open(str(self.out)) as audio:
            self.assertEqual(audio.getnframes(), 48000)
            audio.setpos(28000)
            self.assertTrue(audio.readframes(1400).strip(b"\x00"))
            self.assertFalse(audio.readframes(48000)[-12000:].strip(b"\x00"))

    def test_example_and_fresh_output(self):
        example = Path(__file__).resolve().parents[1] / "examples/studio12/music.json"
        receipt = mix(example, self.out)
        self.assertEqual(receipt["frames"], 576000)
        self.assertTrue(-30 < receipt["peak_db"] <= -1)
        original = self.out.read_bytes()
        with self.assertRaisesRegex(ValueError, "fresh"):
            mix(example, self.out)
        self.assertEqual(self.out.read_bytes(), original)

    def test_loudness_and_ducking_preserve_late_speech(self):
        # A four-second track used to become one second of signal plus silence.
        source = self.root / "late.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setparams((1, 2, 48000, 0, "NONE", ""))
            audio.writeframes(bytes(48000 * 2 * 3) + (b"\x00\x24" * 48 + b"\x00\xdc" * 48) * 500)
        self.score([{"role": "voice", "path": source.name},
                    {"role": "music", "events": [{"kind": "note", "duration": .2}]}],
                   duration=4, lufs=-16, duck_db=-11)
        with wave.open(str(self.out)) as audio:
            self.assertEqual(audio.getnframes(), 192000)
            audio.setpos(170000)
            self.assertGreater(max(struct.unpack("<4096h", audio.readframes(2048))), 1000)

    def test_voice_overrun_and_ducking(self):
        source = self.root / "speech.wav"
        with wave.open(str(source), "wb") as wav:
            wav.setparams((2, 2, 24000, 0, "NONE", ""))
            wav.writeframes(struct.pack("<hh", 0, 10000) * 12000)
        voice = {"role": "voice", "path": source.name, "start": 0.51}
        with self.assertRaisesRegex(ValueError, "voice exceeds"):
            self.score([voice])
        self.assertFalse(self.out.exists())
        voice.update(start=0.25, fade_in=0.01, fade_out=0.03)
        music = {"role": "music", "events": [{"kind": "note", "duration": 1, "note": 69}]}
        self.score([voice, music], duck_db=-18, peak_db=-6)
        with wave.open(str(self.out), "rb") as wav:
            self.assertEqual(wav.getparams()[:4], (2, 2, 48000, 48000))
            samples = list(struct.iter_unpack("<hh", wav.readframes(48000)))
        self.assertLess(max(abs(left) for left, _ in samples[20000:30000]),
                        max(abs(left) for left, _ in samples[4000:10000]) / 3)
        self.assertGreater(samples[24000][1] - samples[24000][0], 1000)

    def test_seed_offset_gain_and_loudness(self):
        track = {"role": "sfx", "gain_db": 12, "events": [
            {"kind": "snare", "beat": 0.5, "duration": 0.2},
            {"kind": "click", "beat": 1, "duration": 0.1}]}
        receipt = self.score([track], seed=99, peak_db=-8)
        self.assertAlmostEqual(receipt["peak_db"], -8, delta=0.01)
        with wave.open(str(self.out), "rb") as wav:
            self.assertEqual(wav.readframes(12000), bytes(48000))
        first = self.out.read_bytes()
        self.out = self.root / "repeat.wav"
        self.score([track], seed=99, peak_db=-8)
        self.assertEqual(self.out.read_bytes(), first)
        self.out = self.root / "normalized.wav"
        result = self.score([track], seed=99, lufs=-18)
        self.assertEqual(result["frames"], 48000)
        self.assertLessEqual(result["peak_db"], -1)

    def test_bad_sources_and_numbers(self):
        for track in [{"role": "voice", "path": "../outside.wav"},
                      {"role": "voice", "path": "https://example.org/a.wav"},
                      {"role": "sfx", "events": [{"kind": "click", "duration": True}]},
                      {"role": "music", "start": float("nan"), "events": []}]:
            with self.subTest(track=track), self.assertRaises(ValueError):
                self.score([track])
            self.assertFalse(self.out.exists())
