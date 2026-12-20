"""Explicitly registered local projects. API requests contain IDs, never file names."""

import hashlib
import json
import os
import threading
from pathlib import Path

from .cache import file_hash
from .director import _catalog, _read, _text
from .jobs import build
from .media import _sources
from .production import produce
from .project import _fields, _id, _number, _relative_path, plan
from .quality import review
from .queueing import JobQueue
from .sound import _real


class Workspace:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        self.state = self.root / ".avs-studio"
        self.items = {}
        self.files = {}
        self.projects = []
        self._rows = []
        self._registration = threading.Lock()
        self.catalog()
        for name in ("", "queue.lock", "queue.sqlite3", "cache", "exports"):
            if (self.state / name).resolve() != self.state / name:
                raise ValueError("Redirected studio state")
        self.exports = self.state / "exports"
        self.exports.mkdir(parents=True, exist_ok=True)
        self.queue = JobQueue(self.state, self._execute)

    def _path(self, name, suffix):
        if not _relative_path(name) or not name.lower().endswith(suffix):
            raise ValueError("Invalid workspace path")
        path = self.root / name
        if (path.resolve(strict=True) != path or not path.is_file()
                or path.is_relative_to(self.state)):
            raise ValueError("Expected a workspace file")
        return path

    def _revision(self, inputs, hashes):
        # Bind the queued request to the registered files, even across restarts.
        signature = {}
        for role, path in inputs.items():
            if path.resolve(strict=True) != path or path.is_relative_to(self.state):
                raise ValueError("Workspace input redirected")
            if path not in hashes:
                hashes[path] = file_hash(path)
            signature[role] = (path.relative_to(self.root).as_posix(), hashes[path])
        return hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()

    def catalog(self):
        """Load complete new registrations without rebinding existing jobs."""
        with self._registration:
            doc = _read(self._path("studio.json", ".json"))
            _fields(doc, {"version", "projects"}, set(), "studio")
            _number(doc["version"], 1, 1, "workspace version")
            rows = doc["projects"]
            if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
                raise ValueError("Expected 1..64 projects")
            if rows[:len(self._rows)] != self._rows:
                raise ValueError("Existing registrations changed. Restart to reload them.")
            if len(rows) != len(self._rows):
                # Stage every file and digest before exposing any URL for the batch.
                added = {}
                media = {}
                for row in rows[len(self._rows):]:
                    key, item, files = self._prepare(row)
                    if key in added:
                        raise ValueError("Duplicate project ID")
                    added[key] = item
                    media.update(files)
                self.files = {**self.files, **media}
                self.items = {**self.items, **added}
                self.projects = [item["summary"] for item in self.items.values()]
                self._rows = rows
            return self.projects

    def _prepare(self, row):
        _fields(row, {"id", "title", "category", "project"},
                {"preview", "poster", "stills", "production", "tracks"}, "workspace project")
        key = _id(row["id"])
        if key in self.items:
            raise ValueError("Duplicate project ID")
        project = self._path(row["project"], ".json")
        doc = plan(project)
        item = {"project": project}
        files = {}
        sources = {"project": project}
        sources.update({"asset:" + k: v for k, v in _sources(project, doc).items()})
        inputs = {"build": sources}
        summary = {k: doc[k] for k in ("width", "height", "fps", "frames")}
        actions = ["build"]
        summary.update(id=key, title=_text(row["title"], key), category=_text(row["category"], key),
                       audio="audio" in doc, actions=actions, shots=[])
        for field, ext in (("preview", ".mp4"), ("poster", ".jpg")):
            if field in row:
                url = f"/media/{key}/{field}{ext}"
                files[url] = item[field] = self._path(row[field], ext)
                summary[field] = url
        if "preview" in row:
            inputs["review"] = dict(sources, preview=item["preview"])
            actions.append("review")
        item["tracks"] = {}
        tracks = row.get("tracks", {})
        if not isinstance(tracks, dict) or tracks.keys() - {"music", "voice", "sfx"}:
            raise ValueError("Invalid tracks")
        if tracks and "preview" not in row:
            raise ValueError("Tracks require a preview")
        if "preview" in row:
            inputs["edit"] = dict(inputs["review"])
            for role, name in tracks.items():
                path = self._path(name, ".wav")
                inputs["edit"]["stem:" + role] = item["tracks"][role] = path
                files[f"/media/{key}/{role}.wav"] = path
        if "production" in row:
            recipe = row["production"]
            _fields(recipe, {"brief", "catalog"}, {"decisions", "critique"}, "production")
            item["recipe"] = {k: self._path(v, ".json") for k, v in recipe.items()}
            recipe = item["recipe"]
            catalog = _read(recipe["catalog"])
            _catalog(catalog)
            folder = recipe["catalog"].parent
            production = dict(recipe, project=project)
            for name, component in catalog["components"].items():
                production["component:" + name] = folder / component["path"]
            if "audio" in catalog:
                production["audio"] = folder / catalog["audio"]
            inputs["produce"] = production
            actions.append("produce")
        stills = row.get("stills", {})
        if not isinstance(stills, dict) or stills.keys() - {s["id"] for s in doc["shots"]}:
            raise ValueError("Unexpected shot thumbnail")
        for shot in doc["shots"]:
            info = {k: shot[k] for k in ("id", "start", "end", "caption") if k in shot}
            if shot["id"] in stills:
                url = f"/media/{key}/shot-{shot['id']}.jpg"
                files[url] = self._path(stills[shot["id"]], ".jpg")
                info["poster"] = url
            summary["shots"].append(info)
        hashes = {}
        item["inputs"] = inputs
        item["revisions"] = {k: self._revision(v, hashes) for k, v in inputs.items()}
        item["actions"] = actions
        item["summary"] = summary
        return key, item, files

    def _lookup(self, key):
        if _id(key) not in self.items:
            self.catalog()
        if key not in self.items:
            raise ValueError("Unknown project")
        return self.items[key]

    def _current(self, project):
        from .stage import current

        self._lookup(project)
        key, label = current(self.state, project)
        return key, self._lookup(key), label

    def editor(self, project):
        return self._editor(*self._current(project))

    def _editor(self, key, item, label):
        versions = []
        for job in self.queue.jobs(versions_for=key):
            result = job["result"] or {}
            if result.get("media"):
                versions.append({"id": job["id"], "media": result["media"], "sha256": result["sha256"]})
        tracks = [{"id": role, "url": f"/media/{key}/{role}.wav", "gain_db": 0}
                  for role in item["tracks"]]
        return {**item["summary"], "stage": label, "versions": versions, "tracks": tracks,
                "revision": item["revisions"].get("edit", item["revisions"]["build"])}

    def edit(self, project, data):
        _fields(data, {"revision", "start", "end", "gains", "request_id"}, set(), "edit")
        key, item, _ = self._current(project)
        if "preview" not in item or data["revision"] != item["revisions"]["edit"]:
            raise ValueError("Stale edit")
        frames = item["summary"]["frames"]
        start = _number(data["start"], 0, frames - 1, "start")
        end = _number(data["end"], start + 1, frames, "end")
        gains = data["gains"]
        if not isinstance(gains, dict) or gains.keys() != item["tracks"].keys():
            raise ValueError("Invalid track selection")
        for name, db in gains.items():
            if db is not None:
                _real(db, -36, 6, name)
        return self.queue.submit(key, "edit", data["request_id"], revision=data["revision"],
                                 parameters={"start": start, "end": end, "gains": gains})

    def submit(self, project, action, request_id):
        item = self._lookup(project)
        if action not in item["actions"]:
            raise ValueError("Project or action not available")
        return self.queue.submit(project, action, request_id, revision=item["revisions"][action])

    def _execute(self, job):
        item = self.items[job["project"]]
        target = self.exports / job["id"]
        cache = self.state / "cache"
        if (target.resolve() != target or cache.resolve() != cache or os.path.lexists(target)
                or job["revision"] != item["revisions"].get(job["action"])
                or job["revision"] != self._revision(item["inputs"][job["action"]], {})):
            raise ValueError("Workspace changed")
        result = {"state": "succeeded"}
        if job["action"] == "edit":
            from .edit_export import export

            result = export(item["project"], item["tracks"], target=target, cache=cache,
                            **job["parameters"])
        elif job["action"] == "review":
            movie = item["preview"]
            report = review(item["project"], movie)
            hashes = {}
            if self._revision(item["inputs"]["review"], hashes) != job["revision"]:
                raise ValueError("Workspace changed during review")
            result.update(frames=report["frames"], findings=report["findings"], sha256=hashes[movie])
            if report["findings"]:
                result["state"] = "needs_review"
        elif job["action"] == "build":
            target.mkdir()
            report = build(item["project"], target / "video.mp4", cache=cache, jobs=2)
            result.update(frames=report["frames"], sha256=report["final"]["sha256"],
                          reused=sum(s["state"] != "built" for s in report["shots"]),
                          total=len(report["shots"]))
        else:
            recipe = item["recipe"]
            report = produce(**recipe, output=target, cache=cache, jobs=2)
            result.update(reason=report["reason"], rounds=len(report["rounds"]))
            if report["state"] != "ready":
                result["state"] = "needs_review"
                return result
            result.update(take=report["take"], sha256=report["rounds"][-1]["final"]["sha256"])
        if job["action"] != "review":
            result["media"] = f"/exports/{job['id']}.mp4"
        return result

    def media(self, url):
        path = self.files.get(url)
        if url.startswith("/exports/") and url.endswith(".mp4"):
            job = self.queue.job(url[9:-4])
            result = job.get("result") or {}
            if job["state"] == "succeeded" and result.get("media") == url:
                path = self.exports / job["id"] / result.get("take", "") / "video.mp4"
                if not path.is_relative_to(self.exports):
                    return None
        if path and path.resolve() == path and path.is_file():
            return path
        return None
