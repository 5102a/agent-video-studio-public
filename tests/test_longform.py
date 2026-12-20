"""Synthetic tests for opt-in longform limits across AVS modules."""

import json
import random
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
import wave
from array import array
from pathlib import Path
from unittest.mock import patch

from avs import build, chapters, jobs, media, plan, quality, remux, sound, verify
from avs import inspect_take as inspect_mod
from avs.inspect_take import SIDE, THRESHOLDS, _feed, _loop, _motion, _scan_frames, inspect_take
from avs.project import (
    LONGFORM_MAX_DURATION_MINUTES,
    LONGFORM_MAX_SHOTS,
    MAX_DURATION_MINUTES,
    MAX_PROJECT_BYTES,
    MAX_SHOTS,
)


def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-B", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class LongformProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "project.json"

    def write_project(self, doc):
        self.project.write_text(json.dumps(doc), encoding="utf-8")
        return self.project

    def test_default_limits_preserved_and_opt_in_256_shots_one_hour(self):
        self.assertEqual(MAX_SHOTS, 128)
        self.assertEqual(MAX_DURATION_MINUTES, 30)
        self.assertEqual(LONGFORM_MAX_SHOTS, 256)
        self.assertEqual(LONGFORM_MAX_DURATION_MINUTES, 60)

        for bad_flag in (1, 0, "true", None):
            self.write_project({
                "version": 1, "width": 64, "height": 64, "fps": 24,
                "shots": [{"id": "s0", "frames": 10, "color": "#000000"}],
            })
            with self.subTest(longform=bad_flag), self.assertRaisesRegex(ValueError, "boolean"):
                plan(self.project, longform=bad_flag)

        shots_129 = [{"id": f"s{i}", "frames": 1, "color": "#112233"} for i in range(129)]
        self.write_project({"version": 1, "width": 64, "height": 64, "fps": 24, "shots": shots_129})
        with self.assertRaisesRegex(ValueError, "1..128"):
            plan(self.project)
        self.assertEqual(plan(self.project, longform=True)["frames"], 129)

        shots_256 = [{"id": f"s{i}", "frames": 1, "color": "#112233"} for i in range(256)]
        shots_256[-1]["frames"] = 24 * 3600 - 255
        self.write_project({
            "version": 1, "width": 64, "height": 64, "fps": 24,
            "markers": {"end_1h": 24 * 3600},
            "shots": shots_256,
        })
        with self.assertRaises(ValueError):
            plan(self.project)
        compiled = plan(self.project, longform=True)
        self.assertEqual(compiled["frames"], 86400)
        self.assertEqual(len(compiled["shots"]), 256)

        shots_257 = [{"id": f"s{i}", "frames": 1, "color": "#112233"} for i in range(257)]
        self.write_project({"version": 1, "width": 64, "height": 64, "fps": 24, "shots": shots_257})
        with self.assertRaisesRegex(ValueError, "1..256"):
            plan(self.project, longform=True)

        over_1h = {
            "version": 1, "width": 64, "height": 64, "fps": 24,
            "shots": [{"id": "too_long", "frames": 24 * 3600 + 1, "color": "#000000"}],
        }
        self.write_project(over_1h)
        with self.assertRaises(ValueError):
            plan(self.project, longform=True)

    def test_longform_keeps_size_duplicate_key_and_path_checks(self):
        self.project.write_text('{"version":1,"version":1}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            plan(self.project, longform=True)

        self.write_project({
            "version": 1, "width": 64, "height": 64, "fps": 24,
            "assets": {"v": {"kind": "video", "path": "../escape.mp4"}},
            "shots": [{"id": "s0", "asset": "v", "frames": 10}],
        })
        with self.assertRaisesRegex(ValueError, "asset path"):
            plan(self.project, longform=True)

        self.project.write_bytes(b" " * (MAX_PROJECT_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "1 MiB"):
            plan(self.project, longform=True)


class LongformInspectAndRemuxTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_streaming_scan_matches_reference_including_cut_adjacent_flashes(self):
        dark = bytes(SIDE * SIDE)
        mid = bytes([64]) * (SIDE * SIDE)
        bright = bytes([255]) * (SIDE * SIDE)
        # Shot boundaries at 0..3, 3..4 (1-frame shot), 4..8, 8..10.
        # Frame 2 (last frame of shot a) and frame 3 (1-frame shot b) and frame 4 (first of c)
        # exercise cut-adjacent flashes and single-frame shots.
        frames = [dark, dark, bright, dark, bright, dark, mid, mid, dark, bright]
        doc = {
            "frames": len(frames),
            "shots": [
                {"id": "a", "start": 0, "end": 3},
                {"id": "b", "start": 3, "end": 4},
                {"id": "c", "start": 4, "end": 8},
                {"id": "d", "start": 8, "end": 10},
            ],
        }
        expected_motion = [_motion(shot, frames) for shot in doc["shots"]]
        expected_loop = _loop(frames)
        stream_motion, stream_loop = _scan_frames(iter(frames), doc, True)
        self.assertEqual(stream_motion, expected_motion)
        self.assertEqual(stream_loop, expected_loop)
        self.assertEqual([f["frame"] for f in stream_motion[0]["flashes"]], [2])
        self.assertEqual([f["frame"] for f in stream_motion[1]["flashes"]], [3])
        self.assertEqual([f["frame"] for f in stream_motion[2]["flashes"]], [4])

    def test_streaming_scan_86400_frames_uses_bounded_memory(self):
        total = 86400
        dark = bytes(SIDE * SIDE)
        bright = bytes([255]) * (SIDE * SIDE)
        doc = {
            "frames": total,
            "shots": [
                {"id": "first_half", "start": 0, "end": 43200},
                {"id": "second_half", "start": 43200, "end": total},
            ],
        }

        def frame_stream():
            for idx in range(total):
                yield bright if idx == 50000 else dark

        tracemalloc.start()
        try:
            motion, seam = _scan_frames(frame_stream(), doc, True)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        # 86,400 frames buffered in memory would be ~190 MiB; streaming stays tiny.
        self.assertLess(peak, 4 * 1024 * 1024)
        self.assertEqual(motion[0]["flashes"], [])
        self.assertEqual([f["frame"] for f in motion[1]["flashes"]], [50000])
        self.assertIsNotNone(seam)
        self.assertAlmostEqual(seam["seam_ssim"], 1.0)

    def test_over_12000_frames_inspect_and_remux_end_to_end(self):
        self.assertEqual(inspect_mod.LIMIT, 12000)
        self.assertEqual(inspect_mod.LONGFORM_LIMIT, 432000)
        self.assertEqual(remux.LIMIT, 12000)
        self.assertEqual(remux.LONGFORM_LIMIT, 432000)

        project = self.root / "long12k.json"
        cache = self.root / "cache"
        doc = {
            "version": 1, "width": 32, "height": 32, "fps": 120,
            "shots": [{"id": "s0", "frames": 12005, "color": "#204060", "caption": "First"}],
        }
        project.write_text(json.dumps(doc), encoding="utf-8")
        take1 = self.root / "take1.mp4"
        build(project, take1, cache=cache)

        # Default inspect_take rejects >12000 frames; --longform / longform=True succeeds.
        with self.assertRaisesRegex(ValueError, "12000"):
            inspect_take(project, take1, self.root / "ev-default")
        self.assertFalse((self.root / "ev-default").exists())

        ev_dir = self.root / "ev-longform"
        proc = _run_cli("-m", "avs.inspect_take", str(project), str(take1), str(ev_dir),
                        "--longform", "--loop")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["thresholds"], dict(THRESHOLDS))
        self.assertEqual(report["review"]["frames"], 12005)
        self.assertEqual(len(report["motion"]), 1)
        self.assertTrue(report["motion"][0]["low_motion"])
        self.assertEqual(report["creative_review"], "pending")
        self.assertTrue((ev_dir / "feed.jpg").is_file())

        # Default build does not reuse >12000-frame picture stream; longform=True does.
        doc["shots"][0]["caption"] = "Second"
        project.write_text(json.dumps(doc), encoding="utf-8")
        with patch.object(media, "_assemble", wraps=media._assemble) as full_default:
            take2_default = self.root / "take2-default.mp4"
            build(project, take2_default, cache=cache)
        full_default.assert_called_once()

        doc["shots"][0]["caption"] = "Third"
        project.write_text(json.dumps(doc), encoding="utf-8")
        with (
            patch.object(media, "_assemble", wraps=media._assemble) as full_longform,
            patch.object(remux, "_packets", wraps=remux._packets) as packets_spy,
        ):
            take3_longform = self.root / "take3-longform.mp4"
            r3 = build(project, take3_longform, cache=cache, longform=True)
        full_longform.assert_not_called()
        self.assertEqual(packets_spy.call_count, 2)
        self.assertEqual(verify(project, take3_longform, longform=True)["plan"], r3["plan"])

        # Mismatched packet hash still falls back cleanly in longform mode.
        doc["shots"][0]["caption"] = "Fourth"
        project.write_text(json.dumps(doc), encoding="utf-8")
        with (
            patch.object(remux, "_packets", side_effect=[b"hash-a", b"hash-b"]) as mismatch,
            patch.object(media, "_assemble", wraps=media._assemble) as fallback,
        ):
            take4 = self.root / "take4.mp4"
            build(project, take4, cache=cache, longform=True)
        self.assertEqual(mismatch.call_count, 2)
        fallback.assert_called_once()

    def test_feed_sheet_supports_256_shots(self):
        project = self.root / "sheet256.json"
        movie = self.root / "sheet256.mp4"
        project.write_text(json.dumps({
            "version": 1, "width": 32, "height": 32, "fps": 24,
            "shots": [{"id": "base", "frames": 256, "color": "#334455"}],
        }), encoding="utf-8")
        media.render(project, movie)
        shots = [{"id": f"s{i}", "start": i, "end": i + 1} for i in range(256)]
        feed, jpeg = _feed(movie, shots)
        self.assertEqual(len(feed["samples"]), 256)
        self.assertEqual(feed["columns"], 8)
        self.assertTrue(jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9"))


class LongformSoundTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manifest = self.root / "score.json"

    def test_sound_default_1800_and_longform_3600_contract(self):
        self.assertEqual(sound.MAX_SECONDS, 1800)
        self.assertEqual(sound.LONGFORM_MAX_SECONDS, 3600)
        self.assertEqual(sound._samples(3600, limit=sound.LONGFORM_MAX_SECONDS), 48000 * 3600)

        with self.assertRaises(ValueError):
            sound._samples(1801)
        with self.assertRaises(ValueError):
            sound._samples(3601, limit=sound.LONGFORM_MAX_SECONDS)

        over_default = {
            "version": 1, "duration": 1801,
            "tracks": [{"role": "sfx", "events": [{"kind": "click", "start": 0, "duration": 0.1}]}],
        }
        self.manifest.write_text(json.dumps(over_default), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "0..1800"):
            sound.mix(self.manifest, self.root / "too_long_default.wav")

        over_longform = {**over_default, "duration": 3601}
        self.manifest.write_text(json.dumps(over_longform), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "0..3600"):
            sound.mix(self.manifest, self.root / "too_long_ext.wav", longform=True)

        # Real 48 kHz CLI --longform check: budget receipt field + stderr hint.
        short = {
            "version": 1, "duration": 1, "peak_db": -3,
            "tracks": [{"role": "sfx", "events": [{"kind": "click", "start": 0.1, "duration": 0.1}]}],
        }
        self.manifest.write_text(json.dumps(short), encoding="utf-8")
        out_cli = self.root / "cli_longform.wav"
        proc = _run_cli("-m", "avs.sound", str(self.manifest), str(out_cli), "--longform")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("temporary float files", proc.stderr)
        receipt = json.loads(proc.stdout)
        self.assertTrue(receipt["longform"])
        self.assertEqual(receipt["sample_rate"], 48000)
        self.assertEqual(receipt["frames"], 48000)
        self.assertLessEqual(receipt["peak_db"], -3.0)
        self.assertEqual(receipt["temporary_float_bytes_upper_bound"], 2 * 48000 * 8)

    def test_sound_3600s_mix_pipeline_with_scaled_rate_and_chunked_score(self):
        # Exercise full 3600s manifest + late beat + chunked _score + FFmpeg peak/WAV check
        # while keeping temporary disk I/O fast by scaling RATE in this unit test.
        doc = {
            "version": 1, "duration": 3600, "bpm": 120, "peak_db": -2,
            "tracks": [{
                "role": "sfx",
                "events": [
                    {"kind": "note", "note": 48, "start": 0, "duration": 0.5},
                    {"kind": "note", "note": 55, "beat": 7198, "duration": 0.5},
                ],
            }],
        }
        self.manifest.write_text(json.dumps(doc), encoding="utf-8")
        out_wav = self.root / "one_hour_scaled.wav"
        scaled_rate = 1000
        scaled_raw = ("-f", "f32le", "-ar", str(scaled_rate), "-ac", "2")
        with (
            patch.object(sound, "RATE", scaled_rate),
            patch.object(sound, "RAW", scaled_raw),
        ):
            receipt = sound.mix(self.manifest, out_wav, longform=True)
        self.assertEqual(receipt["duration"], 3600.0)
        self.assertEqual(receipt["frames"], 3600 * scaled_rate)
        self.assertTrue(receipt["longform"])
        self.assertIsNotNone(receipt["peak_db"])
        self.assertLessEqual(receipt["peak_db"], -2.0)
        with wave.open(str(out_wav), "rb") as wav:
            self.assertEqual(wav.getparams()[:4], (2, 2, scaled_rate, 3600 * scaled_rate))


class LongformChapterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _save(self, name, doc):
        path = self.root / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def test_one_hour_two_chapters_default_and_longform_single_chapter_256_shots(self):
        # 1) Default mode: two 30-min chapters at 1 fps -> 3600 frames (1 hour total).
        for idx, color in enumerate(("#aa0000", "#0000aa")):
            self._save(f"c{idx}.json", {
                "version": 1, "width": 32, "height": 32, "fps": 1,
                "shots": [{"id": "part", "frames": 1800, "color": color}],
            })
        manifest_default = self._save("chapters_1h_default.json", {
            "version": 1,
            "chapters": [
                {"id": "half1", "project": "c0.json"},
                {"id": "half2", "project": "c1.json"},
            ],
        })
        res = chapters.assemble(manifest_default, self.root / "out_1h_default",
                                cache=self.root / "cache_default")
        self.assertEqual(res["frames"], 3600)
        self.assertEqual([s["frame"] for s in res["seams"]], [1800])

        # 2) Longform opt-in: chapter 1 has 256 shots, chapter 2 has 3600 frames (1h).
        self._save("ch_256.json", {
            "version": 1, "width": 32, "height": 32, "fps": 1,
            "shots": [{"id": f"s{i}", "frames": 1, "color": "#102030"} for i in range(256)],
        })
        self._save("ch_60m.json", {
            "version": 1, "width": 32, "height": 32, "fps": 1,
            "shots": [{"id": "hour", "frames": 3600, "color": "#302010"}],
        })
        manifest_lf = self._save("chapters_longform.json", {
            "version": 1,
            "chapters": [
                {"id": "many_shots", "project": "ch_256.json"},
                {"id": "full_hour", "project": "ch_60m.json"},
            ],
        })
        with self.assertRaises(ValueError):
            chapters.assemble(manifest_lf, self.root / "out_lf_fail",
                              cache=self.root / "cache_lf")
        self.assertFalse((self.root / "out_lf_fail").exists())

        out_lf = self.root / "out_lf_cli"
        proc = _run_cli("-m", "avs.chapters", str(manifest_lf), str(out_lf),
                        "--cache", str(self.root / "cache_lf"), "--longform")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["frames"], 3856)
        self.assertEqual([s["frame"] for s in report["seams"]], [256])
        self.assertTrue((out_lf / "video.mp4").is_file())


def _shot_color(index):
    return f"#{(index * 53) % 256:02x}{(index * 97) % 256:02x}{(index * 151) % 256:02x}"


def _rgb(color):
    return tuple(int(color[1 + 2 * i:3 + 2 * i], 16) for i in range(3))


class LongformMediaPipelineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _project(self, name, count):
        shots = [{"id": f"s{i}", "frames": 1, "color": _shot_color(i)}
                 for i in range(count)]
        path = self.root / name
        path.write_text(json.dumps({
            "version": 1, "width": 64, "height": 64, "fps": 24, "shots": shots,
        }), encoding="utf-8")
        return path

    def _decoded_frames(self, movie):
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(movie), "-map", "0:v:0",
             "-vf", "scale=1:1", "-fps_mode", "passthrough",
             "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
            capture_output=True, timeout=120, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = result.stdout
        return [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]

    def _assert_frame_colors(self, frames, count):
        self.assertEqual(len(frames), count)
        for index, frame in enumerate(frames):
            for channel, value in zip("RGB", frame, strict=True):
                self.assertAlmostEqual(
                    value, _rgb(_shot_color(index))["RGB".index(channel)], delta=12)

    def test_default_media_render_and_jobs_build_cross_long_filter_graph_limit(self):
        # 21 shots (media.render) and 93..128 shots (jobs.build) exceed the
        # 4096-character inline filter graph threshold and must still work on
        # an FFmpeg build that removed -filter_complex_script.
        project = self._project("p21.json", 21)
        movie = self.root / "p21.mp4"
        receipt = media.render(project, movie)
        self.assertEqual(receipt["frames"], 21)
        self._assert_frame_colors(self._decoded_frames(movie), 21)

        for count in (93, 128):
            with self.subTest(shots=count):
                project = self._project(f"p{count}.json", count)
                movie = self.root / f"build{count}.mp4"
                report = build(project, movie, cache=self.root / f"cache{count}",
                               jobs=4)
                self.assertEqual(report["frames"], count)
                self.assertEqual(verify(project, movie)["frames"], count)

    def test_longform_media_render_129_shots(self):
        project = self._project("p129.json", 129)
        with self.assertRaisesRegex(ValueError, "1..128"):
            media.render(project, self.root / "p129_default.mp4")
        movie = self.root / "p129.mp4"
        receipt = media.render(project, movie, longform=True)
        self.assertEqual(receipt["frames"], 129)
        self._assert_frame_colors(self._decoded_frames(movie), 129)

    def test_longform_jobs_build_129_shots_concat_keeps_frame_order(self):
        project = self._project("b129.json", 129)
        movie = self.root / "b129.mp4"
        report = build(project, movie, cache=self.root / "cache129", jobs=4,
                       longform=True)
        self.assertEqual(report["frames"], 129)
        self._assert_frame_colors(self._decoded_frames(movie), 129)

    def test_finish_falls_back_to_legacy_filter_script_option(self):
        calls = []

        def fake_run(tool, *args, timeout=None):
            calls.append(args)
            if "-/filter_complex" in args:
                raise ValueError(
                    "ffmpeg: Unrecognized option '/filter_complex'.\n"
                    "Error splitting the argument list: Option not found")
            return b""

        doc = {"fps": 24, "frames": 1, "shots": []}
        movie = self.root / "movie.mp4"
        filters = [f"[{i}:v:0]null[shot{i}]" for i in range(400)]
        with patch.object(media, "_run", fake_run):
            media._finish(doc, {}, movie, {}, [], filters)
        self.assertEqual(len(calls), 2)
        self.assertIn("-/filter_complex", calls[0])
        self.assertIn("-filter_complex_script", calls[1])
        self.assertFalse(movie.with_suffix(".filter.txt").exists())

    def test_default_score_matches_legacy_sample_output(self):
        events = [
            {"kind": "note", "start": 0.0, "duration": 0.25},
            {"kind": "pad", "beat": 4, "duration": 0.75},
        ]
        bpm = 120.0
        available = 3 * sound.RATE
        seed = 17
        new_path = self.root / "new.raw"
        size = sound._score(events, new_path, available, bpm,
                            random.Random(seed), False)
        self.assertEqual(size, 132000)

        # Legacy reference: write every pending event into each second without
        # skipping silent blocks or filtering inactive events.
        rng = random.Random(seed)
        pending = []
        for event in events:
            start = (sound._samples(event["beat"] * 60 / bpm)
                     if "beat" in event
                     else sound._samples(event.get("start", 0)))
            count = sound._samples(event["duration"])
            source = sound._synth(
                event["kind"], count,
                sound._number(event.get("note", 60), 0, 120, "note"),
                random.Random(rng.getrandbits(64)))
            pending.append((start, start + count, sound._gain(event), source))
        legacy = array("f")
        for pos in range(0, size, sound.RATE):
            length = min(sound.RATE, size - pos)
            buf = array("f", [0]) * (length * 2)
            for start, end, gain, source in pending:
                for i in range(max(0, start - pos), min(length, end - pos)):
                    buf[2 * i] = buf[2 * i + 1] = buf[2 * i] + gain * next(source)
            legacy.extend(buf)
        if sys.byteorder != "little":
            legacy.byteswap()
        legacy_path = self.root / "legacy.raw"
        with legacy_path.open("xb") as stream:
            legacy.tofile(stream)
        self.assertEqual(new_path.read_bytes(), legacy_path.read_bytes())

    def test_non_boolean_longform_rejected_by_every_entrypoint(self):
        missing = self.root / "missing.json"
        calls = {
            "plan": lambda value: plan(missing, longform=value),
            "media.render": lambda value: media.render(
                missing, self.root / "o.mp4", longform=value),
            "media.verify": lambda value: media.verify(
                missing, self.root / "o.mp4", longform=value),
            "jobs.status": lambda value: jobs.status(
                missing, cache=self.root / "c", longform=value),
            "jobs.build": lambda value: jobs.build(
                missing, self.root / "o.mp4", cache=self.root / "c", longform=value),
            "quality.review": lambda value: quality.review(
                missing, self.root / "o.mp4", longform=value),
            "chapters.assemble": lambda value: chapters.assemble(
                missing, self.root / "out", cache=self.root / "c", longform=value),
            "sound.mix": lambda value: sound.mix(
                missing, self.root / "o.wav", longform=value),
            "inspect_take": lambda value: inspect_mod.inspect_take(
                missing, self.root / "o.mp4", self.root / "evidence", longform=value),
            "remux.reuse_picture": lambda value: remux.reuse_picture(
                None, None, None, None, None, None, None, None, longform=value),
        }
        for name, call in calls.items():
            for value in (1, 0, "true", None, 1.0, []):
                with self.subTest(entry=name, value=value), \
                        self.assertRaisesRegex(ValueError, "boolean"):
                    call(value)


if __name__ == "__main__":
    unittest.main()
