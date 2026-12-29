"""Build local AVS chapters and join their pictures on one frame clock."""

import argparse
import json
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from . import budget, media
from .cache import file_hash, new_project
from .director import _read
from .jobs import build
from .project import _fields, _id, _longform, _number, _relative_path, plan

_DEFAULT_TIMEOUT = 300
_MAX_JOBS = 4
_PCM_WINDOW = 960
_SILENCE_LIMIT = 8
_STEP_FLOOR = 4096
_STEP_RATIO = 4


def _local(root, name, suffix):
    if not _relative_path(name) or Path(name).suffix.lower() != suffix:
        raise ValueError(f"expected a local relative {suffix} path")
    root = Path(root).resolve(strict=True)
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"expected a file inside the manifest directory: {name}")
    return path


def _samples(frame, fps):
    return round(Fraction(frame * 48000, fps))


def _timeout(value):
    return media._timeout(value)


def _jobs(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_JOBS:
        raise ValueError("jobs must be an integer from 1 to 4")
    return value


def _timeline(manifest, *, longform=False):
    longform = _longform(longform)
    spec = _read(manifest)
    _fields(spec, {"version", "chapters"}, {"audio"}, "manifest")
    _number(spec["version"], 1, 1, "version")
    if not isinstance(spec["chapters"], list) or not spec["chapters"]:
        raise ValueError("expected a nonempty chapters list")
    rows, shots, seen = [], [], set()
    start = 0
    for item in spec["chapters"]:
        _fields(item, {"id", "project"}, set(), "chapter")
        key = _id(item["id"])
        if key in seen:
            raise ValueError(f"duplicate chapter: {key}")
        seen.add(key)
        project = _local(manifest.parent, item["project"], ".json")
        doc = plan(project, longform=True) if longform else plan(project)
        digest = file_hash(project)
        fmt = {k: doc[k] for k in ("width", "height", "fps")}
        if not rows:
            video = fmt
        elif fmt != video:
            raise ValueError(f"{key}: all chapters must match width, height and fps")
        end = start + doc["frames"]
        rows.append({**item, "start": start, "end": end, "project_sha256": digest,
                     "take": f"part-{len(rows)+1:04}.mp4", "audio": doc.get("audio")})
        for shot in doc["shots"]:
            shots.append({**shot, "chapter": key, "start": start + shot["start"],
                          "end": start + shot["end"]})
        start = end
    film = {**video, "frames": start, "shots": shots}
    if "audio" in spec:
        _local(manifest.parent, spec["audio"], ".wav")
        film["audio"] = "master"
    elif any(row["audio"] for row in rows):
        film["audio"] = "chapters"
    return spec, rows, film


def _append_pcm(stream, source, frames, fps, samples, tmp, *, timeout=_DEFAULT_TIMEOUT):
    """Make each region end exactly at its absolute 48 kHz boundary."""
    timeout = _timeout(timeout)
    if source is None:
        stream.seek(samples * 4, 1)
        stream.truncate()
        return samples
    with wave.open(str(source), "rb") as sound:
        if sound.getnframes() * fps < frames * sound.getframerate():
            raise ValueError("soundtrack is shorter than the edit")
    token = f"chunk-{threading.get_ident()}-{os.getpid()}-"
    chunk_fd, chunk_name = tempfile.mkstemp(prefix=token, suffix=".pcm", dir=tmp)
    os.close(chunk_fd)
    chunk = Path(chunk_name)
    try:
        chunk.unlink()
        media._run("ffmpeg", "-nostdin", "-n", "-xerror", "-protocol_whitelist", "file",
                   "-f", "wav", "-i", source, "-map", "0:a:0", "-ac", "2",
                   "-af", f"aresample=48000,apad=whole_len={samples},atrim=end_sample={samples}",
                   "-f", "s16le", chunk, timeout=timeout)
        size = chunk.stat().st_size
        if size != samples * 4:
            raise ValueError("unexpected resampled audio length")
        with chunk.open("rb") as data:
            shutil.copyfileobj(data, stream)
        return samples
    finally:
        chunk.unlink(missing_ok=True)


def _mux(tmp, movie, film, hashes, rows, *, timeout=_DEFAULT_TIMEOUT):
    timeout = _timeout(timeout)
    inputs = ["-protocol_whitelist", "file", "-f", "concat", "-safe", "1",
              "-i", tmp / "parts.txt"]
    options = ["-map", "0:v:0", "-c:v", "copy"]
    # One- and two-frame chapters can have no decoder lead-in, unlike the
    # usual two-frame lead-in of our libx264 builds. Put all copied packets
    # on one decode clock while preserving their reordered presentation times.
    if any(row["end"] - row["start"] < 3 for row in rows):
        options.extend(["-bsf:v", "setts=pts=PTS:dts=(N-2)*DURATION"])
    if "audio" in film:
        inputs.extend(["-f", "s16le", "-ar", "48000", "-ac", "2", "-i", tmp / "mix.pcm"])
        options.extend(["-map", "1:a:0", "-c:a", "aac", "-b:a", "192k"])
    captions = media._captions(film)
    if captions:
        srt = tmp / "captions.srt"
        srt.write_text(captions, encoding="utf-8")
        inputs.extend(["-f", "srt", "-i", srt])
        options.extend(["-map", "2:s:0" if "audio" in film else "1:s:0", "-c:s", "mov_text"])
    media._run("ffmpeg", "-nostdin", "-n", "-xerror", *inputs, *options,
               "-map_metadata", "-1", "-map_chapters", "-1", "-movie_timescale", "48000",
               "-metadata", "comment=" + media._stamp(film, hashes), "-movflags", "+faststart", movie,
               timeout=timeout)


def _frame(movie, index, fps, *, preview=None, timeout=_DEFAULT_TIMEOUT):
    # Seek inside the preceding interval so rounding cannot skip the target PTS.
    when = max(0, (index - 0.25) / fps)
    # PNG metadata and RGB conversion depend on colour tags. Keep native planes
    # on stdout and optionally write a preview from the same decoded frame.
    extra = []
    if preview is not None:
        extra = ["-map", "0:v:0", "-frames:v", "1",
                 "-vf", "scale=320:180:force_original_aspect_ratio=decrease",
                 "-c:v", "png", "-threads", "1", "-f", "image2pipe", preview]
    data = media._run("ffmpeg", "-nostdin", "-n", "-protocol_whitelist", "file",
                      "-ss", f"{when:.9f}", "-reinit_filter", "0", "-threads", "2",
                      "-f", "mov", "-i", movie, "-map", "0:v:0", "-frames:v", "1",
                      "-pix_fmt", "yuv420p", "-fps_mode", "passthrough",
                      "-f", "rawvideo", "-", *extra, timeout=timeout)
    if preview is not None and not preview.stat().st_size:
        raise ValueError(f"missing thumbnail for frame {index}")
    if not data:
        raise ValueError(f"missing frame {index} in {movie.name}")
    return data


def _pcm_window(stream, start, count, total):
    start, end = max(0, start), min(total, start + count)
    if end <= start:
        return [], []
    stream.seek(start * 4)
    raw = stream.read((end - start) * 4)
    values = struct.unpack(f"<{len(raw) // 2}h", raw)
    return values[0::2], values[1::2]


def _pcm_active(stream, start, end):
    """Return whether a sample region contains any non-silent byte."""
    start, end = max(0, start), min(end, stream.seek(0, os.SEEK_END))
    stream.seek(start * 4)
    remaining = max(0, end - start) * 4
    while remaining:
        chunk = stream.read(min(remaining, 65536))
        if not chunk:
            break
        if any(chunk):
            return True
        remaining -= len(chunk)
    return False


def _p95(changes):
    if not changes:
        return 0
    ordered = sorted(changes)
    return ordered[(len(ordered) * 95 + 99) // 100 - 1]


def _local_step(left, right):
    changes = []
    for samples in (left, right):
        changes.extend(abs(b - a) for a, b in pairwise(samples))
    return _p95(changes)


def _audio_seams(path, rows, film, *, observed_boundaries=None, observed_total=None):
    """Check sample alignment, inserted digital silence and boundary steps in PCM."""
    path = Path(path)
    expected_total = _samples(film["frames"], film["fps"]) if film.get("audio") else 0
    size = path.stat().st_size
    findings = []
    if not film.get("audio"):
        return {"mode": None, "pass": True, "checks": [], "findings": [],
                "expected_samples": 0, "pcm_samples": size // 4}
    if size != expected_total * 4:
        findings.append({
            "code": "audio_sample_alignment", "scope": "total",
            "message": f"PCM contains {size // 4} samples; expected {expected_total}",
            "expected_sample": expected_total, "actual_sample": size // 4,
        })
    if (observed_total is not None and observed_total != expected_total
            and not any(f["code"] == "audio_sample_alignment"
                        and f.get("scope") == "total" for f in findings)):
        findings.append({
            "code": "audio_sample_alignment", "scope": "total",
            "message": f"PCM writer ended at {observed_total}; expected {expected_total}",
            "expected_sample": expected_total, "actual_sample": observed_total,
        })
    total = size // 4
    fps = film["fps"]
    chapter_ranges = [(_samples(row["start"], fps), _samples(row["end"], fps))
                      for row in rows]
    cuts = len(rows) - 1
    if observed_boundaries is not None and len(observed_boundaries) != cuts:
        findings.append({
            "code": "audio_sample_alignment", "scope": "layout",
            "message": f"expected {cuts} observed boundaries, got {len(observed_boundaries)}",
            "expected_samples": cuts, "actual_samples": len(observed_boundaries),
        })
        observed_boundaries = None
    checks = []
    with path.open("rb") as stream:
        chapter_active = [_pcm_active(stream, start, end)
                          for start, end in chapter_ranges]
        for index, (left, right) in enumerate(pairwise(rows)):
            cut = right["start"]
            expected = _samples(cut, film["fps"])
            if observed_boundaries is not None:
                actual = observed_boundaries[index]
            else:
                actual = expected if size == expected_total * 4 else None
            aligned = actual == expected
            edge_findings = []
            if not aligned:
                edge_findings.append({
                    "code": "audio_sample_alignment", "scope": "boundary",
                    "message": f"boundary at frame {cut} is at sample {actual}, "
                               f"expected {expected}",
                    "frame": cut, "left": left["id"], "right": right["id"],
                    "expected_sample": expected, "actual_sample": actual,
                    "delta_samples": None if actual is None else actual - expected,
                })
            check = {
                "frame": cut, "left": left["id"], "right": right["id"],
                "expected_sample": expected, "actual_sample": actual,
                "aligned": aligned, "boundary_observed": observed_boundaries is not None,
                "silence_samples": 0, "left_level": 0, "right_level": 0,
                "step": 0, "step_threshold": _STEP_FLOOR,
            }
            if actual is not None and 0 <= actual <= total:
                left_l, left_r = _pcm_window(stream, actual - _PCM_WINDOW,
                                             _PCM_WINDOW, total)
                right_l, right_r = _pcm_window(stream, actual, _PCM_WINDOW, total)
                if left_l and right_l:
                    left_level = max(max(map(abs, left_l)), max(map(abs, left_r)))
                    right_level = max(max(map(abs, right_l)), max(map(abs, right_r)))
                    left_peak = max(max(map(abs, left_l)), max(map(abs, left_r)))
                    right_peak = max(max(map(abs, right_l)), max(map(abs, right_r)))
                    check["left_level"], check["right_level"] = left_level, right_level
                    check["left_peak"], check["right_peak"] = left_peak, right_peak
                    gap = 0
                    for a, b in zip(reversed(left_l), reversed(left_r), strict=True):
                        if a or b:
                            break
                        gap += 1
                    for a, b in zip(right_l, right_r, strict=True):
                        if a or b:
                            break
                        gap += 1
                    check["silence_samples"] = gap
                    left_active, right_active = chapter_active[index], chapter_active[index + 1]
                    if left_active and right_active and gap >= _SILENCE_LIMIT:
                        edge_findings.append({
                            "code": "audio_silence_gap",
                            "message": f"{gap} silent samples span the cut at frame {cut}",
                            "frame": cut, "left": left["id"], "right": right["id"],
                            "sample": actual, "silence_samples": gap,
                        })
                    step = max(abs(right_l[0] - left_l[-1]),
                               abs(right_r[0] - left_r[-1]))
                    threshold = min(65535, max(
                        _STEP_FLOOR, _STEP_RATIO * max(_local_step(left_l, left_r),
                                             _local_step(right_l, right_r))))
                    check["step"], check["step_threshold"] = step, threshold
                    left_peak_scale = max(left_peak, _STEP_FLOOR)
                    right_peak_scale = max(right_peak, _STEP_FLOOR)
                    discontinuity = (step > threshold and
                                     (step > left_peak_scale * 2
                                      or step > right_peak_scale * 2))
                    if (left_level > 0 and right_level > 0 and discontinuity
                            and not any(f["code"] == "audio_silence_gap"
                                        for f in edge_findings)):
                        edge_findings.append({
                            "code": "audio_step",
                            "message": f"sample step {step} across frame {cut} exceeds "
                                       f"local threshold {threshold}",
                            "frame": cut, "left": left["id"], "right": right["id"],
                            "sample": actual, "step": step, "threshold": threshold,
                        })
            check["findings"] = edge_findings
            check["pass"] = not edge_findings
            checks.append(check)
            findings.extend(edge_findings)
    return {
        "mode": film.get("audio"), "pass": not findings, "checks": checks,
        "findings": findings, "expected_samples": expected_total,
        "pcm_samples": total,
    }


def _seams(stage, rows, fps, *, timeout=_DEFAULT_TIMEOUT):
    seams = []
    for left, right in pairwise(rows):
        cut = right["start"]
        images = []
        for row, frame in ((left, cut - 1), (right, cut)):
            name = f"frame-{frame:09}.png"
            preview = stage / name
            data = _frame(stage / "video.mp4", frame, fps,
                          preview=None if preview.exists() else preview, timeout=timeout)
            if data != _frame(stage / row["take"], frame - row["start"], fps, timeout=timeout):
                raise ValueError(f"chapter boundary mismatch at frame {frame}")
            images.append(name)
        seams.append({"frame": cut, "left": left["id"], "right": right["id"], "images": images})
    return seams


def _chapter_cache(cache, index):
    return Path(cache) / f".avs-chapter-{index:04d}"


def _parts(root, stage, tmp, rows, film, cache, jobs, timeout, *, longform=False):
    longform = _longform(longform)
    fps = film["fps"]

    def build_one(index, row):
        with media._timeout_scope(timeout):
            project = _local(root, row["project"], ".json")
            movie = stage / row["take"]
            store = (Path(cache) / f"chapter-{index:04d}" if jobs > 1
                     else _chapter_cache(cache, index))
            result = (build(project, movie, cache=store, jobs=1, longform=True) if longform
                      else build(project, movie, cache=store, jobs=1))
            doc = plan(project, longform=True) if longform else plan(project)
            if (file_hash(project) != row["project_sha256"]
                    or media._stamp(doc, result["assets"]) != result["plan"]):
                raise ValueError("project changed during chapter build")
            row.update({k: result[k] for k in ("assets", "plan", "shots", "final", "warnings")})
            # Strip chapter-specific tracks before concat. Store exact picture duration
            # even when a chapter ends between milliseconds or AAC packet boundaries.
            media._run("ffmpeg", "-nostdin", "-n", "-xerror", "-protocol_whitelist", "file",
                       "-f", "mov", "-i", movie, "-map", "0:v:0", "-c:v", "copy",
                       "-movie_timescale", str(fps), tmp / movie.name, timeout=timeout)
            # ffconcat accumulates microseconds. Round global boundaries once.
            start_us = round(Fraction(row["start"] * 1_000_000, fps))
            end_us = round(Fraction(row["end"] * 1_000_000, fps))
            line = f"file {movie.name}\nduration {end_us - start_us}us\n"
            audio = None
            if film.get("audio") == "chapters":
                source = media._sources(project, doc).get(row["audio"])
                samples = _samples(row["end"], fps) - _samples(row["start"], fps)
                audio = (source, doc["frames"], samples)
            return index, line, audio

    results = {}
    if jobs == 1:
        for index, row in enumerate(rows):
            _, line, audio = build_one(index, row)
            results[index] = (line, audio)
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = {pool.submit(build_one, index, row): index
                       for index, row in enumerate(rows)}
            try:
                for future in as_completed(futures):
                    index, line, audio = future.result()
                    results[index] = (line, audio)
            finally:
                for future in futures:
                    future.cancel()
        if len(results) != len(rows):
            missing = [row["id"] for index, row in enumerate(rows) if index not in results]
            raise ValueError(f"chapter build did not complete: {', '.join(missing)}")
    with ((tmp / "parts.txt").open("x", encoding="ascii") as listing,
          (tmp / "mix.pcm").open("xb") as pcm):
        observed_total, observed_boundaries = 0, []
        for index, row in enumerate(rows):
            line, audio = results[index]
            listing.write(line)
            if audio is not None:
                source, frames, samples = audio
                written = _append_pcm(pcm, source, frames, fps, samples, tmp,
                                      timeout=timeout)
                observed_total += written
                if index < len(rows) - 1:
                    observed_boundaries.append(observed_total)
    return results, observed_total, observed_boundaries


def _parallel_cache(cache, jobs):
    """Give each concurrent chapter its own lock namespace; buckets are on demand."""
    base = Path(cache).resolve()
    return base / f".avs-parallel-{jobs}"


def assemble(manifest, output, *, cache, jobs=1, timeout=_DEFAULT_TIMEOUT, longform=False):
    """Publish a verified movie, chapter takes, seam previews and rebuild receipts.

    The composite disk/memory start gate always runs before creating the output
    stage, cache entries, or invoking FFmpeg; a shortfall or an unsafe
    symlink/junction/reparse output or cache path raises BudgetError.
    """
    longform = _longform(longform)
    jobs = _jobs(jobs)
    timeout = _timeout(timeout)
    manifest = Path(manifest).resolve(strict=True)
    root = manifest.parent
    spec, rows, film = _timeline(manifest, longform=longform)
    output_anchor = budget.existing_budget_anchor(output)
    gate_paths = [("chapters output", output_anchor)]
    cache_anchor = budget.existing_budget_anchor(cache)
    if cache_anchor != output_anchor:
        gate_paths.append(("chapters cache", cache_anchor))
    for label, gate_path in gate_paths:
        budget.require_start_budget(
            gate_path,
            width=film["width"], height=film["height"], fps=film["fps"],
            frames=film["frames"],
            audio_seconds=film["frames"] / film["fps"] if "audio" in film else 0,
            jobs=jobs, cache_enabled=True, stage=label,
        )
    hashes = {"manifest": file_hash(manifest)}
    with (media._timeout_scope(timeout),
          new_project(output, cache) as stage,
          tempfile.TemporaryDirectory(dir=stage) as folder):
        tmp = Path(folder)
        movie = stage / "video.mp4"
        snapshot = stage / "chapters.json"
        shutil.copyfile(manifest, snapshot)
        if _read(snapshot) != spec or file_hash(snapshot) != hashes["manifest"]:
            raise ValueError("manifest changed during assembly")
        if jobs == 1:
            _, observed_total, observed_boundaries = _parts(
                root, stage, tmp, rows, film, cache, jobs, timeout, longform=longform)
        else:
            (_, observed_total, observed_boundaries) = _parts(
                root, stage, tmp, rows, film,
                _parallel_cache(cache, jobs), jobs, timeout, longform=longform)
        for row in rows:
            hashes["chapter:" + row["id"]] = row["final"]["sha256"]
        if "audio" in spec:
            master = _local(root, spec["audio"], ".wav")
            hashes["master"] = file_hash(master)
            with (tmp / "mix.pcm").open("ab") as stream:
                written = _append_pcm(stream, master, film["frames"], film["fps"],
                                      _samples(film["frames"], film["fps"]), tmp,
                                      timeout=timeout)
            if observed_total is not None:
                observed_total = written
                observed_boundaries = None
        samples = _samples(film["frames"], film["fps"]) if "audio" in film else 0
        if (tmp / "mix.pcm").stat().st_size != samples * 4:
            raise ValueError("unexpected total PCM sample count")
        audio_gate = _audio_seams(tmp / "mix.pcm", rows, film,
                                  observed_boundaries=observed_boundaries,
                                  observed_total=observed_total)
        if not audio_gate["pass"]:
            details = "; ".join(f["message"] for f in audio_gate["findings"][:4])
            raise ValueError(f"audio seam gate failed: {details}")
        _mux(tmp, movie, film, hashes, rows, timeout=timeout)
        receipt = media._check(film, movie, hashes)
        seams = _seams(stage, rows, film["fps"], timeout=timeout)
        for row in rows:
            project = _local(root, row["project"], ".json")
            current = plan(project, longform=True) if longform else plan(project)
            if (file_hash(project) != row["project_sha256"]
                    or media._hashes(media._sources(project, current)) != row["assets"]
                    or file_hash(stage / row["take"]) != row["final"]["sha256"]):
                raise ValueError(f"{row['id']}: chapter changed during assembly")
        if (file_hash(manifest) != hashes["manifest"] or ("audio" in spec
                and file_hash(_local(root, spec["audio"], ".wav")) != hashes["master"])):
            raise ValueError("manifest or soundtrack changed during assembly")
        report = {**receipt, "manifest": str(manifest), "chapters": rows,
                  "seams": seams, "audio_seams": audio_gate,
                  "output": movie.name, "sha256": file_hash(movie),
                  "audio": film.get("audio"), "pcm_samples": samples}
        (stage / "report.json").write_text(json.dumps(report, indent=2) + "\n",
                                           encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=_DEFAULT_TIMEOUT)
    parser.add_argument("--longform", action="store_true",
                        help="allow 256 shots and 60 minutes per chapter project")
    args = parser.parse_args()
    try:
        print(json.dumps(assemble(args.manifest, args.output, cache=args.cache,
                                  jobs=args.jobs, timeout=args.timeout,
                                  longform=args.longform)))
    except (OSError, ValueError, subprocess.SubprocessError, wave.Error, EOFError,
            KeyError, IndexError, ZeroDivisionError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
