import json
import math
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from avs import media, plan, verify


class MediaAudioTailTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "project.json"
        self.movie = self.root / "take.mp4"
        self.wav = self.root / "sound.wav"
        self.doc = {
            "version": 1, "width": 160, "height": 90, "fps": 24,
            "assets": {"sound": {"kind": "audio", "path": "sound.wav"}},
            "audio": "sound",
            "shots": [{"id": "pictures", "color": "#336699", "frames": 24}],
        }

    def save(self):
        self.project.write_text(json.dumps(self.doc), encoding="utf-8")

    def write_wav(self, samples, rate=48000):
        # One unique final sample makes tail preservation observable after AAC.
        values = [4000] * samples
        if samples:
            values[-1] = 12345
        with wave.open(str(self.wav), "wb") as sound:
            sound.setparams((1, 2, rate, 0, "NONE", ""))
            sound.writeframes(struct.pack(f"<{len(values)}h", *values))

    def decoded(self):
        probe = media._run(
            "ffprobe", "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=time_base,duration_ts", "-of", "json", self.movie,
        )
        stream = json.loads(probe)["streams"][0]
        numerator, denominator = (int(part) for part in stream["time_base"].split("/"))
        presentation_samples = round(
            Fraction(stream["duration_ts"]) * Fraction(numerator, denominator) * 48000
        )
        raw = media._run("ffmpeg", "-v", "error", "-i", self.movie, "-map", "0:a:0",
                         "-f", "s16le", "-ac", "1", "-ar", "48000", "-")
        values = struct.unpack(f"<{len(raw) // 2}h", raw)
        # FFmpeg 6/7 emit the final padded AAC frame when decoding to raw PCM,
        # while FFmpeg 8/9 stop at the MP4 edit-list duration. Compare the
        # decoded content against the exact presentation sample count declared
        # by the container instead of codec frame padding.
        return values[:presentation_samples]

    def test_zero_shortfall_and_longer_audio_trim_to_exact_round_sample_boundary(self):
        self.save()
        frames = plan(self.project)["frames"]
        target = round(Fraction(frames * 48000, self.doc["fps"]))
        for samples in (target, target + 3000):
            with self.subTest(samples=samples):
                self.write_wav(samples)
                self.movie.unlink(missing_ok=True)
                receipt = media.render(self.project, self.movie)
                self.assertEqual(receipt["frames"], frames)
                self.assertEqual(len(self.decoded()), target)
                self.assertEqual(verify(self.project, self.movie), receipt)

    def test_shortfall_up_to_one_frame_is_padded_and_tail_is_preserved(self):
        self.save()
        frames = plan(self.project)["frames"]
        target = round(Fraction(frames * 48000, self.doc["fps"]))
        for shortfall in (80, 320, 800, 1216, 1680, 1920, 2000):
            with self.subTest(shortfall=shortfall):
                samples = target - shortfall
                self.write_wav(samples)
                self.movie.unlink(missing_ok=True)
                receipt = media.render(self.project, self.movie)
                decoded = self.decoded()
                self.assertEqual(receipt["frames"], frames)
                self.assertEqual(len(decoded), target)
                self.assertGreater(abs(decoded[samples - 5]), 100)
                # AAC band-limits a step to digital silence; allow the codec's
                # short ringing transient while verifying the padded sample count.
                self.assertLess(max(abs(v) for v in decoded[samples:]), 512)
                if shortfall >= 800:
                    self.assertEqual(decoded[-32:], (0,) * 32)
                self.assertEqual(verify(self.project, self.movie), receipt)

    def test_more_than_one_frame_short_is_rejected_without_output_or_overwrite(self):
        self.save()
        frames = plan(self.project)["frames"]
        target = round(Fraction(frames * 48000, self.doc["fps"]))
        self.write_wav(target - 2001)
        fresh = self.root / "fresh.mp4"
        with self.assertRaisesRegex(ValueError, "soundtrack is shorter than the edit"):
            media.render(self.project, fresh)
        self.assertFalse(fresh.exists())
        self.movie.write_bytes(b"existing take")
        with self.assertRaisesRegex(ValueError, "fresh"):
            media.render(self.project, self.movie)
        self.assertEqual(self.movie.read_bytes(), b"existing take")

    def test_non_integral_frame_samples_use_exact_rational_one_frame_limit(self):
        self.doc.update(fps=37)
        self.doc["shots"][0]["frames"] = 14
        self.save()
        exact_target = Fraction(plan(self.project)["frames"] * 48000, self.doc["fps"])
        target = round(exact_target)
        one_frame = Fraction(48000, self.doc["fps"])
        for delta in (0, 100, math.floor(one_frame), math.ceil(one_frame)):
            with self.subTest(delta=delta):
                self.write_wav(target - delta)
                self.movie.unlink(missing_ok=True)
                if delta <= one_frame:
                    receipt = media.render(self.project, self.movie)
                    self.assertEqual(len(self.decoded()), target)
                    self.assertEqual(verify(self.project, self.movie), receipt)
                else:
                    with self.assertRaisesRegex(ValueError, "shorter"):
                        media.render(self.project, self.movie)
                    self.assertFalse(self.movie.exists())

    def test_round_floor_ceil_differences_use_exact_target_sample_count(self):
        self.doc.update(fps=37)
        for frames in (10, 14):
            with self.subTest(frames=frames):
                self.doc["shots"][0]["frames"] = frames
                self.save()
                exact = Fraction(frames * 48000, self.doc["fps"])
                self.assertEqual(math.floor(exact), 12972 if frames == 10 else 18162)
                self.assertEqual(math.ceil(exact), 12973 if frames == 10 else 18163)
                target = round(exact)
                self.write_wav(target)
                self.movie.unlink(missing_ok=True)
                receipt = media.render(self.project, self.movie)
                self.assertEqual(len(self.decoded()), target)
                self.assertEqual(verify(self.project, self.movie), receipt)

    def test_fractional_project_fps_is_rejected(self):
        self.doc["fps"] = 23.976
        self.save()
        with self.assertRaisesRegex(ValueError, "fps: expected an integer in 1\\.\\.120"):
            plan(self.project)

    def test_one_frame_project_padding(self):
        self.doc["shots"][0]["frames"] = 1
        self.save()
        target = 2000
        self.write_wav(target - 2000)
        receipt = media.render(self.project, self.movie)
        self.assertEqual(receipt["frames"], 1)
        self.assertEqual(len(self.decoded()), target)
        self.assertEqual(set(self.decoded()), {0})

    def test_cli_rejects_over_one_frame_shortfall_with_nonzero_exit(self):
        self.save()
        frames = plan(self.project)["frames"]
        target = round(Fraction(frames * 48000, self.doc["fps"]))
        self.write_wav(target - 2001)
        result = subprocess.run(
            [sys.executable, "-B", "-m", "avs", "render", str(self.project), str(self.movie)],
            capture_output=True, timeout=30, stdin=subprocess.DEVNULL, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"soundtrack is shorter than the edit", result.stderr)
        self.assertFalse(self.movie.exists())


