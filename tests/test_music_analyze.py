"""Tests for offline music & bilingual lyrics analysis (M2)."""

from __future__ import annotations

import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from avs.contracts import (
    MUSIC_TIMELINE_SCHEMA_VERSION,
    SECTION_LABEL_SET,
    load_schema,
    validate_music_timeline,
)
from avs.music_analyze import analyze_music

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    Draft202012Validator = None


def _write_synthetic_track(
    path: Path,
    *,
    bpm: float,
    duration_s: float = 16.0,
    sample_rate: int = 44100,
    channels: int = 1,
) -> list[int]:
    """Synthesize a clean rhythmic track with strong kick/hihat beats and section contrast.

    Returns exact ground-truth beat times in milliseconds.
    """
    n_samples = int(round(duration_s * sample_rate))
    beat_period = 60.0 / bpm
    beat_times_s = []
    t = 0.0
    while t < duration_s - 0.05:
        beat_times_s.append(t)
        t += beat_period

    buf = [0.0] * n_samples
    # Soft background chord varying across 4 equal sections (intro/verse/chorus/outro)
    for i in range(n_samples):
        ts = i / sample_rate
        sec_ratio = ts / duration_s
        if sec_ratio < 0.25:
            amp = 0.06
        elif sec_ratio < 0.50:
            amp = 0.14
        elif sec_ratio < 0.75:
            amp = 0.24
        else:
            amp = 0.08
        buf[i] += amp * (
            0.6 * math.sin(2.0 * math.pi * 220.0 * ts)
            + 0.4 * math.sin(2.0 * math.pi * 330.0 * ts)
        )

    # Sharp percussive attacks on every beat (stronger on downbeats)
    for b_idx, bt in enumerate(beat_times_s):
        start_i = int(round(bt * sample_rate))
        attack_len = int(0.06 * sample_rate)
        is_down = (b_idx % 4) == 0
        gain = 0.72 if is_down else 0.52
        for k in range(attack_len):
            pos = start_i + k
            if pos >= n_samples:
                break
            dt = k / sample_rate
            env = math.exp(-dt * 55.0)
            freq = 140.0 * math.exp(-dt * 28.0) + 55.0
            click = math.sin(2.0 * math.pi * freq * dt)
            hi = 0.35 * math.sin(2.0 * math.pi * 2400.0 * dt) * math.exp(-dt * 120.0)
            buf[pos] += gain * env * (click + hi)

    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = bytearray()
    for sample in buf:
        val = max(-32767, min(32767, int(round(max(-0.95, min(0.95, sample)) * 32767))))
        frame_bytes = struct.pack("<h", val) * channels
        pcm.extend(frame_bytes)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(bytes(pcm))
    return [int(round(bt * 1000.0)) for bt in beat_times_s]


