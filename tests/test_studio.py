import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from avs import StudioClient, render
from avs.register import register
from avs.stage import select
from avs.studio import create_server


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "workspace"
        (self.root / "demo").mkdir(parents=True)
        self.project = self.root / "demo" / "project.json"
        self.project.write_text(json.dumps({
            "version": 1, "width": 160, "height": 90, "fps": 24,
            "shots": [{"id": "a", "color": "#0088ff", "frames": 6}],
        }), encoding="utf-8")
        self.entry = {
            "id": "test", "title": "片名", "category": "测试", "project": "demo/project.json",
        }

    def start(self, *entries):
        (self.root / "studio.json").write_text(
            json.dumps({"version": 1, "projects": entries}, ensure_ascii=False), encoding="utf-8"
        )
        server = create_server(self.root, port=0)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.server = server
        return StudioClient(port=self.port)

    def request(self, method, path, headers=None, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None, headers or {})
            with conn.getresponse() as response:
                return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_conditional_reads_keep_manifest_and_job_changes_visible(self):
        client = self.start(self.entry)
        validators = {}
        for path in ("/api/jobs", "/api/projects", "/api/edit/test"):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200)
            validators[path] = {"If-None-Match": headers["ETag"]}
            status, headers, data = self.request("GET", path, validators[path])
            self.assertEqual((status, data), (304, b""))
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(self.request("GET", path)[2], body)
        client.submit("test", "build", "conditional")
        for path in ("/api/jobs", "/api/edit/test"):
            self.assertEqual(self.request("GET", path, validators[path])[0], 200)
        path = "/api/projects"
        manifest = self.root / "studio.json"
        entries = [self.entry, dict(self.entry, id="second")]
        manifest.write_text(json.dumps({"version": 1, "projects": entries}), encoding="utf-8")
        self.assertEqual(self.request("GET", path, validators[path])[0], 200)
        entries[0] = dict(self.entry, title="changed")
        manifest.write_text(json.dumps({"version": 1, "projects": entries}), encoding="utf-8")
        self.assertEqual(self.request("GET", path, validators[path])[0], 400)

    def test_concurrent_snapshot_has_no_stale_tag(self):
        self.start(self.entry)
        with patch.object(self.server.workspace.queue, "revision", side_effect=[(1, 0), (2, 0)]):
            status, headers, body = self.request("GET", "/api/jobs")
        self.assertEqual((status, json.loads(body)), (200, []))
        self.assertIsNone(headers.get("ETag"))

    def test_build_replay_and_seek(self):
        client = self.start(self.entry, dict(self.entry, id="other", title="另一部"))
        self.assertEqual({p["id"]: p["title"] for p in client.projects()},
                         {"test": "片名", "other": "另一部"})
        args = ("test", "build", "take-1")
        job_id = client.submit(*args)["id"]
        self.assertRegex(job_id, r"^[0-9a-f]{32}$")
        self.assertEqual(client.submit(*args)["id"], job_id)
        with self.assertRaises((ValueError, OSError)):
            client.submit("other", "build", "take-1")

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = client.job(job_id)
            if job["state"] not in ("queued", "running"):
                break
            time.sleep(0.05)
        else:
            self.fail("Build did not finish within 30 seconds")
        self.assertEqual(job["state"], "succeeded", job)
        self.assertEqual(client.submit(*args)["id"], job_id)
        self.assertEqual([item["id"] for item in client.jobs()], [job_id])
        with self.assertRaises((ValueError, OSError)):
            client.cancel(job_id)

        media = job["result"]["media"]
        self.assertTrue(media.startswith("/"))
        status, _, video = self.request("GET", media)
        self.assertEqual(status, 200)
        self.assertEqual(video[4:8], b"ftyp")
        status, headers, data = self.request("GET", media, {"Range": "bytes=4-15"})
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], f"bytes 4-15/{len(video)}")
        self.assertEqual(data, video[4:16])

    def test_external_link_can_only_open_the_landing_page(self):
        self.start(self.entry)
        link = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Site": "cross-site"}
        self.assertEqual(self.request("GET", "/", link)[0], 200)
        for path in ("/api/projects", "/api/jobs", "/app.js"):
            self.assertEqual(self.request("GET", path, link)[0], 403)
        for header in ({"Host": "invalid.local"}, {"Origin": "https://example.com"},
                       {"Sec-Fetch-Dest": "iframe"}, {"Sec-Fetch-Mode": "cors"}):
            self.assertEqual(self.request("GET", "/", link | header)[0], 403)

    def test_default_http_port_allows_only_equivalent_loopback_authorities(self):
        self.start(self.entry)
        headers = {"Host": "127.0.0.1", "Origin": "http://127.0.0.1"}
        self.assertEqual(self.request("GET", "/api/projects", headers)[0], 403)
        # Keep using the ephemeral listener and simulate its public authority.
        with patch.object(self.server, "server_port", 80):
            for host in ("127.0.0.1", "127.0.0.1:80"):
                for origin in ("http://127.0.0.1", "http://127.0.0.1:80"):
                    sent = {"Host": host, "Origin": origin}
                    self.assertEqual(self.request("GET", "/api/projects", sent)[0], 200)
            for invalid in ({"Host": "127.0.0.1:81"}, {"Origin": "http://127.0.0.1:81"},
                            {"Host": "localhost"}, {"Origin": "https://127.0.0.1"}):
                self.assertEqual(self.request("GET", "/", headers | invalid)[0], 403)

    def test_rejected_requests_leave_queue_empty(self):
        client = self.start(self.entry)
        headers = {"X-AVS-Client": "studio", "Content-Type": "application/json"}
        body = {"project": "test", "action": "build", "request_id": "first"}
        for sent, payload in [
            ({"Content-Type": "application/json"}, body),
            ({**headers, "Content-Type": "text/plain"}, body),
            ({**headers, "Host": "untrusted.invalid"}, body),
            ({**headers, "Origin": "https://untrusted.invalid"}, body),
            (headers, dict(body, output="../outside.mp4")),
            (headers, dict(body, project="missing")),
            (headers, dict(body, project="../demo")),
            (headers, dict(body, action="review")),
            (headers, dict(body, action="produce")),
        ]:
            with self.subTest(headers=sent, body=payload):
                status, _, _ = self.request("POST", "/api/jobs", sent, payload)
                self.assertTrue(400 <= status < 500, status)
        self.assertEqual(client.jobs(), [])

    def test_import_preview_and_reject_duplicate_without_replacement(self):
        dest = self.root.parent / "registered"
        movie = self.root.parent / "first.mp4"
        render(self.project, movie)
        args = {"key": "cut", "title": "剪辑", "category": "测试", "preview": movie}
        row = register(dest, self.project, **args)
        manifest = (dest / "studio.json").read_bytes()
        with self.assertRaises(ValueError):
            register(dest, self.project, **args)
        self.assertEqual((dest / "studio.json").read_bytes(), manifest)
        self.assertEqual(movie.read_bytes(), (dest / row["preview"]).read_bytes())
        self.assertTrue((dest / row["stills"]["a"]).is_file())
        self.root = dest
        client = self.start(row)
        job = client.submit("cut", "review", "check")
        self.assertEqual(client.wait(job["id"], timeout=20)["state"], "succeeded")

    def test_manifest_write_failure_allows_retry(self):
        client = self.start(self.entry)
        args = {"key": "retry", "title": "待入库", "category": "测试"}
        with (patch("avs.register.os.replace", side_effect=PermissionError("busy")),
              self.assertRaises(PermissionError)):
            register(self.root, self.project, **args)
        self.assertFalse((self.root / "project-retry").exists())
        self.assertEqual([p["id"] for p in client.projects()], ["test"])
        register(self.root, self.project, **args)
        self.assertEqual([p["id"] for p in client.projects()], ["test", "retry"])

    def test_registered_cut_appears_live_and_retains_current_revision(self):
        client = self.start(self.entry)
        original = json.loads(self.request("GET", "/api/edit/test")[2])
        movie = self.root.parent / "second.mp4"
        render(self.project, movie)
        args = {"key": "second", "title": "第二版", "category": "音乐 MV", "preview": movie}
        for index in (-1, 6, True, 2.5):
            with self.subTest(frame=index), self.assertRaises(ValueError):
                register(self.root, self.project, **args, poster_frame=index)
        with self.assertRaises(ValueError):
            register(self.root, self.project, **{**args, "preview": None}, poster_frame=0)
        self.assertEqual(len(client.projects()), 1)
        register(self.root, self.project, **args, poster_frame=0)
        projects = client.projects()
        self.assertEqual([p["id"] for p in projects], ["test", "second"])
        self.assertEqual(projects, client.projects())
        self.assertEqual(self.request("GET", projects[1]["poster"])[0], 200)
        self.assertEqual(self.request("GET", projects[1]["preview"])[2], movie.read_bytes())
        self.assertEqual(json.loads(self.request("GET", "/api/edit/test")[2]), original)
        register(self.root, self.project, **{**args, "key": "third"}, poster_frame=5)
        # A direct editor link can arrive before the next library poll.
        self.assertEqual(json.loads(self.request("GET", "/api/edit/third")[2])["id"], "third")
        self.assertEqual(len(client.projects()), 3)
        self.assertEqual(client.jobs(), [])

    def test_catalog_refresh_is_atomic_and_append_only(self):
        client = self.start(self.entry)
        old = client.projects()
        catalog = self.root / "studio.json"

        def write(*rows):
            catalog.write_text(json.dumps({"version": 1, "projects": rows}), encoding="utf-8")

        image = self.root / "demo" / "poster.jpg"
        image.write_bytes(b"poster")
        second = dict(self.entry, id="second", poster="demo/poster.jpg")
        for rows in [(self.entry, second, second), (self.entry, second, dict(self.entry, id="bad",
                     project="../outside.json")), (dict(self.entry, title="replaced"), second)]:
            write(*rows)
            with self.assertRaises(ValueError):
                client.projects()
            self.assertEqual(self.request("GET", "/media/second/poster.jpg")[0], 404)
            self.assertEqual(self.request("GET", "/api/edit/test")[0], 200)
        write(self.entry, second)
        self.assertEqual(client.projects()[0], old[0])
        self.assertEqual(self.request("GET", "/media/second/poster.jpg")[2], b"poster")

    def test_restored_task_rejects_a_changed_project(self):
        # Recreate an unclaimed job from an earlier service instance.
        (self.root / "studio.json").write_text(
            json.dumps({"version": 1, "projects": [self.entry]}), encoding="utf-8"
        )
        with create_server(self.root, port=0) as server:
            revision = server.workspace.items["test"]["revisions"]["build"]
        key = "d" * 32
        with closing(sqlite3.connect(self.root / ".avs-studio" / "queue.sqlite3")) as db, db:
            db.execute(
                "INSERT INTO jobs(id,project,action,request_id,state,created_at,revision) "
                "VALUES (?,'test','build','old','queued',1,?)", (key, revision)
            )
        self.project.write_bytes(self.project.read_bytes().replace(b"0088ff", b"ffaabb"))
        client = self.start(self.entry)
        self.assertEqual(client.wait(key, timeout=10)["state"], "failed")
        self.assertFalse((self.root / ".avs-studio" / "exports" / key).exists())
        self.assertEqual(client.submit("test", "build", "old")["id"], key)

    def test_edit_snapshot_reload_and_idempotent_trim(self):
        movie = self.root / "demo" / "first.mp4"
        render(self.project, movie)
        entry = {**self.entry, "preview": "demo/first.mp4"}
        client = self.start(entry)
        status, _, payload = self.request("GET", "/api/edit/test")
        self.assertEqual(status, 200)
        snapshot = json.loads(payload)
        headers = {"X-AVS-Client": "studio", "Content-Type": "application/json"}
        edit = {"revision": snapshot["revision"], "start": 1, "end": 5, "gains": {},
                "request_id": "local-edit"}
        for change in ({"revision": "old"}, {"start": True}, {"end": 7},
                       {"gains": {"voice": 0}}, {"output": "../bad"}):
            self.assertEqual(self.request("POST", "/api/edit/test", headers, edit | change)[0], 400)
        self.assertEqual(client.jobs(), [])
        status, _, response = self.request("POST", "/api/edit/test", headers, edit)
        self.assertEqual(status, 202)
        job = client.wait(json.loads(response)["id"], timeout=20)
        self.assertEqual(job["result"]["frames"], 4)
        self.assertEqual(self.request("POST", "/api/edit/test", headers, edit)[0], 202)
        self.assertEqual(len(client.jobs()), 1)
        self.assertEqual(self.request("POST", "/api/edit/test", headers, edit | {"end": 6})[0], 400)
        register(self.root, self.project, key="new-take", title="下一版", category="练习", preview=movie)
        select(self.root, "test", "new-take", "已复查")
        latest = json.loads(self.request("GET", "/api/edit/test")[2])
        self.assertEqual(latest["id"], "new-take")
        self.assertEqual(latest["stage"], "已复查")
        self.assertNotEqual(latest["revision"], snapshot["revision"])
        self.assertEqual(self.request("POST", "/api/edit/test", headers, edit)[0], 400)

    def test_project_must_stay_inside_workspace(self):
        outside = self.root.parent / "outside.json"
        outside.write_bytes(self.project.read_bytes())
        with self.assertRaises((ValueError, OSError)):
            self.start(dict(self.entry, project="../outside.json")).projects()