class MediaTimeoutTests(unittest.TestCase):
    def test_default_timeout_and_explicit_override_remain_compatible(self):
        calls = []

        def fake(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, b"ok", b"")

        with patch.object(media.subprocess, "run", fake):
            self.assertEqual(media._run("ffmpeg", "-version"), b"ok")
            self.assertEqual(media._run("ffmpeg", "-version", timeout=17.5), b"ok")
            self.assertEqual(media.SUBPROCESS_TIMEOUT, 300)
            self.assertEqual(media.DEFAULT_TIMEOUT, 300)
            self.assertEqual(media._active_timeout(), 300)
            with media._timeout_scope(420):
                self.assertEqual(media._active_timeout(), 420)
                self.assertEqual(media._run("ffprobe", "-version"), b"ok")
                self.assertEqual(media._run("ffprobe", "-version", timeout=9.5), b"ok")
            self.assertEqual(calls[0][1]["timeout"], 300)
            self.assertEqual(calls[1][1]["timeout"], 17.5)
            self.assertEqual(calls[2][1]["timeout"], 420)
            self.assertEqual(calls[3][1]["timeout"], 9.5)
            self.assertEqual(media._active_timeout(), 300)
            self.assertEqual(media._run("ffmpeg", "-version"), b"ok")
            self.assertEqual(calls[4][1]["timeout"], 300)

    def test_concurrent_timeout_scopes_are_isolated_per_thread(self):
        observed = {}
        lock = threading.Lock()
        barrier = threading.Barrier(2)

        def fake(command, **kwargs):
            with lock:
                observed[command[-1]] = kwargs["timeout"]
            return subprocess.CompletedProcess(command, 0, b"ok", b"")

        def worker(label, expected, explicit=None):
            with media._timeout_scope(expected):
                barrier.wait(timeout=10)
                before = media._active_timeout()
                if explicit is None:
                    media._run("ffprobe", label)
                else:
                    media._run("ffprobe", label, timeout=explicit)
                barrier.wait(timeout=10)
                return before, media._active_timeout()

        with patch.object(media.subprocess, "run", fake):
            results = {}
            threads = [
                threading.Thread(target=lambda: results.setdefault(
                    "a", worker("a", 11))),
                threading.Thread(target=lambda: results.setdefault(
                    "b", worker("b", 22, explicit=7.5))),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
                self.assertFalse(thread.is_alive())
        self.assertEqual(results["a"], (11, 11))
        self.assertEqual(results["b"], (22, 22))
        self.assertEqual(observed, {"a": 11, "b": 7.5})
        self.assertEqual(media._active_timeout(), 300)

    def test_jobs_worker_threads_inherit_timeout_without_global_leak(self):
        from avs import jobs

        with media._timeout_scope(37), jobs.ThreadPoolExecutor(max_workers=1) as pool:
            inherited = pool.submit(media._active_timeout).result(timeout=10)
        with jobs.ThreadPoolExecutor(max_workers=1) as pool:
            outside = pool.submit(media._active_timeout).result(timeout=10)
        self.assertEqual(inherited, 37)
        self.assertEqual(outside, 300)

    def test_render_accepts_explicit_timeout(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project = root / "project.json"
        movie = root / "take.mp4"
        project.write_text(json.dumps({
            "version": 1, "width": 160, "height": 90, "fps": 24,
            "shots": [{"id": "pictures", "color": "#336699", "frames": 2}],
        }), encoding="utf-8")
        receipt = media.render(project, movie, timeout=30)
        self.assertEqual(receipt["frames"], 2)
        self.assertEqual(media._active_timeout(), 300)
        self.assertEqual(verify(project, movie), receipt)

    def test_check_hook_remains_three_arg_compatible(self):
        check = media._check
        calls = []

        def legacy(*args):
            calls.append(len(args))
            return check(*args)

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        project = root / "project.json"
        movie = root / "take.mp4"
        project.write_text(json.dumps({
            "version": 1, "width": 160, "height": 90, "fps": 24,
            "shots": [{"id": "pictures", "color": "#336699", "frames": 2}],
        }), encoding="utf-8")
        with patch.object(media, "_check", legacy):
            receipt = media.render(project, movie)
        self.assertEqual(receipt["frames"], 2)
        self.assertEqual(calls, [3])

    def test_timeout_rejects_nonpositive_nonfinite_and_bool(self):
        for value in (True, False, 0, -1, 0.0, float("nan"), float("inf"), "1", None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "timeout"):
                media._timeout(value)

    def test_explicit_and_scoped_timeout_are_validated(self):
        self.assertEqual(media._timeout(1), 1)
        self.assertEqual(media._timeout(300.5), 300.5)
        with self.assertRaisesRegex(ValueError, "timeout"):
            media._run("ffmpeg", "-version", timeout=0)
        with self.assertRaisesRegex(ValueError, "timeout"), media._timeout_scope(False):
            pass

    def test_real_timeout_raises_timeout_expired_without_hanging(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            media._run("ffmpeg", "-re", "-f", "lavfi", "-i",
                       "testsrc2=s=32x32:r=1:d=30", "-f", "null", "-", timeout=0.05)
        self.assertEqual(caught.exception.timeout, 0.05)


if __name__ == "__main__":
    unittest.main()
