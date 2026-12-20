import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from avs import render
from avs.stage import current, select


class StageTests(unittest.TestCase):
    def test_case_sensitive_selections_and_legacy_markers(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        state = root / ".avs-studio"
        state.mkdir()
        project = root / "project.json"
        project.write_text(json.dumps({
            "version": 1, "width": 32, "height": 32, "fps": 24,
            "shots": [{"id": "a", "color": "#0088ff", "frames": 6}],
        }), encoding="utf-8")
        render(project, root / "preview.mp4")
        digest = hashlib.sha256(b"Film").hexdigest()
        rows = [{"id": key, "project": "project.json", "preview": "preview.mp4",
                 "title": key, "category": "test"} for key in ("Film", "film", digest)]
        (root / "studio.json").write_text(json.dumps({"version": 1, "projects": rows}))
        for key in ("Film", digest):
            (state / f"stage-{key}.json").write_text(json.dumps({"take": "film", "label": "old"}))
        self.assertEqual(current(state, "Film"), ("film", "old"))
        self.assertEqual(current(state, "film"), ("film", "当前工程"))
        select(root, "Film", "Film", "first")
        select(root, "film", "film", "second")
        with self.assertRaisesRegex(ValueError, "exceeds 1 MiB"):
            select(root, "Film", "film", "片" * 180_000)
        self.assertEqual(current(state, "Film"), ("Film", "first"))
        self.assertEqual(current(state, "film"), ("film", "second"))
        self.assertEqual(current(state, digest), ("film", "old"))
