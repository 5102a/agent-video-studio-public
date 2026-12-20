import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from avs import media, plan
from avs.master import prepare


class MasterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "主片 test.mp4"
        self.output = self.root / "new project"

    def make(self, *options, sound=True):
        audio = ["-f", "lavfi", "-i", "sine=r=48000:d=0.500333"] if sound else []
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "testsrc2=s=160x90:r=24:d=0.5", *audio, "-c:v", "libx264",
                   "-c:a", "aac", "-ac", "2", *options, self.source)

    def test_split_retains_packets_and_editable_audio(self):
        self.make()
        original = self.source.read_bytes()
        edit, preview = prepare(self.source, self.output, starts=[0, 3, 11])
        self.assertEqual((edit, preview), (self.output / "project.json", self.output / "preview.mp4"))
        self.assertEqual(original, self.source.read_bytes())
        self.assertEqual(original, (self.output / "master.mp4").read_bytes())
        doc = plan(edit)
        self.assertEqual([(s["in_frame"], s["start"], s["end"]) for s in doc["shots"]],
                         [(0, 0, 3), (3, 3, 11), (11, 11, 12)])
        self.assertEqual(media.verify(edit, preview)["codecs"], ["h264", "aac"])
        with self.assertRaises(ValueError):
            media.verify(edit, self.source)
        with wave.open(str(self.output / "mix.wav")) as wav:
            self.assertEqual(wav.getparams()[:4], (2, 2, 48000, 24000))
            self.assertEqual(wav.readframes(24000), media._run(
                "ffmpeg", "-i", self.source, "-map", "0:a", "-f", "s16le", "-")[:96000])

        def packets(path, track):
            data = media._run("ffprobe", "-select_streams", track, "-show_packets",
                              "-show_data_hash", "sha256", "-show_entries", "packet=data_hash",
                              "-of", "json", path)
            return [p["data_hash"] for p in json.loads(data)["packets"]]

        for track in ("v", "a"):
            original_packets = packets(self.source, track)
            self.assertTrue(original_packets)
            self.assertEqual(original_packets, packets(preview, track))
        self.assertEqual(media.render(edit, self.root / "again.mp4")["frames"], 12)
        with self.assertRaises(FileExistsError):
            prepare(self.source, self.output)

    def test_contiguous_picture_retains_edit_and_caption_tracks(self):
        self.make()
        edit, _ = prepare(self.source, self.output, starts=[0, 3, 11])
        raw = json.loads(edit.read_bytes())
        raw["shots"][1]["caption"] = "Middle"
        edit.write_text(json.dumps(raw), encoding="utf-8")
        shots = plan(edit)["shots"]
        self.assertEqual(media._picture_runs(shots), [{**shots[0], "end": 12}])
        self.assertEqual(shots[0]["end"], 3)
        for change in ({"in_frame": 2}, {"in_frame": 4}, {"asset": "other"}):
            pair = [shots[0], {**shots[1], **change}]
            self.assertEqual(media._picture_runs(pair), pair)
        movie = self.root / "merged.mp4"
        split = self.root / "split.mp4"
        result = media.render(edit, movie)
        self.assertEqual(result["codecs"], ["h264", "aac", "mov_text"])
        with patch("avs.media._picture_runs", side_effect=list):
            media.render(edit, split)
        self.assertEqual(movie.read_bytes(), split.read_bytes())

    def test_preserves_aac_duration_for_both_movie_clocks(self):
        def audio_clock(movie):
            data = media._run("ffprobe", "-select_streams", "a:0", "-show_entries",
                              "stream=duration_ts,time_base", "-of", "json", movie)
            return json.loads(data)["streams"][0]

        for scale in ("1000", "48000"):
            with self.subTest(timescale=scale):
                self.make("-movie_timescale", scale)
                _, preview = prepare(self.source, self.root / scale)
                self.assertEqual(audio_clock(preview), audio_clock(self.source))
                self.source.unlink()

    def test_silent_cli_and_invalid_starts(self):
        self.make(sound=False)
        for starts in ([], [1], [False], [0, 2.0], [0, -1], [0, 5, 3], [0, 3, 3],
                       [0, 12], [0, 13], list(range(129))):
            with self.subTest(starts=starts), self.assertRaises(ValueError):
                prepare(self.source, self.output, starts=starts)
            self.assertFalse(self.output.exists())
        result = subprocess.run(
            [sys.executable, "-B", "-m", "avs.master", self.source, self.output, "--starts", "0", "6"],
            capture_output=True, timeout=30, stdin=subprocess.DEVNULL, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        paths = json.loads(result.stdout)
        self.assertEqual(media.verify(paths["project"], paths["preview"])["codecs"], ["h264"])
        self.assertEqual(len(plan(paths["project"])["shots"]), 2)
        self.assertFalse((self.output / "mix.wav").exists())

    def test_bad_media_leaves_no_project(self):
        for options in (
            ("-ac", "1"), ("-ar", "44100"), ("-map", "0:v", "-map", "1:a", "-map", "1:a"),
            ("-af", "asetpts=PTS+0.1/TB"), ("-af", "atrim=end_sample=21000"),
            ("-af", r"asetpts=PTS+gte(N\,8192)*48"),
            ("-vf", r"settb=1/48,setpts=PTS+eq(N\,4)", "-enc_time_base:v", "1/48",
             "-fps_mode", "passthrough"),
        ):
            with self.subTest(options=options):
                self.make(*options)
                with self.assertRaises(ValueError):
                    prepare(self.source, self.output)
                self.assertFalse(self.output.exists())
                self.source.unlink()
        self.make("-movflags", "+faststart")
        self.source.write_bytes(self.source.read_bytes()[:-500])
        with self.assertRaises(ValueError):
            prepare(self.source, self.output)
        self.assertFalse(self.output.exists())

    def test_changed_input_and_changed_preview_are_rejected(self):
        self.make()
        run = media._run
        alternate = self.root / "different sound.mp4"
        run("ffmpeg", "-nostdin", "-n", "-i", self.source, "-f", "lavfi", "-i",
            "sine=r=48000:d=0.500333:f=900", "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "aac", "-ac", "2", alternate)

        def corrupt(tool, *args):
            if tool == "ffmpeg" and isinstance(args[-1], Path) and args[-1].name == "preview.mp4":
                args = list(args)
                args[args.index("-i") + 1] = alternate
            return run(tool, *args)

        with patch.object(media, "_run", corrupt), self.assertRaisesRegex(ValueError, "differ"):
            prepare(self.source, self.output)
        self.assertFalse(self.output.exists())
        verify = media.verify

        def change(*args):
            receipt = verify(*args)
            self.source.write_bytes(b"changed")
            return receipt

        with patch.object(media, "verify", change), self.assertRaisesRegex(ValueError, "changed"):
            prepare(self.source, self.output)
        self.assertFalse(self.output.exists())
