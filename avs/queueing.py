"""Persistent FIFO for a single local worker in a trusted state directory."""

import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from .cache import _writer

MAX_ACTIVE = 32


def _decode(row):
    job = dict(row)
    if job["parameters"] is not None:
        job["parameters"] = json.loads(job["parameters"])
    if job["result"] is not None:
        job["result"] = json.loads(job["result"])
    return job


class JobQueue:
    """Serialize DB access, releasing the condition while executing a claimed job."""

    def __init__(self, state_dir: Path, execute: Callable):
        self._execute = execute
        self._ready = threading.Condition()
        self._stopping = False
        self._worker = threading.Thread(target=self._run, name="avs-worker", daemon=True)
        self._resources = ExitStack()
        try:
            state_dir = Path(state_dir)
            state_dir.mkdir(parents=True, exist_ok=True)
            self._resources.enter_context(_writer(state_dir / "queue.lock"))
            self._db = sqlite3.connect(state_dir / "queue.sqlite3", check_same_thread=False)
            self._resources.callback(self._db.close)
            self._db.row_factory = sqlite3.Row
            with self._db:
                self._db.execute("""
                    CREATE TABLE IF NOT EXISTS jobs (
                        id TEXT PRIMARY KEY, project TEXT NOT NULL, action TEXT NOT NULL,
                        request_id TEXT UNIQUE NOT NULL, state TEXT NOT NULL,
                        created_at REAL NOT NULL, started_at REAL, finished_at REAL,
                        result TEXT, error TEXT
                    )
                """)
                if "revision" not in {row["name"] for row in self._db.execute("PRAGMA table_info(jobs)")}:
                    self._db.execute("ALTER TABLE jobs ADD COLUMN revision TEXT")
                if "parameters" not in {row["name"] for row in self._db.execute("PRAGMA table_info(jobs)")}:
                    self._db.execute("ALTER TABLE jobs ADD COLUMN parameters TEXT")
                self._db.execute("CREATE INDEX IF NOT EXISTS job_state ON jobs(state)")
                self._db.execute(
                    "UPDATE jobs SET state='interrupted', finished_at=?, "
                    "error='Check existing outputs before retrying' WHERE state='running'",
                    (time.time(),),
                )
            self._worker.start()
        except BaseException as exc:
            self._resources.close()
            if isinstance(exc, (OSError, sqlite3.Error)):
                raise ValueError("Queue is in use or unavailable") from None  # noqa: TRY004
            raise

    @contextmanager
    def _access(self):
        with self._ready:
            if self._stopping:
                raise ValueError("Queue is closed")
            try:
                with self._db:
                    yield
            except sqlite3.Error:
                # A failed completion write may leave a delivered job marked running.
                self._stopping = True
                self._ready.notify_all()
                raise ValueError("Queue storage unavailable") from None

    def submit(self, project: str, action: str, request_id: str, *, revision=None, parameters=None) -> dict:
        for value in (project, request_id):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
                raise ValueError("Invalid project or request ID")
        if (action == "edit") != (parameters is not None):
            raise ValueError("Missing or unexpected edit parameters")
        if action not in ("build", "review", "produce", "edit"):
            raise ValueError("Invalid action")
        with self._access():
            old = self._db.execute(
                "SELECT * FROM jobs WHERE request_id=?", (request_id,)
            ).fetchone()
            if old:
                if (project, action) != (old["project"], old["action"]):
                    raise ValueError("Request ID already used for another job")
                prior = _decode(old)
                if parameters != prior["parameters"] or (action == "edit" and old["revision"] != revision):
                    raise ValueError("Request ID already used for another edit")
                return prior
            active = self._db.execute(
                "SELECT count(*) FROM jobs WHERE state IN ('queued','running')"
            ).fetchone()[0]
            if active >= MAX_ACTIVE:
                raise ValueError("Queue is full")
            job_id = uuid4().hex
            self._db.execute(
                "INSERT INTO jobs(id,project,action,request_id,state,created_at,revision,parameters) "
                "VALUES (?,?,?,?,'queued',?,?,?)",
                (job_id, project, action, request_id, time.time(), revision,
                 json.dumps(parameters, allow_nan=False) if parameters is not None else None)
            )
            self._ready.notify()
            return self._get(job_id)

    def revision(self):
        """Read after commit under the queue lock. Also observe external SQLite commits."""
        with self._access():
            external, = self._db.execute("PRAGMA data_version").fetchone()
            return self._db.total_changes, external

    def jobs(self, *, versions_for: str | None = None) -> list[dict]:
        with self._access():
            if versions_for is None:
                rows = self._db.execute("SELECT * FROM jobs ORDER BY rowid DESC LIMIT 100")
            else:
                rows = self._db.execute(
                    "SELECT * FROM jobs WHERE project=? AND state='succeeded' AND action!='review' "
                    "ORDER BY rowid DESC LIMIT 100", (versions_for,)
                )
            return [_decode(row) for row in rows]

    def _get(self, job_id):
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("Invalid job ID")
        row = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown job")
        return _decode(row)

    def job(self, job_id: str) -> dict:
        with self._access():
            return self._get(job_id)

    def cancel(self, job_id: str) -> dict:
        with self._access():
            job = self._get(job_id)
            if job["state"] == "cancelled":
                return job
            if job["state"] != "queued":
                raise ValueError("Only queued jobs can be cancelled")
            self._db.execute(
                "UPDATE jobs SET state='cancelled', finished_at=? WHERE id=?",
                (time.time(), job_id),
            )
            return self._get(job_id)

    def _claim(self):
        with self._access():
            while not self._stopping:
                row = self._db.execute(
                    "SELECT id FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1"
                ).fetchone()
                if row:
                    self._db.execute(
                        "UPDATE jobs SET state='running', started_at=? WHERE id=?",
                        (time.time(), row["id"]),
                    )
                    return self._get(row["id"])
                self._ready.wait()
        return None

    def _run(self):
        try:
            while job := self._claim():
                job_id = job["id"]
                try:
                    result = self._execute(job)
                    state = result["state"]
                    if not isinstance(result, dict) or state not in ("succeeded", "needs_review"):
                        raise ValueError("Invalid worker result")
                    payload = json.dumps(result, allow_nan=False)
                    error = None
                except Exception:  # noqa: BLE001 - isolate each job, redact private paths
                    state, payload, error = "failed", None, "Job execution failed"
                # Finish the current job even when close() has stopped new claims.
                with self._ready, self._db:
                    self._db.execute(
                        "UPDATE jobs SET state=?, finished_at=?, result=?, error=? WHERE id=?",
                        (state, time.time(), payload, error, job_id),
                    )
        except (ValueError, sqlite3.Error):
            # Closed or unavailable. Never replay an uncertain completion.
            with self._ready:
                self._stopping = True

    def close(self) -> None:
        """Wait for the current job, preserving unclaimed jobs for the next startup."""
        with self._ready:
            self._stopping = True
            self._ready.notify_all()
        self._worker.join()
        with self._ready:
            self._resources.close()
