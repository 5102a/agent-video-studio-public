"""Synthetic director integration, no media or network needed."""
import json
import tempfile
import unittest
from pathlib import Path

from avs.director import direct
from tools.shot_advisory import LEVELS, advise


class AdvisoryTests(unittest.TestCase):
    def save(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fmt = {"width": 640, "height": 360, "fps": 24, "frames": 24}
        beat = {"id": "hook", "intent": "secret intent", "tags": ["wheel"]}
        self.brief = self.save("brief.json", dict(version=1, title="test", beats=[beat], **fmt))
        self.clips = {name: dict(path=name + ".mp4", tags=["wheel"], description="secret",
                                 priority=3, **fmt) for name in ["wide", "close", "bait", "short"]}
        self.clips["bait"]["priority"] = 1
        self.clips["short"].update(priority=10, frames=1)
        self.data = {
            "brief": "brief.json", "catalog": "catalog.json", "board": "board.json",
            "shot": "hook", "approved": True, "intent": "Show acceleration",
            "descriptions": {"wide": "Street", "close": "Wheel starts turning"},
        }
        self.refresh()

    def refresh(self, decisions=None):
        self.catalog = self.save("catalog.json", {"version": 1, "components": self.clips})
        self.board = direct(self.brief, self.catalog, decisions=decisions)
        self.save("board.json", self.board)
        self.path = self.save("input.json", self.data)
        self.requests = advise(self.path)["requests"]

    def receipts(self, *scores):
        rows = []
        for request, score in zip(self.requests, scores, strict=True):
            result = {
                "model": "test", "levels": LEVELS, "score": score, "confidence": .9,
                "probabilities": dict(zip(LEVELS, [1 - score / 2, 0, score / 2])),
                "needs_review": False, "cost_usd": 0, "elapsed_ms": 1,
            }
            rows.append({"request": request, "reply": {"isError": False, "structuredContent": result}})
        return rows

    def replay(self, rows):
        result = advise(self.path, self.save("receipts.json", rows))
        self.assertEqual(result["requests"], [])
        return result["preferred"]

    def test_read_only_and_still_unresolved(self):
        self.assertEqual(len(self.requests), 2)
        for text in ("secret", "wide", "close", "bait", "short", ".mp4", "hook"):
            self.assertNotIn(text, json.dumps(self.requests))
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        self.assertEqual(self.replay(self.receipts(2, 0)[::-1]), ["close"])
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        board = direct(self.brief, self.catalog)
        self.assertEqual(board, self.board)
        self.assertEqual(board["unresolved"], ["hook"])
        self.assertIsNone(board["shots"][0]["selected"])

    def test_no_request(self):
        for changes in [{"approved": 1}, {"intent": "file.mp4"}, {"intent": "C:/video"},
                        {"descriptions": {"close": "only"}},
                        {"descriptions": {**self.data["descriptions"], "bait": "ideal"}}]:
            with self.subTest(changes=changes):
                self.assertFalse(advise(self.save("input.json", {**self.data, **changes}))["requests"])
        self.save("input.json", self.data)
        self.save("board.json", {**self.board, "fingerprint": "0" * 64})
        self.assertFalse(advise(self.path)["requests"])
        self.data["decisions"] = "choices.json"
        choices = {"hook": {"component": "close", "reason": "clarity"}}
        self.refresh(self.save("choices.json", {"fingerprint": self.board["fingerprint"], "choices": choices}))
        self.assertFalse(self.requests)
        del self.data["decisions"]
        self.clips["wide"]["priority"] = 5
        self.refresh()
        self.assertFalse(self.requests)

    def test_no_signal_or_over_budget(self):
        for value in ("Street", " STRE_et! ", "!!!"):
            self.data["descriptions"]["close"] = value
            self.refresh()
            self.assertFalse(self.requests)
        self.data["descriptions"]["close"] = "Wheel starts turning"
        for index in range(7):
            key = f"extra{index}"
            self.clips[key] = dict(self.clips["wide"], path=key + ".mp4")
            self.data["descriptions"][key] = f"Alternate {index}"
            self.refresh()
            self.assertEqual(len(self.requests), index + 3 if index < 6 else 0)

    def test_invalid_batch(self):
        for change in [{"confidence": .79}, {"needs_review": True}, {"model": "other"},
                       {"cost_usd": None}, {"score": True}, {"score": 1}, {"levels": []}]:
            rows = self.receipts(2, 0)
            rows[0]["reply"]["structuredContent"].update(change)
            with self.subTest(change=change):
                self.assertFalse(self.replay(rows))
        rows = self.receipts(2, 0)
        self.assertFalse(self.replay(rows[:1]))
        self.assertFalse(self.replay([rows[0]] * 2))
        self.data["descriptions"]["wide"] = "New summary"
        self.refresh()
        self.assertFalse(self.replay([rows[0], self.receipts(2, 0)[1]]))

    def test_boundary(self):
        for scores in [(2, 2), (1.9, 1.5), (.9, 0)]:
            self.assertFalse(self.replay(self.receipts(*scores)))
        self.clips["bait"]["priority"] = 3
        self.data["descriptions"]["bait"] = "Unrelated"
        self.refresh()
        self.assertEqual(self.replay(self.receipts(0, 2, 2)), ["close", "wide"])
        self.assertFalse(self.replay(self.receipts(2, 2, 2)))
