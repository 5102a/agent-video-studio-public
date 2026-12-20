import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from avs import media, reference, study


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.movie = root / "local video.mp4"
        self.output = root / "reference %03d"

    def test_unstamped_video_and_images(self):
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "color=red:s=64x32:r=24:d=0.5[a];color=blue:s=64x32:r=24:d=1[b];"
                   "[a][b]concat=n=2:v=1:a=0", "-r", "24", "-c:v", "libx264", self.movie)
        result = reference.analyze(self.movie, self.output)
        self.assertEqual(result, json.loads((self.output / "report.json").read_bytes()))
        self.assertEqual(result["recipe"]["rhythm_seconds"], [0.5, 1.0])
        self.assertEqual(result["recipe"]["motion_curve"], [0, 0])
        self.assertEqual(result["cut_rows"], [0])
        self.assertEqual(result["cuts"][0]["time"], 0.5)
        self.assertEqual(result["shots"][0]["light_center"], [0.5, 0.5])
        self.assertEqual(result["overview_times"][-1], 1.375)
        for name in ("overview.png", "motion.png", "cuts.png"):
            self.assertTrue((self.output / name).read_bytes().startswith(b"\x89PNG"))
        pixels = media._run("ffmpeg", "-nostdin", "-f", "image2pipe", "-i", self.output / "cuts.png",
                            "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        self.assertGreater(pixels[0], 240)
        self.assertGreater(pixels[-1], 240)
        with self.assertRaisesRegex(ValueError, "fresh"):
            reference.analyze(self.movie, self.output)

    def test_layout_changes_against_shared_background(self):
        # Moving a square changes only 1/16 of the frame. Include two edits.
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "color=white:s=128x64:r=24:d=2,"
                   "drawbox=x=8:y=24:w=16:h=16:c=black:t=fill:enable='lt(t,0.5)',"
                   "drawbox=x=56:y=24:w=16:h=16:c=black:t=fill:enable='between(t,0.5,1.24)',"
                   "drawbox=x=104:y=24:w=16:h=16:c=black:t=fill:enable='gte(t,1.25)'",
                   "-c:v", "libx264", self.movie)
        result = reference.analyze(self.movie, self.output)
        self.assertEqual([cut["time"] for cut in result["cuts"]], [0.5, 1.25])
        self.assertEqual(result["recipe"]["rhythm_seconds"], [0.5, 0.75, 0.75])

    def test_hold_preserves_time_and_one_channel_motion(self):
        start = bytes(12)
        update = bytes([1]) + bytes(11)
        stream = io.BytesIO(start*10 + update*6)
        shots, cuts, heat, count = reference._timeline(stream, 2, 2, 8, 2)
        self.assertEqual((count, cuts), (16, []))
        self.assertEqual(shots[0]["motion"], round(1 / (12*255*15), 5))
        self.assertEqual(heat, bytes([255, 180, 0]) + bytes(9))

    def test_steady_change_is_not_a_series_of_cuts(self):
        stream = io.BytesIO(b"".join(bytes([v])*12 for v in (0, 0, 20, 40, 60, 60)))
        shots, cuts, _, _ = reference._timeline(stream, 2, 2, 8, 0.75)
        self.assertEqual(cuts, [])
        self.assertGreater(shots[0]["motion"], 0)

    def test_hard_edit_followed_by_camera_motion(self):
        # Neighbours differ by 2 and 12. The switch of 28 is below 2.5x the larger
        # step but clearly isolated relative to the two flanking steps together.
        stream = io.BytesIO(b"".join(bytes([v])*12 for v in (2, 4, 32, 44, 55)))
        _, cuts, _, _ = reference._timeline(stream, 2, 2, 8, 5/8)
        self.assertEqual([cut["time"] for cut in cuts], [.25])

    def test_local_motion_without_cut(self):
        stream = io.BytesIO(bytes(12) + bytes([255, 0, 0]) + bytes(9))
        shots, cuts, heat, count = reference._timeline(stream, 2, 2, 8, 0.25)
        self.assertEqual(count, 2)
        self.assertEqual(cuts, [])
        self.assertEqual(shots[0]["light_center"], [0.25, 0.25])
        self.assertAlmostEqual(shots[0]["motion"], 1/12, places=5)
        self.assertEqual(heat, bytes([255, 180, 0]) + bytes(9))

    def test_limits_before_decode(self):
        self.movie.touch()
        for streams in ([], [{"duration": "1801", "width": 64, "height": 32}]):
            with (
                patch.object(reference, "_run", return_value=json.dumps({"streams": streams})),
                self.assertRaises(ValueError),
            ):
                reference.analyze(self.movie, self.output)
            self.assertFalse(self.output.exists())

    def test_nearest_beat_including_ties_and_offsets(self):
        cuts = [{"time": t} for t in [-2, -1, 0, 1, 1.25, 2, 3, 9]]
        for beats in ([], [1], [-1, 1, 1, 3], [3, 1, -1]):
            rows = study._relations(cuts, beats)
            self.assertEqual([r["nearest_beat_s"] for r in rows],
                             [min(beats, key=lambda b: abs(b-c["time"]), default=None)
                              for c in cuts])

    def test_study_compares_measured_beats_on_the_picture_clock(self):
        root = self.movie.parent
        with wave.open(str(root / "pulse.wav"), "wb") as track:
            track.setparams((1, 2, 8000, 0, "NONE", ""))
            track.writeframes((b"\x10\x38" * 160 + bytes(7680)) * 6)
        for early in ("video", "audio"):
            source = root / f"{early}.mov"
            cut = 1.25 if early == "video" else 1.375
            media._run("ffmpeg", "-nostdin", "-n",
                       "-itsoffset", "0" if early == "video" else "0.125", "-f", "lavfi", "-i",
                       f"color=red:s=64x32:r=24:d=4,drawbox=c=blue:t=fill:enable='gte(t,{cut})'",
                       "-itsoffset", "0" if early == "audio" else "0.25", "-i", root / "pulse.wav",
                       "-fps_mode", "passthrough", "-c:v", "libx264", "-c:a", "pcm_s16le", source)
            result = study.study(source, root / early)
            rhythm = json.loads((root / early / "sound" / "rhythm.json").read_bytes())
            self.assertIn(1.0 if early == "video" else 1.5, rhythm["beats_s"])
            self.assertEqual(result["timing"], [
                {"cut_s": cut, "nearest_beat_s": cut, "offset_s": 0.0}])
            self.assertEqual(result["warnings"], [])

    def test_study_with_missing_start_does_not_assume_zero(self):
        self.movie.touch()
        visual = {"recipe": {}, "samples": {"fps": 8}, "cuts": [{"time": 1.0}]}
        audio = {"warnings": [], "beats_s": [1.0], "bpm": 120}
        with (
            patch.object(reference, "analyze", return_value=visual),
            patch.object(study.rhythm, "analyze", return_value=audio),
            patch.object(study, "_stream", side_effect=[{"index": 1}, {"start_time": "0"}]),
        ):
            result = study.study(self.movie, self.output)
        self.assertIn("unknown_av_start_offset", result["warnings"])
        self.assertEqual(result["timing"], [
            {"cut_s": 1.0, "nearest_beat_s": None, "offset_s": None}])
