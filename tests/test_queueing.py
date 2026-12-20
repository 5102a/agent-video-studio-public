import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from avs.queueing import JobQueue


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state"
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def execute(self, job):
        self.calls.append(job["request_id"])
        self.entered.set()
        if not self.release.wait(10):
            raise TimeoutError
        return {"state": "succeeded", "frames": 24}

    def start(self, execute=None):
        queue = JobQueue(self.root, execute or self.execute)
        self.addCleanup(queue.close)
        self.addCleanup(self.release.set)
        return queue

    def finished(self, queue, job):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            current = queue.job(job["id"])
            if current["finished_at"] is not None:
                return current
            time.sleep(0.01)
        self.fail("Worker did not finish")

    def test_concurrent_replays_single_owner_and_restart(self):
        queue = self.start()
        args = ("project", "build", "same")
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = list(pool.map(lambda _: queue.submit(*args), range(8)))
        self.assertEqual(len({job["id"] for job in jobs}), 1)
        self.assertTrue(self.entered.wait(5))
        with self.assertRaises(ValueError):
            JobQueue(self.root, self.execute)
        self.assertEqual(queue.submit(*args)["state"], "running")
        for project, action in (("other", "build"), ("project", "review")):
            with self.assertRaises(ValueError):
                queue.submit(project, action, "same")
        self.release.set()
        queue.close()
        with self.assertRaises(ValueError):
            queue.submit("project", "produce", "another")
        reopened = self.start()
        saved = reopened.submit(*args)
        self.assertEqual(saved["result"], {"state": "succeeded", "frames": 24})
        self.assertEqual(reopened.jobs(), [saved])
        self.assertEqual(self.calls, ["same"])

    @patch("avs.queueing.MAX_ACTIVE", 2)
    def test_capacity_cancellation_and_order(self):
        queue = self.start()
        first = queue.submit("demo", "produce", "first")
        self.assertTrue(self.entered.wait(5))
        second = queue.submit("demo", "review", "second")
        self.assertEqual(queue.submit("demo", "review", "second"), second)
        with self.assertRaises(ValueError):
            queue.submit("demo", "build", "third")
        with self.assertRaises(ValueError):
            queue.cancel(first["id"])
        cancelled = queue.cancel(second["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertIsNone(cancelled["started_at"])
        self.assertEqual(queue.cancel(second["id"]), cancelled)
        last = queue.submit("demo", "build", "third")
        self.assertEqual(queue.jobs()[:2], [last, cancelled])
        self.release.set()
        self.assertEqual(self.finished(queue, last)["state"], "succeeded")
        self.assertEqual(self.calls, ["first", "third"])

    def test_recovery_does_not_repeat_uncertain_delivery(self):
        queue = self.start()
        queue.close()
        # Seed the committed state left by a hard exit, without launching a subprocess.
        with closing(sqlite3.connect(self.root / "queue.sqlite3")) as db, db:
            db.executemany(
                "INSERT INTO jobs(id,project,action,request_id,state,created_at,started_at) "
                "VALUES (?,'demo','build',?,?,1,?)",
                [("a" * 32, "old", "running", 2), ("b" * 32, "next", "queued", None)],
            )
        self.release.set()
        reopened = self.start()
        saved = reopened.submit("demo", "build", "old")
        self.assertEqual(saved["state"], "interrupted")
        self.assertIsNotNone(saved["finished_at"])
        queued = reopened.job("b" * 32)
        self.assertEqual(self.finished(reopened, queued)["state"], "succeeded")
        self.assertEqual(self.calls, ["next"])

    def test_invalid_requests_and_redacted_failure(self):
        def execute(job):
            if job["action"] == "build":
                raise OSError("ffmpeg /private/footage")
            return {"state": "needs_review"}

        queue = self.start(execute)
        for bad in ("", "a" * 65, "../x", "x\n", "é", None):
            with self.assertRaises(ValueError):
                queue.submit(bad, "build", "id")
            with self.assertRaises(ValueError):
                queue.submit("demo", "build", bad)
        with self.assertRaises(ValueError):
            queue.submit("demo", "shell", "id")
        self.assertEqual(queue.jobs(), [])
        failed = self.finished(queue, queue.submit("demo", "build", "id"))
        self.assertEqual(failed["state"], "failed")
        self.assertTrue(failed["error"])
        self.assertNotIn("private", str(failed))
        self.assertNotIn("ffmpeg", str(failed))
        review = self.finished(queue, queue.submit("demo", "review", "check"))
        self.assertEqual(review["state"], "needs_review")
