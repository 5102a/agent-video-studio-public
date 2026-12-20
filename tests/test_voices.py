import io
import json
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from avs import voices
from avs._voice_design import design
from avs.cache import file_hash
from avs.narrate import _parse


class VoiceExampleTests(unittest.TestCase):
    def test_host_examples_use_new_voice_and_keep_the_comparison_text_equal(self):
        root = Path(__file__).resolve().parents[1] / "examples" / "voices"
        first = voices._actors(root / "directions.json", recorded=False)
        extra = voices._actors(root / "host-direction.json", recorded=False)
        self.assertTrue(first.keys().isdisjoint(extra))
        trial, _ = _parse(root / "host.json", {"cast"})
        comparison, _ = _parse(root / "host-comparison.json", {"cast"})

        def lines(script):
            return [(script["roles"][s["role"]]["voice"], s["text"]) for s in script["segments"]]

        self.assertEqual({actor for actor, _ in lines(trial)}, set(extra))
        self.assertTrue(all(text != extra[actor]["script"] for actor, text in lines(trial)))
        speakers = [actor for actor, _ in lines(comparison)]
        self.assertEqual(len(speakers), len(set(speakers)))
        self.assertTrue(set(speakers) <= first.keys() | extra.keys())
        self.assertTrue(set(speakers) & first.keys())
        self.assertTrue(set(speakers) & extra.keys())
        self.assertEqual(len({text for _, text in lines(comparison)}), 1)


