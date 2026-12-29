import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from avs import render
from avs.register import register
from avs.workspace import Workspace


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = root / "studio"
        self.project = root / "project.json"
        self.save(1)

    def save(self, frames):
        self.project.write_text(json.dumps({
            "version": 1, "width": 160, "height": 90, "fps": 24,
            "shots": [{"id": "a", "color": "#0088ff", "frames": frames}],
        }), encoding="utf-8")

    def test_oversize_catalog_preserves_old_registration_and_allows_retry(self):
        register(self.workspace, self.project, key="a", title="A", category="test")
        index = self.workspace / "studio.json"
        original = index.read_bytes()
        with self.assertRaisesRegex(ValueError, "exceeds 1 MiB"):
            register(self.workspace, self.project, key="b", title="片" * 350000, category="test")
        self.assertEqual(index.read_bytes(), original)
        self.assertFalse((self.workspace / "project-b").exists())
        register(self.workspace, self.project, key="b", title="B", category="test")

    def test_default_poster_for_short_previews(self):
        for frames in (1, 2):
            with self.subTest(frames=frames):
                self.save(frames)
                movie = self.project.with_name(f"take-{frames}.mp4")
                render(self.project, movie)
                row = register(self.workspace, self.project, key=f"take-{frames}",
                               title="Short", category="test", preview=movie)
                self.assertGreater((self.workspace / row["poster"]).stat().st_size, 0)

    def test_dense_stills_match_seeks_in_percent_path(self):
        from avs import media
        from avs.register import _stills

        folder = self.project.parent / "100% ready"
        folder.mkdir()
        movie = folder / "test.mp4"
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "testsrc2=s=160x90:r=24:d=1", "-c:v", "libx264", movie)
        shots = [{"start": i, "end": i + 4} for i in range(0, 24, 4)]
        with patch("avs.register._run", wraps=media._run) as tool:
            paths = _stills(movie, {"shots": shots, "frames": 24, "fps": 24})
            self.assertEqual(tool.call_count, 1)
        for i, path in enumerate(paths):
            ref = self.project.parent / f"ref-{i}.jpg"
            media._run("ffmpeg", "-nostdin", "-n", "-ss", str((4*i+1)/24), "-i", movie,
                       "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "3", ref)
            self.assertEqual(path.read_bytes(), ref.read_bytes())

    def test_off_grid_timestamps_fall_back_to_seeks(self):
        from avs import media
        from avs.register import _stills

        movie = self.project.parent / "irregular.mp4"
        media._run("ffmpeg", "-nostdin", "-n", "-f", "lavfi", "-i",
                   "testsrc2=s=160x90:r=24:d=1", "-vf", "setpts=PTS+gte(N\\,4)",
                   "-fps_mode", "passthrough", "-c:v", "libx264", movie)
        shots = [{"start": i, "end": i + 6} for i in range(0, 24, 6)]
        with patch("avs.register._run", wraps=media._run) as tool:
            _stills(movie, {"shots": shots, "frames": 24, "fps": 24})
            self.assertEqual(sum("-ss" in c.args for c in tool.call_args_list), 4)

    def test_failed_or_incomplete_batch_falls_back_to_seeks(self):
        from avs.register import _stills

        shots = [{"start": i, "end": i+1} for i in range(4)]
        for error in (None, ValueError("unsupported select")):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as folder:
                def extract(*args, error=error):
                    if "-ss" in args:
                        args[-1].write_bytes(b"seek")
                    elif error:
                        raise error
                    else:
                        (args[-1].parent / "still-0.jpg").write_bytes(b"incomplete")

                with patch("avs.register._run", side_effect=extract):
                    paths = _stills(Path(folder) / "a.mp4", {"shots": shots, "frames": 4, "fps": 24})
                self.assertEqual([p.read_bytes() for p in paths], [b"seek"] * 4)

    def test_review_cannot_sign_a_replaced_preview(self):
        movie = self.project.with_name("clip.mp4")
        render(self.project, movie)
        row = register(self.workspace, self.project, key="a", title="A", category="test",
                       preview=movie)
        workspace = Workspace(self.workspace)
        self.addCleanup(workspace.queue.close)
        job = {"project": "a", "action": "review", "id": "a" * 32,
               "revision": workspace.items["a"]["revisions"]["review"]}

        def completed_review(project, preview):
            self.assertEqual(preview, (self.workspace / row["preview"]).resolve())
            preview.write_bytes(b"replacement")
            return {"frames": 1, "findings": []}

        with (
            patch("avs.workspace.review", side_effect=completed_review),
            self.assertRaisesRegex(ValueError, "changed during review"),
        ):
            workspace._execute(job)

    def test_editor_versions_survive_unrelated_jobs_and_reviews(self):
        for key in ("a", "b"):
            register(self.workspace, self.project, key=key, title=key, category="test")
        workspace = Workspace(self.workspace)
        workspace.queue.close()
        job_id = "a" * 32
        result = {"media": f"/exports/{job_id}.mp4", "sha256": "0" * 64}
        with closing(sqlite3.connect(workspace.state / "queue.sqlite3")) as db, db:
            insert = ("INSERT INTO jobs(id,project,action,request_id,state,created_at,result) "
                      "VALUES (?,?,?,?,?,1,?)")
            db.execute(insert, (job_id, "a", "build", "old", "succeeded", json.dumps(result)))
            batches = [
                ("b", "build", "succeeded"), ("a", "review", "succeeded"), ("a", "build", "failed"),
            ]
            for batch, (project, action, state) in enumerate(batches):
                for i in range(100):
                    key = f"{batch * 100 + i:032x}"
                    payload = json.dumps(result) if project == "b" else None
                    db.execute(insert, (key, project, action, key, state, payload))
        reopened = Workspace(self.workspace)
        self.addCleanup(reopened.queue.close)
        recent = reopened.queue.jobs()
        self.assertEqual(len(recent), 100)
        self.assertTrue(all(job["state"] == "failed" for job in recent))
        self.assertEqual(reopened.editor("a")["versions"], [{"id": job_id, **result}])
