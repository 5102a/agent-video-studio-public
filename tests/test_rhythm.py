import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from avs import media, rhythm


class RhythmTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "local song.wav"
        self.output = self.root / "analysis take"

    def write_audio(self, amplitudes):
        # 200 ms lead, 40 ms square bursts every half second.
        samples = bytearray(8000 * 2 * len(amplitudes) // 2)
        for i, amplitude in enumerate(amplitudes):
            start = 2 * (1600 + i * 4000)
            cycle = b"".join(x.to_bytes(2, "little", signed=True) * 4
                             for x in (amplitude, -amplitude))
            samples[start:start+640] = cycle * 40
        with wave.open(str(self.source), "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", ""))
            output.writeframes(samples)

    def test_offset_accents_quiet_and_energy(self):
        self.write_audio([9000, 4000, 4000, 4000] * 2 + [1200] * 8
                         + [5000] * 8 + [16000] * 8 + [5000] * 8)
        report = rhythm.analyze(self.source, self.output)
        self.assertEqual(report, json.loads((self.output / "rhythm.json").read_text()))
        self.assertEqual(report["duration_s"], 20)
        self.assertEqual(report["bpm"], 120)
        self.assertEqual(report["first_beat_s"], 0.2)
        self.assertEqual(report["beats_s"], [(20 + 50*i) / 100 for i in range(40)])
        self.assertEqual(report["confidence"], 1)
        accent = report["strong_beats"][1]
        self.assertEqual(accent["time_s"], 2.2)
        self.assertEqual(accent["quiet_before_s"], 0.46)
        self.assertEqual(accent["quiet_after_s"], 0.4)
        self.assertEqual(report["interlude_candidates"], [report["sections"][1]])
        self.assertEqual(report["climax_candidates"], [report["sections"][3]])
        for name in ("waveform.png", "spectrum.png"):
            self.assertTrue((self.output / name).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_silence_even_with_hint(self):
        self.write_audio([0] * 10)
        report = rhythm.analyze(self.source, self.output, bpm=120)
        self.assertEqual(report["requested_bpm"], 120)
        self.assertIsNone(report["bpm"])
        self.assertIsNone(report["first_beat_s"])
        self.assertEqual(report["warnings"], ["near_silence"])
        for key in ("beats_s", "strong_beats", "climax_candidates", "interlude_candidates"):
            self.assertEqual(report[key], [])

    def test_final_section_weights_partial_window_by_sample_count(self):
        raw = bytes(2 * (4 * 8000 + 80)) + b"\xff\x7f"
        sections, _, _ = rhythm._sections(rhythm._envelope(raw), len(raw) / 16000)
        self.assertEqual(sections[0]["rms"], 0)
        self.assertEqual(sections[1]["rms"], round(32767 / 32768 / 9, 6))

    def test_video_and_incompatible_hint(self):
        self.write_audio([5000] * 12)
        video = self.root / "clip.mkv"
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i", "color=s=32x32:r=1:d=6",
                   "-i", self.source, "-c:v", "ffv1", "-c:a", "copy", video)
        report = rhythm.analyze(video, self.output, bpm=90)
        self.assertIsNone(report["bpm"])
        self.assertEqual(report["warnings"], ["insufficient_pulse"])
        self.assertEqual(report["beats_s"], [])
        self.assertEqual(report["duration_s"], 6)

    def test_jitter_missing_beats_and_irregular_hits(self):
        hits = [10, 59, 108, 156, 205, 303, 352, 400]
        bpm, confidence, beats = rhythm._pulse(hits, None)
        self.assertAlmostEqual(bpm, 123.3, delta=0.1)
        self.assertLess(confidence, 1)
        self.assertEqual(beats, hits)
        self.assertEqual(rhythm._pulse([10, 42, 94, 169, 212, 306], None)[2], [])

    def test_layered_percussion_under_sustained_tone_with_offbeats(self):
        # A 100 Hz bed hides 100 BPM bursts from the broadband rise detector.
        # Vary the intervening note's phase so only the main pulse persists.
        samples = bytearray()
        for tick in range(720):
            beat, phase = divmod(tick, 60)
            strength = {10: 3000, (35 if beat % 2 else 45): 1500}.get(phase, 0)
            for j in range(80):
                bed = 6000 if j < 40 else -6000
                attack = strength if j % 2 else -strength
                samples.extend((bed + attack).to_bytes(2, "little", signed=True))
        with wave.open(str(self.source), "wb") as output:
            output.setparams((1, 2, 8000, 0, "NONE", ""))
            output.writeframes(samples)
        report = rhythm.analyze(self.source, self.output)
        self.assertEqual(report["method"], "layered")
        self.assertEqual(report["bpm"], 100)
        self.assertEqual(report["beats_s"], [(10 + i * 60) / 100 for i in range(12)])

    def test_short_regular_island_does_not_establish_a_global_pulse(self):
        hits = [0, 34, 101, 138, 225, 260, 327, 421, 462, 501]
        hits += list(range(600, 1000, 50)) + [1150, 1210, 1350, 1478]
        levels = [0.2] * 1500
        with patch.object(rhythm, "_envelope", return_value=[0.0] * len(levels)):
            self.assertIsNone(rhythm._layered_pulse(b"", levels, hits, None))

    def test_reject_before_publishing(self):
        self.write_audio([8000] * 8)
        for hint in (False, 0, float("nan"), 500, "120"):
            with self.assertRaises(ValueError):
                rhythm.analyze(self.source, self.output, bpm=hint)
        with (
            patch.object(rhythm, "_LIMIT", 8000),
            self.assertRaisesRegex(ValueError, "30 minutes"),
        ):
            rhythm.analyze(self.source, self.output)
        self.assertFalse(self.output.exists())
        self.output.mkdir()
        with self.assertRaises(FileExistsError):
            rhythm.analyze(self.source, self.output)
        self.assertEqual(list(self.output.iterdir()), [])
