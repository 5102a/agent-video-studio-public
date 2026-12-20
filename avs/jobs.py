"""Bounded local builds with restartable shot checkpoints and verified delivery."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from uuid import uuid4

from . import budget, media, remux
from .cache import Cache, file_hash, task_key
from .project import _longform, plan


def _prepare(project, *, longform=False, doc=None):
    longform = _longform(longform)
    if doc is None:
        doc = plan(project, longform=True) if longform else plan(project)
    paths = media._sources(project, doc)
    hashes = media._hashes(paths)
    # Bump the corresponding recipe version on changes to filters or muxing.
    tools = media._run("ffmpeg", "-version").decode("utf-8", "replace")
    specs = []
    for shot in doc["shots"]:
        specs.append({
            "recipe": "ffv1-v1", "tools": tools,
            "format": [doc["width"], doc["height"], doc["fps"]],
            "frames": shot["end"] - shot["start"], "in": shot.get("in_frame", 0),
            "source": hashes[shot["asset"]] if "asset" in shot else shot["color"].lower(),
        })
    final = {"recipe": "mp4-v1", "tools": tools, "plan": media._stamp(doc, hashes),
             "shots": [task_key(spec, ".mkv") for spec in specs]}
    return doc, paths, hashes, specs, final


def status(project: Path, *, cache: Path, longform=False) -> dict:
    """Read-only inventory. Verify bytes rather than trusting names or timestamps."""
    longform = _longform(longform)
    store = Cache(cache)
    doc, _, _, specs, final = _prepare(Path(project), longform=longform)
    shots = []
    for shot, spec in zip(doc["shots"], specs, strict=True):
        item = store.lookup(spec, ".mkv")
        shots.append({"id": shot["id"], "key": item.key, "state": item.state})
    movie = store.lookup(final, ".mp4")
    return {"frames": doc["frames"], "shots": shots,
            "final": {"key": movie.key, "state": movie.state}}


def _groups(unique, store, jobs):
    """Keep ordinary jobs independent, including repeats and unaligned cuts."""
    items = list(unique.values())
    size = min(8, max(1, len(items) // jobs))
    for i in range(0, len(items), size):
        group = items[i:i+size]
        shots = [s for s, _ in group]
        lengths = [s["end"] - s["start"] for s in shots]
        # Match FFV1's normal 12-frame GOP, or one GOP per short equal shot.
        gop = min(12, lengths[0])
        if (len(group) >= 4 and "asset" in shots[0] and sum(lengths) <= 2048
                and shots[-1]["end"] - shots[0]["start"] == sum(lengths)
                and all(n % gop == 0 for n in lengths[:-1])
                and (gop == 12 or max(lengths) <= gop)
                and len(media._picture_runs(shots)) == 1
                and not any(store._paths(task_key(spec, ".mkv"), ".mkv")[0].exists()
                            for _, spec in group)):
            yield group, gop
        else:
            for item in group:
                yield [item], None


def _shots(doc, paths, hashes, specs, store, jobs, log):
    unique = {}
    sequence = []
    for shot, spec in zip(doc["shots"], specs, strict=True):
        key = task_key(spec, ".mkv")
        unique.setdefault(key, (shot, spec))
        sequence.append(key)

    def execute(shot, spec, start=None):
        name = shot["id"]
        if start is None:
            start = time.monotonic()
            log("started", task="shot", id=name)

        def produce(stage):
            asset = shot.get("asset")
            source = paths.get(asset)
            media._render_shot(doc, shot, source, stage)
            if source and file_hash(source) != hashes[asset]:
                raise ValueError("source changed during shot")

        try:
            item = store.run(spec, ".mkv", produce)
        except Exception as exc:
            log("failed", task="shot", id=name, error=type(exc).__name__)
            raise ValueError(f"shot {name}: {exc}") from exc
        log(item.state, task="shot", id=name, key=item.key, seconds=round(time.monotonic()-start, 3))
        return item

    def work(group, gop):
        start = None
        if gop is not None:
            shots, signatures = zip(*group)
            asset = shots[0]["asset"]
            ids = [s["id"] for s in shots]

            def batch(folder):
                nonlocal start
                start = time.monotonic()
                for shot in shots:
                    log("started", task="shot", id=shot["id"])
                try:
                    parts = media._render_segments(doc, shots, paths[asset], folder, gop)
                except (ValueError, LookupError, ZeroDivisionError, subprocess.TimeoutExpired):
                    log("fallback", task="segments", ids=ids)
                    return None
                if file_hash(paths[asset]) != hashes[asset]:
                    raise ValueError("source changed during shots")
                return parts

            def committed(index, item):
                log(item.state, task="shot", id=ids[index], key=item.key,
                    seconds=round(time.monotonic()-start, 3))

            try:
                built = store.cold_shots(signatures, batch, committed)
            except Exception as exc:
                log("failed", task="segments", ids=ids, error=type(exc).__name__)
                raise
            if built is not None:
                return built
        return [execute(*args, start=start) for args in group]

    completed = {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(work, group, gop) for group, gop in _groups(unique, store, jobs)]
        try:
            for future in as_completed(futures):
                for item in future.result():
                    completed[item.key] = item
        finally:
            for future in futures:
                future.cancel()

    report = []
    for shot, key in zip(doc["shots"], sequence, strict=True):
        state = completed[key].state if unique[key][0] is shot else "reused"
        report.append({"id": shot["id"], "key": key, "state": state})
    return report, [completed[key] for key in sequence]


def build(project: Path, output: Path, *, cache: Path, jobs: int = 1, longform=False) -> dict:
    """Restart by repeating the call. Completed tasks are durable, outputs never replaced.

    The composite disk/memory start gate always runs before any cache write or
    FFmpeg work; a shortfall or a symlink/junction/reparse output or cache path
    raises BudgetError.
    """
    longform = _longform(longform)
    project, output = Path(project), Path(output)
    if type(jobs) is not int or not 1 <= jobs <= 4:
        raise ValueError("jobs must be an integer from 1 to 4")
    store = Cache(cache)
    if (output.suffix.lower() != ".mp4" or os.path.lexists(output)
            or output.resolve().is_relative_to(store.root) or not output.parent.is_dir()):
        raise ValueError("choose a fresh .mp4 file outside the cache in an existing directory")
    doc = plan(project, longform=True) if longform else plan(project)
    gate_paths = [("build output", budget.existing_budget_anchor(output.parent))]
    cache_anchor = budget.existing_budget_anchor(cache)
    if cache_anchor != gate_paths[0][1]:
        gate_paths.append(("build cache", cache_anchor))
    for label, gate_path in gate_paths:
        budget.require_start_budget(
            gate_path,
            width=doc["width"], height=doc["height"], fps=doc["fps"],
            frames=doc["frames"],
            audio_seconds=doc["frames"] / doc["fps"] if "audio" in doc else 0,
            jobs=jobs, cache_enabled=True, stage=label,
        )
    start = time.monotonic()
    doc, paths, hashes, specs, final = _prepare(project, longform=longform, doc=doc)
    runs = store.checked(store.root / "runs")
    runs.mkdir(parents=True, exist_ok=True)
    journal = runs / (uuid4().hex + ".jsonl")
    lock = threading.Lock()
    journal.touch(exist_ok=False)

    def log(state, **fields):
        with lock, journal.open("a", encoding="utf-8") as stream:
            event = {"state": state, "elapsed": round(time.monotonic()-start, 3), **fields}
            stream.write(json.dumps(event) + "\n")

    def unchanged():
        current = plan(project, longform=True) if longform else plan(project)
        if current != doc or media._hashes(media._sources(project, doc)) != hashes:
            raise ValueError("project or sources changed during build")

    log("started", task="build", plan=final["plan"], jobs=jobs, output=str(output.resolve()))
    warnings = []
    published = False
    try:
        shots, clips = _shots(doc, paths, hashes, specs, store, jobs, log)

        def compose(stage):
            if (all(clip.state == "hit" for clip in clips)
                    and (remux.reuse_picture(store, runs, final, clips, stage, doc, paths, hashes,
                                             longform=True)
                         if longform else
                         remux.reuse_picture(store, runs, final, clips, stage, doc, paths, hashes))):
                unchanged()
                return
            # A different process may have repaired a cached clip since lookup.
            # Copy once per distinct clip, checking the bytes we actually assemble.
            snapshots = {}
            for clip in clips:
                if clip.key not in snapshots:
                    snapshot = stage.parent / f"{len(snapshots)}.mkv"
                    shutil.copyfile(clip.path, snapshot)
                    if file_hash(snapshot) != clip.digest:
                        raise ValueError("cached shot changed before assembly")
                    snapshots[clip.key] = snapshot
            media._assemble(doc, [snapshots[c.key] for c in clips], paths, stage, hashes)
            media._check(doc, stage, hashes)
            unchanged()

        log("started", task="final")
        movie = store.run(final, ".mp4", compose)
        log(movie.state, task="final", key=movie.key)
        with tempfile.TemporaryDirectory(dir=output.parent.resolve()) as tmp:
            # A user edit to the take must not mutate a cached artifact.
            stage = Path(tmp) / "delivery.mp4"
            shutil.copyfile(movie.path, stage)
            if file_hash(stage) != movie.digest:
                raise ValueError("cached movie changed during delivery")
            receipt = media._check(doc, stage, hashes)
            unchanged()
            log("publishing", task="build", sha256=movie.digest)
            os.link(stage, output)
            published = True
        log("delivered", task="build", sha256=movie.digest)
    except BaseException as exc:
        if not published:
            try:
                log("failed", task="build", error=type(exc).__name__)
            except OSError:
                pass
            raise
        if not isinstance(exc, OSError):
            raise
        warnings.append(f"delivered but cleanup or journal update failed: {exc}")
    return {**receipt, "output": str(output), "shots": shots, "journal": str(journal),
            "final": {"key": movie.key, "state": movie.state, "sha256": movie.digest},
            "seconds": round(time.monotonic()-start, 3), "warnings": warnings}