class MusicAnalyzeTests(unittest.TestCase):
    def _assert_bpm_and_beat_accuracy(self, bpm: float) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            gt_beats_ms = _write_synthetic_track(
                ws / "inputs" / f"track_{int(bpm)}.wav",
                bpm=bpm,
                duration_s=16.0,
                sample_rate=44100,
                channels=1,
            )
            timeline = analyze_music(
                ws,
                f"inputs/track_{int(bpm)}.wav",
                "work/timeline.json",
                fps=24,
            )
            self.assertEqual(timeline["schema_version"], MUSIC_TIMELINE_SCHEMA_VERSION)
            check = validate_music_timeline(timeline)
            self.assertTrue(check["ok"], check["errors"])
            if Draft202012Validator is not None:
                schema = load_schema(MUSIC_TIMELINE_SCHEMA_VERSION)
                self.assertEqual(list(Draft202012Validator(schema).iter_errors(timeline)), [])

            # Normalized 48 kHz stereo file must exist and match hash
            norm_path = ws / timeline["audio"]["normalized_relpath"]
            self.assertTrue(norm_path.is_file())
            self.assertEqual(timeline["audio"]["sample_rate_hz"], 48000)
            self.assertEqual(timeline["audio"]["channels"], 2)
            self.assertEqual(
                timeline["lyrics"]["aligned_audio_sha256"],
                timeline["audio"]["normalized_sha256"],
            )

            # BPM accuracy < 1.5%
            measured_bpm = timeline["timing"]["bpm"]
            rel_err = abs(measured_bpm - bpm) / bpm
            self.assertLess(
                rel_err,
                0.015,
                f"BPM {bpm}: measured {measured_bpm} (rel_err={rel_err:.4f})",
            )

            # Beat timestamp error < 25 ms (median error against ground truth)
            detected_ms = [b["time_ms"] for b in timeline["beats"]]
            self.assertGreaterEqual(len(detected_ms), 10)
            # Evaluate interior beats to ignore edge windowing
            interior = detected_ms[2:-2]
            errors = [min(abs(d - gt) for gt in gt_beats_ms) for d in interior]
            median_err = sorted(errors)[len(errors) // 2]
            self.assertLess(
                median_err,
                25,
                f"BPM {bpm}: median beat error {median_err} ms >= 25 ms",
            )

            # All section labels strictly from frozen 7-value enum
            for sec in timeline["sections"]:
                self.assertIn(sec["label"], SECTION_LABEL_SET)
            self.assertEqual(timeline["sections"][0]["start_frame"], 0)
            self.assertEqual(
                timeline["sections"][-1]["end_frame"], timeline["timing"]["total_frames"]
            )

    def test_bpm_90_120_140_accuracy(self) -> None:
        for bpm in (90.0, 120.0, 140.0):
            with self.subTest(bpm=bpm):
                self._assert_bpm_and_beat_accuracy(bpm)

    def test_lrc_bilingual_and_srt_and_none_lyrics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            _write_synthetic_track(ws / "inputs" / "song.wav", bpm=120.0, duration_s=10.0)
            lrc_path = ws / "inputs" / "bilingual.lrc"
            lrc_path.write_text(
                "[ti:Midnight Signal]\n"
                "[00:01.00]星河落入深夜的窗台\n"
                "[00:01.00]Starlight falls onto the midnight sill\n"
                "[00:04.50]我们在节拍里再次相遇\n"
                "[00:04.50]We meet again inside the rhythm\n",
                encoding="utf-8",
            )
            tl_lrc = analyze_music(
                ws, "inputs/song.wav", "work/tl_lrc.json", lyrics_relpath="inputs/bilingual.lrc"
            )
            self.assertEqual(tl_lrc["lyrics"]["source_format"], "lrc")
            self.assertEqual(tl_lrc["lyrics"]["language"], "zh-CN+en")
            self.assertEqual(len(tl_lrc["lyrics"]["lines"]), 2)
            self.assertEqual(tl_lrc["lyrics"]["lines"][0]["index"], 1)
            self.assertEqual(tl_lrc["lyrics"]["lines"][0]["id"], "lyr_001")
            self.assertEqual(
                tl_lrc["lyrics"]["lines"][0]["translation"],
                "Starlight falls onto the midnight sill",
            )
            self.assertEqual(tl_lrc["lyrics"]["lines"][1]["index"], 2)

            srt_path = ws / "inputs" / "bilingual.srt"
            srt_path.write_text(
                "1\n00:00:01,000 --> 00:00:03,500\n霓虹照亮雨后的长街\nNeon lights the rain-washed avenue\n\n"
                "2\n00:00:04,000 --> 00:00:08,000\n<i>心跳与鼓点同步共振</i>\nHeartbeats resonate in sync with drums\n",
                encoding="utf-8",
            )
            tl_srt = analyze_music(
                ws, "inputs/song.wav", "work/tl_srt.json", lyrics_relpath="inputs/bilingual.srt"
            )
            self.assertEqual(tl_srt["lyrics"]["source_format"], "srt")
            self.assertEqual(len(tl_srt["lyrics"]["lines"]), 2)
            self.assertEqual(tl_srt["lyrics"]["lines"][1]["text"], "心跳与鼓点同步共振")
            self.assertEqual(
                tl_srt["lyrics"]["lines"][1]["translation"],
                "Heartbeats resonate in sync with drums",
            )

            # None lyrics branch + stdlib fallback backend check
            tl_none = analyze_music(
                ws, "inputs/song.wav", "work/tl_none.json", prefer_librosa=False
            )
            self.assertEqual(tl_none["generator"]["backend"], "avs.rhythm")
            self.assertEqual(tl_none["lyrics"]["source_format"], "none")
            self.assertEqual(tl_none["lyrics"]["lines"], [])
            self.assertTrue(validate_music_timeline(tl_none)["ok"])


if __name__ == "__main__":
    unittest.main()
