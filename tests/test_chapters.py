import hashlib
import inspect
import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from avs import media
from avs.chapters import _audio_seams, _frame, _timeline, assemble


class ChapterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manifest = self.root / "chapters.json"
        self.spec = {"version": 1, "chapters": []}
        for index, color in enumerate(("#ff0000", "#0000ff")):
            name = f"p{index}.json"
            self.spec["chapters"].append({"id": f"part{index}", "project": name})
            doc = {"version": 1, "width": 160, "height": 90, "fps": 29,
                   "shots": [{"id": "x", "frames": 7, "color": color, "caption": f"第{index}章"}]}
            self.save(self.root / name, doc)
        self.save(self.manifest, self.spec)

    def save(self, path, doc):
        path.write_text(json.dumps(doc), encoding="utf-8")

    def music(self, name, count):
        with wave.open(str(self.root / name), "wb") as track:
            track.setparams((1, 2, 44100, 0, "NONE", ""))
            track.writeframes((b"\x00\x28" * 24 + b"\x00\xd8" * 24) * (count // 24))

    def take(self, name):
        return assemble(self.manifest, self.root / name, cache=self.root / "cache")

    def pcm_file(self, name, samples, *, cut=None, sound=1000):
        path = self.root / name
        values = []
        for index in range(samples):
            value = sound
            if cut is not None and cut - 32 <= index < cut and name.startswith("silent"):
                value = 0
            elif cut is not None and index >= cut:
                value = sound + 18000
            values.extend((value, value))
        path.write_bytes(struct.pack(f"<{len(values)}h", *values))
        return path

    def rows(self, frames=24, fps=24):
        return [
            {"id": "left", "start": 0, "end": frames},
            {"id": "right", "start": frames, "end": frames * 2},
        ], {"fps": fps, "frames": frames * 2, "audio": "chapters"}

    def test_frame_identity_does_not_depend_on_container_color_tags(self):
        movie = self.root / "base.mp4"
        tagged = self.root / "tagged.mp4"
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "testsrc2=s=160x90:r=24:d=0.5", "-c:v", "libx264", movie)
        media._run("ffmpeg", "-nostdin", "-n", "-i", movie, "-c:v", "copy",
                   "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709", tagged)
        self.assertEqual(_frame(movie, 3, 24), _frame(tagged, 3, 24))
        self.assertNotEqual(_frame(movie, 3, 24), _frame(tagged, 4, 24))
        still = self.root / "100% match.png"
        self.assertEqual(_frame(tagged, 3, 24, preview=still), _frame(movie, 3, 24))
        expected = media._run("ffmpeg", "-nostdin", "-ss", f"{2.75/24:.9f}", "-i", tagged,
                              "-map", "0:v:0", "-frames:v", "1",
                              "-vf", "scale=320:180:force_original_aspect_ratio=decrease",
                              "-c:v", "png", "-threads", "1", "-f", "image2pipe", "-")
        self.assertEqual(still.read_bytes(), expected)

    def test_global_clock_mixed_audio_captions_and_rebuild(self):
        path = self.root / "p0.json"
        doc = json.loads(path.read_text())
        self.music("part.wav", 6000)
        doc.update(audio="a", assets={"a": {"kind": "audio", "path": "part.wav"}})
        self.save(path, doc)
        first = self.take("first")
        self.assertEqual(first["codecs"], ["h264", "aac", "mov_text"])
        self.assertEqual(first["pcm_samples"], round(14 * 48000 / 29))
        self.assertEqual([(r["start"], r["end"]) for r in first["chapters"]], [(0, 7), (7, 14)])
        self.assertEqual(first["seams"][0]["frame"], 7)
        self.assertTrue(first["audio_seams"]["pass"])
        self.assertEqual(first["audio_seams"]["findings"], [])
        self.assertEqual(first["audio_seams"]["mode"], "chapters")
        self.assertTrue(first["audio_seams"]["checks"][0]["aligned"])
        self.assertEqual(first["audio_seams"]["checks"][0]["findings"], [])
        folder = self.root / "first"
        for image in first["seams"][0]["images"]:
            self.assertTrue((folder / image).read_bytes().startswith(b"\x89PNG"))
        movie = folder / "video.mp4"
        pixels = media._run("ffmpeg", "-i", movie, "-map", "0:v", "-vf", "scale=1:1",
                            "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        self.assertEqual([v > 200 for v in pixels[0::3]], [True] * 7 + [False] * 7)
        self.assertEqual([v > 200 for v in pixels[2::3]], [False] * 7 + [True] * 7)
        decoded = media._run("ffmpeg", "-i", movie, "-map", "0:a", "-ac", "1", "-f", "s16le", "-")
        self.assertGreater(max(decoded[3000:12000]), 0)
        self.assertEqual(set(decoded[30000:40000]), {0})
        with self.assertRaises(FileExistsError):
            self.take("first")
        self.assertEqual(json.loads((folder / "report.json").read_text()), first)
        self.music("score.wav", 12000)
        self.spec["audio"] = "score.wav"
        self.save(self.manifest, self.spec)
        second = self.take("second")
        self.assertEqual(second["audio"], "master")
        self.assertTrue(second["audio_seams"]["pass"])
        self.assertEqual(second["audio_seams"]["findings"], [])
        self.assertEqual(second["audio_seams"]["mode"], "master")
        decoded = media._run("ffmpeg", "-i", self.root / "second" / "video.mp4",
                             "-map", "0:a", "-ac", "1", "-f", "s16le", "-")
        self.assertGreater(max(decoded[30000:40000]), 0)
        self.assertEqual([r["final"]["state"] for r in second["chapters"]], ["hit", "hit"])

    def test_silent_and_failed_master(self):
        self.assertEqual(self.take("silent")["codecs"], ["h264", "mov_text"])
        self.music("short.wav", 12)
        self.spec["audio"] = "short.wav"
        self.save(self.manifest, self.spec)
        with self.assertRaisesRegex(ValueError, "shorter"):
            self.take("bad")
        self.assertFalse((self.root / "bad").exists())

    def test_short_chapters_surround_reordered_video(self):
        # The short takes have a different decode lead-in from the middle take.
        for i, frames in ((0, 1), (2, 2)):
            doc = json.loads((self.root / "p0.json").read_bytes())
            doc["shots"][0]["frames"] = frames
            self.save(self.root / f"p{i}.json", doc)
        self.spec["chapters"].append({"id": "last", "project": "p2.json"})
        self.save(self.manifest, self.spec)
        result = self.take("short")
        self.assertEqual([s["frame"] for s in result["seams"]], [1, 8])
        folder = self.root / "short"

        def pixels(name):
            return media._run("ffmpeg", "-nostdin", "-i", folder / name, "-map", "0:v:0",
                              "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")

        self.assertEqual(pixels("video.mp4"),
                         b"".join(pixels(row["take"]) for row in result["chapters"]))

    def test_reject_mismatch_duplicates_and_escape(self):
        path = self.root / "p1.json"
        doc = json.loads(path.read_text())
        doc["fps"] += 1
        self.save(path, doc)
        with self.assertRaisesRegex(ValueError, "fps"):
            _timeline(self.manifest)
        for change in ({"project": "../outside.json"}, {"id": "part0"}, {"unknown": 1}):
            row = {**self.spec["chapters"][1], **change}
            self.save(self.manifest, {"version": 1, "chapters": [self.spec["chapters"][0], row]})
            with self.assertRaises(ValueError):
                _timeline(self.manifest)

    def test_audio_seam_gate_normal_and_injected_faults(self):
        rows, film = self.rows()
        healthy = self.pcm_file("healthy.pcm", 96000)
        result = _audio_seams(healthy, rows, film,
                              observed_boundaries=[48000], observed_total=96000)
        self.assertTrue(result["pass"])
        self.assertEqual(result["findings"], [])
        self.assertTrue(result["checks"][0]["aligned"])
        self.assertEqual(result["checks"][0]["silence_samples"], 0)

        slipped = _audio_seams(healthy, rows, film,
                               observed_boundaries=[47999], observed_total=96000)
        self.assertFalse(slipped["pass"])
        self.assertEqual([f["code"] for f in slipped["findings"]],
                         ["audio_sample_alignment"])
        self.assertEqual(slipped["findings"][0]["delta_samples"], -1)

        silent = self.pcm_file("silent.pcm", 96000, cut=48000)
        silent_gate = _audio_seams(silent, rows, film,
                                   observed_boundaries=[48000], observed_total=96000)
        self.assertFalse(silent_gate["pass"])
        self.assertEqual([f["code"] for f in silent_gate["findings"]],
                         ["audio_silence_gap"])
        self.assertGreaterEqual(silent_gate["findings"][0]["silence_samples"], 8)

        stepped = self.pcm_file("stepped.pcm", 96000, cut=48000)
        step_gate = _audio_seams(stepped, rows, film,
                                 observed_boundaries=[48000], observed_total=96000)
        self.assertFalse(step_gate["pass"])
        self.assertEqual([f["code"] for f in step_gate["findings"]], ["audio_step"])
        self.assertGreater(step_gate["findings"][0]["step"],
                           step_gate["findings"][0]["threshold"])

    def test_audio_step_uses_symmetric_negative_peak_levels(self):
        rows, film = self.rows()
        levels = self.root / "negative-moderate.pcm"
        values = []
        for index in range(96000):
            value = -10000 if index < 48000 else -20000
            values.extend((value, value))
        levels.write_bytes(struct.pack(f"<{len(values)}h", *values))
        result = _audio_seams(levels, rows, film,
                              observed_boundaries=[48000], observed_total=96000)
        self.assertTrue(result["pass"])
        self.assertEqual(result["checks"][0]["left_peak"], 10000)
        self.assertEqual(result["checks"][0]["right_peak"], 20000)
        self.assertEqual(result["findings"], [])

        jump = self.root / "negative-step.pcm"
        values = []
        for index in range(96000):
            value = -1000 if index < 48000 else -30000
            values.extend((value, value))
        jump.write_bytes(struct.pack(f"<{len(values)}h", *values))
        failed = _audio_seams(jump, rows, film,
                              observed_boundaries=[48000], observed_total=96000)
        self.assertFalse(failed["pass"])
        self.assertEqual([f["code"] for f in failed["findings"]], ["audio_step"])
        self.assertEqual(failed["checks"][0]["left_peak"], 1000)
        self.assertEqual(failed["checks"][0]["right_peak"], 30000)

    def test_audio_gate_allows_a_genuinely_silent_chapter(self):
        rows, film = self.rows()
        path = self.root / "silent-chapter.pcm"
        values = []
        for index in range(96000):
            value = 1000 if index < 48000 else 0
            values.extend((value, value))
        path.write_bytes(struct.pack(f"<{len(values)}h", *values))
        result = _audio_seams(path, rows, film,
                              observed_boundaries=[48000], observed_total=96000)
        self.assertTrue(result["pass"])
        self.assertEqual(result["findings"], [])

    def test_short_chapters_with_audio_parallel_matches_serial(self):
        for index, frames in enumerate((1, 2)):
            doc = json.loads((self.root / f"p{index}.json").read_bytes())
            self.music(f"short-audio-{index}.wav", 6000)
            doc["shots"][0]["frames"] = frames
            doc.update(audio="a",
                       assets={"a": {"kind": "audio", "path": f"short-audio-{index}.wav"}})
            self.save(self.root / f"p{index}.json", doc)
        serial_cache = self.root / "serial-cache"
        parallel_cache = self.root / "parallel-cache"
        serial = assemble(self.manifest, self.root / "serial", cache=serial_cache)
        self.assertEqual([s["frame"] for s in serial["seams"]], [1])
        self.assertTrue(serial["audio_seams"]["pass"])
        self.assertEqual(serial["audio_seams"]["mode"], "chapters")
        before = {p.relative_to(serial_cache): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in serial_cache.rglob("*") if p.is_file()}
        parallel = assemble(self.manifest, self.root / "parallel",
                            cache=parallel_cache, jobs=2)
        self.assertEqual(parallel["sha256"], serial["sha256"])
        self.assertEqual((self.root / "parallel" / "video.mp4").read_bytes(),
                         (self.root / "serial" / "video.mp4").read_bytes())
        self.assertTrue(parallel["audio_seams"]["pass"])
        self.assertEqual(parallel["audio_seams"]["checks"],
                         serial["audio_seams"]["checks"])
        after = {p.relative_to(serial_cache): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in serial_cache.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        with self.assertRaises(FileExistsError):
            assemble(self.manifest, self.root / "parallel", cache=parallel_cache, jobs=2)

    def test_parallel_failure_leaves_no_output_and_never_drops_chapter(self):
        bad = self.root / "bad.json"
        self.save(bad, {
            "version": 1, "width": 160, "height": 90, "fps": 29,
            "assets": {"v": {"kind": "video", "path": "missing.mp4"}},
            "shots": [{"id": "x", "frames": 7, "asset": "v"}],
        })
        self.spec["chapters"].append({"id": "bad", "project": "bad.json"})
        self.save(self.manifest, self.spec)
        output = self.root / "failed-parallel"
        with self.assertRaises((OSError, ValueError)):
            assemble(self.manifest, output, cache=self.root / "fail-cache", jobs=2)
        self.assertFalse(output.exists())

    def test_parallel_timeout_propagates_to_chapter_workers_and_leaves_no_output(self):
        output = self.root / "timed-out"
        cache = self.root / "timeout-cache"
        with self.assertRaises(subprocess.TimeoutExpired):
            assemble(self.manifest, output, cache=cache, jobs=2, timeout=1e-9)
        self.assertFalse(output.exists())

    def test_parallel_cache_creates_only_used_buckets(self):
        output = self.root / "lazy-cache"
        cache = self.root / "csv-cache"
        assemble(self.manifest, output, cache=cache, jobs=2)
        namespace = cache / ".avs-parallel-2"
        buckets = [path for path in namespace.rglob("*")
                   if path.is_dir() and len(path.name) == 2]
        # Lazy buckets: two chapters each contain only real media keys, far less
        # than the 512 empty bucket directories the eager prebuild created.
        self.assertLess(len(buckets), 64)
        for chapter in ("chapter-0000", "chapter-0001"):
            self.assertTrue((namespace / chapter / ".avs-cache-v1").is_dir())

    def test_jobs_and_timeout_validation_and_explicit_limits(self):
        self.assertEqual(inspect.signature(assemble).parameters["jobs"].default, 1)
        self.assertEqual(inspect.signature(assemble).parameters["timeout"].default, 300)
        self.assertEqual(media._active_timeout(), 300)
        with media._timeout_scope(601):
            self.assertEqual(media._active_timeout(), 601)
        self.assertEqual(media._active_timeout(), 300)
        for value in (0, 5, True, False, 2.0, "2", None):
            with self.subTest(jobs=value), self.assertRaisesRegex(ValueError, "jobs"):
                assemble(self.manifest, self.root / "bad-jobs",
                         cache=self.root / "jobs-cache", jobs=value)
        for value in (0, -1, True, False, math.nan, math.inf, "300", None):
            with self.subTest(timeout=value), self.assertRaisesRegex(ValueError, "timeout"):
                assemble(self.manifest, self.root / "bad-timeout",
                         cache=self.root / "timeout-cache", timeout=value)
        self.assertFalse((self.root / "bad-jobs").exists())
        self.assertFalse((self.root / "bad-timeout").exists())

    def test_cli_rejects_bad_jobs_timeout_and_tiny_timeout_nonzero(self):
        for extra, needle in (("--jobs 5", b"jobs"), ("--timeout 0", b"timeout"),
                              ("--timeout 0.0001", b"timed out")):
            with self.subTest(extra=extra):
                output = self.root / ("cli-" + extra.replace(" ", "-"))
                result = subprocess.run(
                    [sys.executable, "-B", "-m", "avs.chapters", str(self.manifest),
                     str(output), "--cache", str(self.root / "cli-cache"), *extra.split()],
                    capture_output=True, timeout=30, stdin=subprocess.DEVNULL, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(needle, result.stderr.lower())
                self.assertFalse(output.exists())
