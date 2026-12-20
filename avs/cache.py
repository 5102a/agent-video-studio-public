"""Local content-addressed artifacts. Only trusted Python callers supply producers."""

import hashlib
import json
import os
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path


def file_hash(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def task_key(signature, suffix):
    if suffix not in (".mkv", ".mp4", ".wav"):
        raise ValueError("unsupported cache type")
    data = json.dumps([signature, suffix], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass(frozen=True)
class Artifact:
    path: Path
    key: str
    state: str
    digest: str


@contextmanager
def _writer(path):
    """The OS releases the lock even if the producer is killed. Never steal a live lock."""
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise OSError(f"cannot lock cache entry {path.stem}, check active builds") from exc
        yield


class Cache:
    def __init__(self, directory):
        self.root = Path(directory).resolve() / ".avs-cache-v1"

    def checked(self, path):
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("redirected cache path")
        return path

    def _paths(self, key, suffix):
        bucket = self.root / key[:2]
        return (self.checked(bucket / (key + suffix)), self.checked(bucket / (key + ".json")))

    def lookup(self, signature, suffix):
        key = task_key(signature, suffix)
        data, receipt = self._paths(key, suffix)
        if data.is_file() and receipt.is_file() and receipt.stat().st_size <= 1024:
            try:
                info = json.loads(receipt.read_bytes())
            except (ValueError, RecursionError):
                info = None
            if (isinstance(info, dict) and info.get("key") == key
                    and info.get("size") == data.stat().st_size > 0
                    and info.get("sha256") == file_hash(data)):
                return Artifact(data, key, "hit", info["sha256"])
        return Artifact(data, key, "miss", "")

    def run(self, signature, suffix, producer):
        saved = self.lookup(signature, suffix)
        if saved.state == "hit":
            return saved
        key = saved.key
        data, receipt = self._paths(key, suffix)
        data.parent.mkdir(parents=True, exist_ok=True)
        with _writer(self.checked(data.with_suffix(".lock"))):
            saved = self.lookup(signature, suffix)
            if saved.state == "hit":
                return saved
            with tempfile.TemporaryDirectory(dir=data.parent) as tmp:
                stage = Path(tmp) / ("media" + suffix)
                producer(stage)
                return self._commit(key, stage, data, receipt)

    @staticmethod
    def _commit(key, stage, data, receipt):
        if stage.is_symlink() or not stage.is_file() or not stage.stat().st_size:
            raise ValueError(f"producer returned no regular media for {key}")
        digest = file_hash(stage)
        info = {"key": key, "size": stage.stat().st_size, "sha256": digest}
        record = stage.parent / "receipt.json"
        record.write_text(json.dumps(info), encoding="ascii")
        # The receipt commits the bytes. A crash between replaces is a safe miss.
        os.replace(stage, data)
        os.replace(record, receipt)
        return Artifact(data, key, "built", digest)

    def cold_shots(self, specs, produce, committed):
        """Claim a small, wholly missing group. Each shot still commits separately."""
        paths = {}
        for spec in specs:
            key = task_key(spec, ".mkv")
            data, receipt = self._paths(key, ".mkv")
            if key in paths or data.exists() or receipt.exists():
                return None
            paths[key] = data, receipt
        with ExitStack() as stack:
            for key in sorted(paths):
                data, receipt = paths[key]
                data.parent.mkdir(parents=True, exist_ok=True)
                stack.enter_context(_writer(self.checked(data.with_suffix(".lock"))))
                if data.exists() or receipt.exists():
                    return None
            with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                stages = produce(Path(tmp))
                if stages is None:
                    return None
                built = []
                for key, stage in zip(paths, stages, strict=True):
                    item = self._commit(key, stage, *paths[key])
                    committed(len(built), item)
                    built.append(item)
                return built


@contextmanager
def new_project(output, cache):
    """Build an entire example in isolation. An ordinary failure leaves no partial take."""
    output = Path(output)
    if os.path.lexists(output):
        raise FileExistsError(f"choose a fresh project directory: {output}")
    output, cache = output.resolve(), Path(cache).resolve()
    if output.is_relative_to(cache) or cache.is_relative_to(output):
        raise ValueError("choose separate output and cache directories")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        stage = Path(folder) / "project"
        stage.mkdir()
        yield stage
        if os.path.lexists(output):
            raise FileExistsError(output)
        stage.rename(output)
