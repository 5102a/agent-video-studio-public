import runpy
import unittest
from fractions import Fraction
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/avs-storyboard/scripts/timing.py"
timing = runpy.run_path(str(SCRIPT))


class TimingTests(unittest.TestCase):
    def test_adjacent_cues_share_half_frame_boundary_without_text(self):
        data = ("1\r\n00:00:00,000 --> 00:00:00,500\r\nprivate\r\nsecond line\r\n\r\n"
                "2\r\n00:00:00,500 --> 00:00:01,000\r\nnext")
        rows = timing["subtitles"](data, 25)
        self.assertEqual([(r["start"], r["end"]) for r in rows], [(0, 13), (13, 25)])
        self.assertNotIn("private", str(rows))

    def test_ambiguous_times_are_not_silently_fixed(self):
        rows = timing["subtitles"](
            "1\n00:00:00,100 --> 00:00:00,600\nA\n\n2\n00:00:00,500 --> 00:00:00,501\nB", 24
        )
        self.assertEqual(rows[1]["flags"], ["overlap", "subframe"])
        for bad in ("not SRT", "1\n00:00:60,000 --> 00:01:02,000\nA",
                    "1\n00:00:00,110 --> 00:00:00,100\nA"):
            with self.assertRaises(ValueError):
                timing["subtitles"](bad, 24)

    def test_offset_and_nonintegral_tempo_never_accumulate_rounding(self):
        rows = timing["beats"](Fraction("123.5"), 248, 125, 24)
        self.assertEqual((rows[0]["frame"], rows[0]["sample_48k"]), (3, 6000))
        self.assertEqual((rows[-1]["frame"], rows[-1]["sample_48k"]), (2883, 5766000))
        self.assertEqual(timing["beats"](180, 2, 0, 1)[1]["flags"], ["same_frame"])
        with self.assertRaises(ValueError):
            timing["beats"](0, 1, 0, 24)
