import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from avs import media
from avs.editorial import editorial


def opinion(request, verdict):
    return {"fingerprint": request["fingerprint"], "reviews": {
        request["sha256"]: {"verdict": verdict, "shots": ["intro"] if verdict == "replace" else [],
                            "reason": "check the opening color"}}}


class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.brief = self.root / "brief.json"
        self.catalog = self.root / "catalog.json"
        self.brief.write_text(json.dumps({
            "version": 1, "title": "Colors", "width": 64, "height": 64, "fps": 12, "frames": 12,
            "beats": [{"id": "intro", "intent": "show blue", "tags": ["start"]}],
        }), encoding="utf-8")
        self.clips = {}
        for priority, name in enumerate(("blue", "red")):
            media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                       f"color=c={name}:s=64x64:r=12", "-frames:v", "12", "-c:v", "libx264",
                       self.root / f"{name}.mp4")
            self.clips[name] = {"path": f"{name}.mp4", "description": name, "priority": priority,
                                "tags": ["start"], "frames": 12, "fps": 12,
                                "width": 64, "height": 64}

    def run_edit(self, name, **options):
        self.catalog.write_text(json.dumps({"version": 1, "components": self.clips}),
                                encoding="utf-8")
        result = editorial(self.brief, self.catalog, self.root / name, cache=self.root / "cache",
                           **options)
        self.assertEqual(json.loads((self.root / name / "editorial.json").read_bytes()), result)
        return result

    def test_replace_then_bound_pass(self):
        requests = []

        def reviewer(request):
            self.assertTrue(Path(request["movie"]).is_file())
            self.assertTrue(Path(request["sheet"]).is_file())
            self.assertEqual(request["shots"][0]["intent"], "show blue")
            self.assertNotIn("candidates", request["shots"][0])
            requests.append(request)
            return opinion(request, "replace" if len(requests) == 1 else "pass")

        result = self.run_edit("change", reviewer=reviewer)
        self.assertEqual(result["verdict"], "pass")
        first, second = requests
        self.assertNotEqual(first["sha256"], second["sha256"])
        self.assertEqual(second["sha256"], result["sha256"])
        self.assertEqual([r["choices"]["intro"] for r in result["rounds"]], ["red", "blue"])
        self.assertEqual([r["critique"]["verdict"] for r in result["rounds"]], ["replace", "pass"])
        with self.assertRaises(FileExistsError):
            self.run_edit("change")

    def test_review_reused_only_for_unchanged_media(self):
        from avs.inspect_take import _inspect

        with patch("avs.inspect_take.review", side_effect=AssertionError("repeat review")):
            pending = self.run_edit("once")
        self.assertEqual(pending["reason"], "creative_review_required")

        for kind in ("video", "source", "project"):
            def replace(project, movie, *args, kind=kind, **kwargs):
                if kind == "project":
                    doc = json.loads(project.read_bytes())
                    doc["shots"][0]["id"] = "replacement"
                    project.write_text(json.dumps(doc), encoding="utf-8")
                else:
                    path = movie if kind == "video" else project.parent / "media" / "clip0.mp4"
                    path.write_bytes(b"changed")
                return _inspect(project, movie, *args, **kwargs)

            with patch("avs.editorial._inspect", side_effect=replace):
                result = self.run_edit(kind)
            self.assertEqual(result["reason"], "inspection_failed")
            self.assertFalse((self.root / kind / "round-01" / "evidence").exists())

    def test_offline_critique_only_applies_once(self):
        result = self.run_edit("pending")
        self.assertEqual(result["verdict"], "hold")
        path = self.root / "pending" / result["rounds"][0]["request"]
        request = json.loads(path.read_bytes())
        review = self.root / "opinion.json"
        review.write_text(json.dumps(opinion(request, "replace")), encoding="utf-8")
        changed = self.run_edit("changed", critique=review)
        self.assertEqual(changed["reason"], "creative_review_required")
        self.assertEqual(len(changed["rounds"]), 2)
        self.assertIsNone(changed["rounds"][1]["critique"])
        limited = self.run_edit("limited", critique=review, repairs=0)
        self.assertEqual(limited["reason"], "repair_limit")
        self.assertEqual(len(limited["rounds"]), 1)

    def test_no_replay_no_inferred_approval(self):
        def broken(request):
            raise RuntimeError("review offline")

        for name, reviewer in [
            ("stale", lambda r: {**opinion(r, "pass"), "fingerprint": "0"*64}),
            ("wrong", lambda r: opinion({**r, "sha256": "0"*64}, "pass")),
            ("broken", broken),
        ]:
            result = self.run_edit(name, reviewer=reviewer)
            self.assertEqual(result["reason"], "review_failed")
            self.assertEqual(result["verdict"], "hold")
        self.clips["blue"]["path"] = "red.mp4"
        repeated = self.run_edit("same", reviewer=lambda r: opinion(r, "replace"))
        self.assertEqual(repeated["reason"], "repeated_take")
        self.assertEqual(repeated["verdict"], "hold")
