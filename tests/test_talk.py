"""Offline presentation contract. No browser, network, or microphone required."""

import base64
import json
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from avs.talk import build

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/studio12/talk.json"


class TalkTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "talk.json"
        self.output = self.root / "take"
        self.doc = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.step = self.doc["chapters"][0]["steps"][0]

    def compile(self):
        self.source.write_text(json.dumps(self.doc), encoding="utf-8")
        receipt = build(self.source, self.output)
        page = Path(receipt["output"]).read_text(encoding="utf-8")
        data = json.loads(page.split('id="data">')[1].split("</script>")[0])
        return page, data

    def test_example_flow_and_no_overwrite(self):
        page, data = self.compile()
        self.assertEqual([p.name for p in self.output.iterdir()], ["index.html"])
        self.assertEqual([s["edge"] for s in data["steps"]], [1, 2, -2, -1, 1, -1])
        self.assertNotIn("https:", page)
        self.assertIn("default-src 'none'", page)
        self.doc["title"] = "新版"
        with self.assertRaises(FileExistsError):
            self.compile()
        self.assertEqual((self.output / "index.html").read_text(encoding="utf-8"), page)

    def test_quotes_are_data(self):
        probe = "</script><script>alert(1)</script>"
        self.step["quote"] = self.doc["article"][0] = probe
        page, data = self.compile()
        self.assertNotIn(probe, page)
        self.assertNotIn("innerHTML", page)
        self.assertEqual(data["article"][0], probe)
        self.assertEqual(data["steps"][0]["quote"], probe)

    def test_invalid_steps_leave_no_output(self):
        for key, value in (("quote", "不存在"), ("paragraph", 0), ("duration_ms", True),
                           ("edge", 3), ("id", "hit"), ("states", ["少一个", "节点"]),
                           ("audio", "../voice.wav"), ("audio", "https://x/test.wav"),
                           ("unknown", 1)):
            with self.subTest(key=key):
                original = self.step.copy()
                self.step[key] = value
                with self.assertRaises(ValueError):
                    self.compile()
                self.assertFalse(self.output.exists())
                self.step.clear()
                self.step.update(original)

    def test_embeds_only_local_pcm(self):
        self.step["audio"] = "sample.wav"
        sample = self.root / "sample.wav"
        with wave.open(str(sample), "wb") as dst:
            dst.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            dst.writeframes(bytes(1600))
        pcm = sample.read_bytes()
        sample.write_bytes(pcm[:-10])
        with self.assertRaises(ValueError):
            self.compile()
        sample.write_bytes(pcm + b"private notes")
        page, data = self.compile()
        self.assertNotIn("sample.wav", page)
        audio = data["steps"][0]["audio"]
        self.assertTrue(audio.startswith("data:audio/wav;base64,"))
        self.assertEqual(base64.b64decode(audio.split(",")[1]), pcm)

    def test_duplicate_fields(self):
        self.source.write_text('{"version":1,"version":2}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            build(self.source, self.output)
