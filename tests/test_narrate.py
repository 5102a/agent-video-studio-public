import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from avs.cache import file_hash, task_key
from avs.narrate import Provider, _windows, narrate


def tone(path, sample=300, count=2400, rate=24000):
    with wave.open(str(path), "wb") as sound:
        sound.setparams((1, 2, rate, count, "NONE", "not compressed"))
        sound.writeframes(sample.to_bytes(2, "little", signed=True) * count)


class NarrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "cache"
        self.script = self.root / "speech.json"
        self.recording = self.root / "line.wav"
        tone(self.recording)
        self.calls = []
        self.providers = {"test": Provider("voice-v1", self.synthesize)}
        self.doc = {
            "version": 1, "duration_ms": 1000,
            "roles": {"a": {"provider": "recording"}, "b": {"provider": "test", "voice": "V"}},
            "segments": [
                {"id": "one", "role": "a", "text": "你好。", "start_ms": 50,
                 "end_ms": 200, "path": "line.wav"},
                {"id": "two", "role": "b", "text": "Hi!", "start_ms": 400},
            ],
        }

    def synthesize(self, text, voice, rate, output):
        self.calls.append((text, voice, rate))
        tone(output, -400, 4801, 48000)

    def build(self, name):
        self.script.write_text(json.dumps(self.doc), encoding="utf-8")
        return narrate(self.script, self.root / name, self.cache, providers=self.providers)

    def test_sample_alignment_pauses_srt_and_integrity(self):
        receipt = self.build("take 1")
        folder = self.root / "take 1"
        self.assertEqual(json.loads((folder / "receipt.json").read_text("utf-8")), receipt)
        for name, digest in receipt["files"].items():
            self.assertEqual(file_hash(folder / name), digest)
        self.assertEqual(self.calls, [("Hi!", "V", 0)])
        self.assertEqual(receipt["segments"][1]["end_sample"], 24001)
        with wave.open(str(folder / "narration.wav"), "rb") as sound:
            self.assertEqual(sound.getparams()[:4], (1, 2, 48000, 48000))
            self.assertEqual(sound.readframes(2400), bytes(4800))
            self.assertTrue(any(sound.readframes(4800)))
            self.assertEqual(sound.readframes(12000), bytes(24000))
            self.assertTrue(any(sound.readframes(4801)))
            self.assertEqual(sound.readframes(24000), bytes(23999 * 2))
        self.assertEqual((folder / "narration.srt").read_text("utf-8"),
                         "1\n00:00:00,050 --> 00:00:00,150\n你好。\n\n"
                         "2\n00:00:00,400 --> 00:00:00,501\nHi!\n\n")
        with self.assertRaises(FileExistsError):
            self.build("take 1")

    def test_cache_dependencies_and_corruption(self):
        first = self.build("a")
        self.doc["segments"][1]["start_ms"] = 500
        second = self.build("b")
        self.assertEqual([x["state"] for x in second["segments"]], ["hit", "hit"])
        self.assertNotEqual(first["files"], second["files"])
        tone(self.recording, 500)
        self.assertEqual([x["state"] for x in self.build("c")["segments"]], ["built", "hit"])
        self.doc["roles"]["b"]["voice"] = "Other"
        key = self.build("d")["segments"][1]["key"]
        next(self.cache.rglob(key + ".wav")).write_bytes(b"corrupt")
        self.assertEqual(self.build("e")["segments"][1]["state"], "built")
        self.providers["test"] = Provider("voice-v2", self.synthesize)
        self.assertNotEqual(key, self.build("f")["segments"][1]["key"])
        self.assertEqual(len(self.calls), 4)

    def test_no_trimming_or_partial_output(self):
        self.doc["segments"][1]["end_ms"] = 500
        with self.assertRaisesRegex(ValueError, "two: speech needs"):
            self.build("take")
        self.assertFalse((self.root / "take").exists())

    def test_recording_change_between_cached_uses_aborts_take(self):
        self.build("before")
        self.doc["segments"].append(dict(self.doc["segments"][0], id="again",
                                         start_ms=700, end_ms=900))

        def replace(text, voice, rate, output):
            tone(self.recording, 500)
            self.synthesize(text, voice, rate, output)

        self.providers["test"] = Provider("replace", replace)
        with self.assertRaisesRegex(ValueError, "recording changed"):
            self.build("mixed")
        self.assertFalse((self.root / "mixed").exists())

    def test_voice_and_engine_fingerprints_have_separate_cache_fields(self):
        for i, (engine, voice) in enumerate([("version:1", "2"), ("version", "1:2")]):
            self.providers["test"] = Provider(engine, self.synthesize, lambda _, v=voice: v)
            self.assertEqual(self.build(str(i))["segments"][1]["state"], "built")
        self.assertEqual(self.build("repeat")["segments"][1]["state"], "hit")
        self.assertEqual(len(self.calls), 2)

    def test_only_unambiguous_custom_keys_reuse_legacy_cache(self):
        for i, name in enumerate(("version", "version:1:2")):
            self.providers["test"] = Provider(name, self.synthesize)
            result = self.build(str(i))
            line = result["segments"][1]
            legacy = {"speech": 1, "role": line["settings"], "text": line["text"],
                      "fingerprint": name, "ffmpeg": result["ffmpeg"], "sample_rate": 48000}
            self.assertEqual(line["key"] == task_key(legacy, ".wav"), i == 0)

    def test_reject_damaged_or_silent_recording(self):
        self.recording.write_bytes(self.recording.read_bytes()[:-2])
        with self.assertRaisesRegex(ValueError, "length"):
            self.build("take")
        tone(self.recording, 0)
        with self.assertRaisesRegex(ValueError, "silent"):
            self.build("take")
        self.assertFalse((self.root / "take").exists())

    @patch("avs.narrate._windows")
    def test_windows_provider_selection(self, windows):
        def synthesize(provider, text, voice, rate, path):
            self.synthesize(text, voice, rate, path)

        windows.side_effect = synthesize
        with patch.dict(os.environ, {"AVS_WINRT_VOICE_ID": "test.local.voice"}):
            self.doc["roles"]["b"] = {"provider": "winrt", "voice": "LOCAL_VOICE_ID"}
            first = self.build("winrt")["segments"][1]
            self.assertEqual(windows.call_args.args[:4],
                             ("winrt", "Hi!", "LOCAL_VOICE_ID", 0))
            self.doc["roles"]["b"] = {"provider": "sapi", "voice": "LOCAL_VOICE_NAME"}
            second = self.build("sapi")["segments"][1]
            self.assertEqual(windows.call_args.args[:4],
                             ("sapi", "Hi!", "LOCAL_VOICE_NAME", 0))
        self.assertNotEqual(first["key"], second["key"])
        self.doc["roles"]["b"] = {"provider": "winrt", "voice": "LOCAL_VOICE_ID"}
        with (
            patch.dict(os.environ, {"AVS_WINRT_VOICE_ID": ""}),
            self.assertRaisesRegex(ValueError, "AVS_WINRT_VOICE_ID"),
        ):
            self.build("unknown")

    @unittest.skipUnless(sys.platform == "win32", "WinRT bridge requires Windows")
    @patch("avs.narrate.launch")
    def test_winrt_bridge_receives_configured_voice_id(self, launch):
        output = self.root / "bridge" / "line.wav"
        output.parent.mkdir()
        with patch.dict(os.environ, {"AVS_WINRT_VOICE_ID": "test.local.voice"}):
            _windows("winrt", "Hi!", "LOCAL_VOICE_ID", 0, output)
        request = json.loads(output.with_suffix(".json").read_text("utf-8"))
        self.assertEqual(request["voice"], "LOCAL_VOICE_ID")
        self.assertEqual(request["voiceId"], "test.local.voice")
        self.assertEqual(launch.call_args.kwargs, {"timeout": 45})

    @patch("avs.narrate.launch")
    def test_reject_untrusted_script_before_launch(self, launch):
        for change in ({"path": "../escape.wav"}, {"path": "https://host/a.wav"},
                       {"text": "<speak/>"}, {"start_ms": True}, {"end_ms": 401},
                       {"command": "anything"}, {"role": "unknown"}, {"id": "two"}):
            with self.subTest(change=change):
                original = self.doc["segments"][0]
                self.doc["segments"][0] = {**original, **change}
                with self.assertRaises(ValueError):
                    self.build("bad")
                self.doc["segments"][0] = original
        self.doc["roles"]["b"]["provider"] = "unregistered"
        with self.assertRaisesRegex(ValueError, "unknown speech provider"):
            self.build("bad")
        launch.assert_not_called()