def write_pcm(path, sample=200, hz=24000, duration_ms=2500):
    with wave.open(str(path), "wb") as sound:
        sound.setparams((1, 2, hz, 0, "NONE", "not compressed"))
        sound.writeframes(sample.to_bytes(2, "little", signed=True) * (hz * duration_ms // 1000))


class Engine:
    fingerprint = "local-engine-v1"

    def __init__(self):
        self.calls = []

    def write(self, text, path, rate, take, dest):
        self.calls.append((text, path.name, rate, take))
        write_pcm(dest, hz=48000, duration_ms=100)


class VoiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.bank = self.root / "test actors"
        self.bank.mkdir()
        self.engine = Engine()
        self.actors = []
        for n, key in enumerate(("guide", "guest")):
            ref = self.bank / (key + ".wav")
            write_pcm(ref, n + 25)
            profile = {"category": "person", "name": key, "appearance_brief": "一位成年教师",
                       "voice": {"timbre": "温和", "range": "中音", "style_tags": ["口语", "轻快"]}}
            self.actors.append({"id": key, "profile": profile, "scene": "讲解", "note": "笑着回答",
                                "script": "来看这一步。", "seed": 17, "sha256": file_hash(ref)})
        self.save()
        self.speech = {"version": 1, "duration_ms": 800,
                       "roles": {"a": {"provider": "cast", "voice": "guide"}},
                       "segments": [{"id": "line", "role": "a", "text": "准备好了吗？",
                                     "start_ms": 50}]}

    def save(self):
        spec = {"version": 1, "source": "qwen3-tts-voice-design", "actors": self.actors}
        (self.bank / "cast.json").write_text(json.dumps(spec), encoding="utf-8")

    def build(self, name, take=1):
        script = self.root / "台词.json"
        script.write_text(json.dumps(self.speech), encoding="utf-8")
        return voices.record(script, self.root / name, self.root / "cache", bank=self.bank,
                             engine=self.engine, take=take)["segments"]

    def test_profile_and_offline_listing(self):
        with patch.object(sys, "argv", ["voices", "list", str(self.bank)]), \
                patch("avs.voices.launch") as launch, redirect_stdout(io.StringIO()) as out:
            voices.main()
        launch.assert_not_called()
        self.assertEqual(json.loads(out.getvalue())[1]["voice"], "guest")
        self.assertTrue(out.getvalue().isascii())
        direction = voices.instruction(self.actors[0]["profile"])
        self.assertIn("音域：中音。声音风格：口语、轻快。", direction)

    def test_design_single_voice_with_frozen_reference(self):
        draft = self.root / "directions.json"
        actors = [{k: v for k, v in row.items() if k != "sha256"} for row in self.actors]
        draft.write_text(json.dumps({"version": 1, "source": "qwen3-tts-voice-design",
                                     "actors": actors}), encoding="utf-8")

        def generate(model, rows, stage):
            self.assertEqual(rows, actors[1:])
            write_pcm(stage / "guest.wav")
            return {"model": "test"}

        target = self.root / "new"
        design(None, draft, target, only="guest", generate=generate)
        self.assertEqual(list(voices.load_bank(target)), ["guest"])
        info = json.loads((target / "design.json").read_text("utf-8"))
        self.assertIn("普通话", info["directions"]["guest"])
        with self.assertRaises(FileExistsError):
            design(None, draft, target, generate=generate)
        with self.assertRaisesRegex(ValueError, "unknown actor"):
            design(None, draft, self.root / "other", only="absent", generate=generate)

    def test_design_rejects_embedded_reference_and_partial_bank(self):
        draft = self.root / "directions.json"
        target = self.root / "partial"
        row = {k: v for k, v in self.actors[0].items() if k != "sha256"}
        spec = {"version": 1, "source": "qwen3-tts-voice-design", "actors": [row]}

        def incomplete(model, rows, stage):
            write_pcm(stage / "guide.wav", duration_ms=300)
            return {}

        draft.write_text(json.dumps(spec), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "2..15 seconds"):
            design(None, draft, target, generate=incomplete)
        self.assertFalse(target.exists())
        row["reference"] = "third-party.wav"
        draft.write_text(json.dumps(spec), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid fields"):
            design(None, draft, target, generate=incomplete)
        self.assertFalse(target.exists())

    def test_cache_tracks_only_this_voice_and_its_generation(self):
        first = self.build("one")[0]
        self.assertEqual(self.engine.calls, [("准备好了吗？", "guide.wav", 0, 1)])
        self.assertEqual(first["end_sample"], 7200)
        self.speech["roles"]["b"] = {"provider": "cast", "voice": "guest", "rate": 1}
        self.speech["segments"].append({"id": "reply", "role": "b", "text": "好了。", "start_ms": 350})
        pair = self.build("two")
        self.assertEqual([s["state"] for s in pair], ["hit", "built"])
        self.assertEqual(pair[0]["key"], first["key"])
        self.assertEqual(self.engine.calls[-1], ("好了。", "guest.wav", 1, 1))
        ref = self.bank / "guest.wav"
        write_pcm(ref, 1312)
        self.actors[1]["sha256"] = file_hash(ref)
        self.save()
        self.assertEqual([s["state"] for s in self.build("three")], ["hit", "built"])
        self.assertEqual([s["state"] for s in self.build("four", 2)], ["built", "built"])
        self.engine.fingerprint = "new-engine"
        self.assertNotEqual(first["key"], self.build("five")[0]["key"])

    def test_no_fallback_for_unknown_voice_or_damaged_bank(self):
        self.speech["roles"]["a"]["voice"] = "somebody"
        with self.assertRaisesRegex(ValueError, "choose"):
            self.build("missing")
        self.speech["roles"]["a"]["voice"] = "guide"
        write_pcm(self.bank / "guide.wav", 800)
        with self.assertRaisesRegex(ValueError, "digest"):
            self.build("changed")
        self.assertEqual(self.engine.calls, [])
        self.assertFalse((self.root / "changed").exists())

    def test_invalid_profile_path_and_seed(self):
        old = self.actors[1]
        for delta in ({"id": "../a"}, {"id": "GUIDE"}, {"seed": True}, {"path": "x.wav"},
                      {"command": "run"}, {"profile": {**old["profile"], "category": "scene"}},
                      {"profile": {**old["profile"], "voice": {"style_tags": []}}}):
            with self.subTest(delta=delta):
                self.actors[1] = {**old, **delta}
                self.save()
                with self.assertRaises(ValueError):
                    voices.load_bank(self.bank)

    def test_rejects_wrong_rate_and_redirect(self):
        path = self.bank / "guest.wav"
        write_pcm(path, hz=16000)
        self.actors[1]["sha256"] = file_hash(path)
        self.save()
        with self.assertRaisesRegex(ValueError, "24 kHz"):
            voices.load_bank(self.bank)
        resolve = Path.resolve

        def redirect(p, *args, **kwargs):
            if p == path:
                return self.root / "external.wav"
            return resolve(p, *args, **kwargs)

        with (patch.object(Path, "resolve", redirect),
              self.assertRaisesRegex(ValueError, "unredirected")):
            voices.load_bank(self.bank)

    def test_failure_mid_line_preserves_prior_take(self):
        self.build("good")
        prior = self.root / "good/narration.wav"
        digest = file_hash(prior)

        def interrupt(text, path, rate, take, dest):
            write_pcm(dest, hz=48000, duration_ms=100)
            write_pcm(path, 999)

        self.engine.write = interrupt
        with self.assertRaisesRegex(ValueError, "digest"):
            self.build("partial", 2)
        self.assertFalse((self.root / "partial").exists())
        self.assertEqual(file_hash(prior), digest)

    def test_script_change_during_engine_fingerprint_aborts_before_synthesis(self):
        script = self.root / "speech.json"
        script.write_text(json.dumps(self.speech), encoding="utf-8")

        class ChangingEngine(Engine):
            @property
            def fingerprint(self):
                changed = json.loads(script.read_text("utf-8"))
                changed["segments"][0]["text"] = "换稿了。"
                script.write_text(json.dumps(changed), encoding="utf-8")
                return "changed"

        engine = ChangingEngine()
        with self.assertRaisesRegex(ValueError, "script changed"):
            voices.record(script, self.root / "take", self.root / "cache", bank=self.bank,
                          engine=engine)
        self.assertFalse((self.root / "take").exists())
        self.assertFalse(engine.calls)
