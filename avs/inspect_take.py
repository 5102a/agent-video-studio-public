"""Collect local advisory evidence for independent review of an AVS take."""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from operator import sub
from pathlib import Path

from . import budget, media, plan, review
from .cache import file_hash
from .director import _read
from .project import _fields, _id, _longform, _number

SIDE = 48
LIMIT = 12000
LONGFORM_LIMIT = 432000
THRESHOLDS = {
    "low_motion_mad": 0.5, "flash_step_mad": 32, "flash_return_mad": 8,
    "loop_ssim_drop": 0.08, "safe_margin": 0.05, "min_text_seconds": 1,
    "tolerance_lu": 1, "max_dbtp": -1,
}


def _decode(movie, *args):
    return media._run("ffmpeg", "-nostdin", "-xerror", "-protocol_whitelist", "file",
                      "-f", "mov", "-i", movie, *args)



def _scan_frames(stream, doc, want_loop):
    """Consume a 48x48 gray frame iterator with bounded O(1) frame memory."""
    count = doc["frames"]
    shots = doc["shots"]
    size = SIDE * SIDE
    progress = [
        {"total": 0.0, "count": 0, "peak": None, "flashes": []} for _ in shots
    ]
    first0 = first1 = None
    prev2 = prev = None
    step_prev = None
    step_shot = flash_shot = 0
    frames_seen = 0
    for index, current in enumerate(stream):
        if index >= count:
            raise ValueError("unexpected extra frames")
        if len(current) != size:
            raise ValueError("incomplete frame decode")
        frames_seen += 1
        if index == 0:
            first0 = current
        else:
            if index == 1:
                first1 = current
            step = _mad(prev, current)
            while step_shot < len(shots) and index >= shots[step_shot]["end"]:
                step_shot += 1
            if (step_shot < len(shots)
                    and shots[step_shot]["start"] < index < shots[step_shot]["end"]):
                item = progress[step_shot]
                item["total"] += step
                item["count"] += 1
                item["peak"] = step if item["peak"] is None else max(item["peak"], step)
            if index >= 2:
                center = index - 1
                while flash_shot < len(shots) and center >= shots[flash_shot]["end"]:
                    flash_shot += 1
                if (flash_shot < len(shots)
                        and shots[flash_shot]["start"] <= center < shots[flash_shot]["end"]):
                    into, out = step_prev, step
                    if min(into, out) >= THRESHOLDS["flash_step_mad"]:
                        back = _mad(prev2, current)
                        if back <= THRESHOLDS["flash_return_mad"]:
                            progress[flash_shot]["flashes"].append({
                                "frame": center, "into": into,
                                "out": out, "return": back,
                            })
            step_prev = step
        prev2, prev = prev, current
    if frames_seen != count:
        raise ValueError("incomplete frame decode")
    motion = []
    for shot, item in zip(shots, progress, strict=True):
        mean = item["total"] / item["count"] if item["count"] else None
        motion.append({
            "shot": shot["id"], "start": shot["start"], "end": shot["end"],
            "mean_mad": mean, "peak_mad": item["peak"],
            "low_motion": None if mean is None else mean < THRESHOLDS["low_motion_mad"],
            "flashes": item["flashes"],
        })
    seam = (_loop([first0, first1, prev2, prev])
            if want_loop and count >= 3 else None)
    return motion, seam


def _scan(movie, doc, want_loop):
    """Decode one frame at a time and keep only bounded scalar motion state."""
    count = doc["frames"]
    binary = shutil.which("ffmpeg")
    if not binary:
        raise ValueError("ffmpeg not found on PATH")
    size = SIDE * SIDE
    timeout = media._active_timeout()
    command = [
        binary, "-v", "error", "-nostdin", "-xerror", "-protocol_whitelist", "file",
        "-f", "mov", "-i", str(movie), "-map", "0:v:0",
        "-vf", f"scale={SIDE}:{SIDE}:flags=area", "-fps_mode", "passthrough",
        "-frames:v", str(count), "-pix_fmt", "gray", "-f", "rawvideo", "-",
    ]
    timed_out = threading.Event()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=errors, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def expire():
            timed_out.set()
            process.kill()

        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        incomplete = False
        extra = b""
        motion = seam = None
        try:
            def _iter_frames():
                nonlocal incomplete
                for _ in range(count):
                    chunks = []
                    remaining = size
                    while remaining:
                        chunk = process.stdout.read(remaining)
                        if not chunk:
                            break
                        chunks.append(chunk)
                        remaining -= len(chunk)
                    current = b"".join(chunks)
                    if len(current) != size:
                        incomplete = True
                        return
                    yield current

            try:
                motion, seam = _scan_frames(_iter_frames(), doc, want_loop)
            except ValueError as exc:
                if str(exc) != "incomplete frame decode":
                    raise
                incomplete = True
            if not incomplete:
                extra = process.stdout.read(1)
            process.stdout.close()
            process.wait()
        finally:
            timer.cancel()
            if process.stdout is not None and not process.stdout.closed:
                process.stdout.close()
            if process.poll() is None:
                process.kill()
                process.wait()
        if timed_out.is_set():
            raise subprocess.TimeoutExpired(command, timeout)
        errors.seek(0)
        stderr = errors.read()
        if process.returncode or stderr:
            detail = stderr.decode("utf-8", "replace")[-1200:]
            raise ValueError(f"ffmpeg: {detail}")
        if incomplete:
            raise ValueError("incomplete frame decode")
        if extra:
            raise ValueError("unexpected extra frames")
    return motion, seam


def _ssim(a, b):
    # Non-overlapping 8x8 luma windows with population moments.
    scores = []
    for y in range(0, SIDE, 8):
        for x in range(0, SIDE, 8):
            indices = [(y + j) * SIDE + x + i for j in range(8) for i in range(8)]
            u, v = [a[k] for k in indices], [b[k] for k in indices]
            m, n = sum(u) / 64, sum(v) / 64
            var = sum(p*p + q*q for p, q in zip(u, v)) / 64 - m*m - n*n
            cov = sum(p*q for p, q in zip(u, v)) / 64 - m*n
            c1, c2 = (255 * .01)**2, (255 * .03)**2
            scores.append((2*m*n + c1) * (2*cov + c2) / ((m*m + n*n + c1) * (var + c2)))
    return sum(scores) / len(scores)


def _loop(frames):
    last = _ssim(frames[-2], frames[-1])
    first = _ssim(frames[0], frames[1])
    seam = _ssim(frames[-1], frames[0])
    drop = min(first, last) - seam
    return {"last_step_ssim": last, "first_step_ssim": first, "seam_ssim": seam,
            "drop": drop, "flagged": drop > THRESHOLDS["loop_ssim_drop"]}


def _mad(a, b):
    if a == b:
        return 0.0
    return sum(map(abs, map(sub, a, b))) / len(a)


def _motion(shot, frames):
    start, end = shot["start"], shot["end"]
    steps = [_mad(frames[i-1], frames[i]) for i in range(start + 1, end)]
    mean = sum(steps) / len(steps) if steps else None
    flashes = []
    for i in range(max(start, 1), min(end, len(frames) - 1)):
        # Include cut-adjacent outliers, but require a return to the prior image.
        if start < i < end - 1:
            into, out = steps[i-start-1], steps[i-start]
        else:
            into, out = _mad(frames[i-1], frames[i]), _mad(frames[i], frames[i+1])
        if min(into, out) >= THRESHOLDS["flash_step_mad"]:
            back = _mad(frames[i-1], frames[i+1])
            if back <= THRESHOLDS["flash_return_mad"]:
                flashes.append({"frame": i, "into": into, "out": out, "return": back})
    return {"shot": shot["id"], "start": start, "end": end, "mean_mad": mean,
            "peak_mad": max(steps, default=None),
            "low_motion": None if mean is None else mean < THRESHOLDS["low_motion_mad"],
            "flashes": flashes}


def _text(doc, path):
    shots = {s["id"]: s for s in doc["shots"]}
    records = []

    def record(kind, item, flags):
        seconds = (item["end"] - item["start"]) / doc["fps"]
        if seconds < THRESHOLDS["min_text_seconds"]:
            flags.append("short")
        records.append({"kind": kind, **item, "seconds": seconds, "flags": flags})

    for shot in shots.values():
        if "caption" in shot:
            record("caption", {"shot": shot["id"], "start": shot["start"],
                               "end": shot["end"]}, [])
    if not os.path.lexists(path):
        return records
    if not path.is_file() or path.resolve().parent != path.parent.resolve():
        raise ValueError("expected a local text file beside the project")
    data = _read(path)
    _fields(data, {"boxes"}, set(), "text")
    boxes = data["boxes"]
    if not isinstance(boxes, list) or not 1 <= len(boxes) <= 4096:
        raise ValueError("expected 1..4096 text boxes")
    for box in boxes:
        _fields(box, {"shot", "start", "end", "x", "y", "width", "height"}, set(), "box")
        shot = shots.get(_id(box["shot"]))
        if shot is None:
            raise ValueError("unknown text shot")
        start = _number(box["start"], shot["start"], shot["end"] - 1, "start")
        _number(box["end"], start + 1, shot["end"], "end")
        flags = []
        for axis, size in (("x", "width"), ("y", "height")):
            pos = _number(box[axis], -65536, 65536, axis)
            edge = pos + _number(box[size], 1, 65536, size)
            gap = min(pos, doc[size] - edge)
            if gap < 0:
                flags.append("overflow_" + axis)
            if gap < doc[size] * THRESHOLDS["safe_margin"]:
                flags.append("unsafe_" + axis)
        record("box", box, flags)
    return records


def _audio(movie, target):
    # Pad by one metadata interval to expose true peaks in the last partial block.
    data = _decode(movie, "-map", "0:a:0", "-af",
                   "apad=pad_dur=0.1,ebur128=metadata=1:peak=true,ametadata=mode=print:file=-",
                   "-f", "null", "-")
    values = re.findall(rb"(?m)^lavfi\.r128\.I=([-\d.]+)", data)
    peaks = re.findall(rb"(?m)^lavfi\.r128\.true_peaks_ch\d+=([\d.]+)", data)
    if not values or not peaks:
        raise ValueError("missing ebur128 metadata")
    # Ignore the last (padded) integrated measurement and the below-gate sentinel.
    level = float(values[-2]) if len(values) >= 5 else None
    if level is not None and level <= -70:
        level = None
    peak = max(map(float, peaks))
    dbtp = 20 * math.log10(peak) if peak else None
    return {"integrated_lufs": level, "target_lufs": target, "true_peak_dbtp": dbtp,
            "off_target": None if level is None or target is None else
            abs(level - target) > THRESHOLDS["tolerance_lu"],
            "high_peak": None if dbtp is None else dbtp > THRESHOLDS["max_dbtp"]}


def _feed(movie, shots):
    samples = [{"shot": s["id"], "frame": (s["start"] + s["end"]) // 2} for s in shots]
    select = media._select_frames(s["frame"] for s in samples)
    cols = min(len(samples), 8)
    rows = math.ceil(len(samples) / cols)
    filters = (f"select='{select}',scale=180:180:force_original_aspect_ratio=decrease:"
               "force_divisible_by=2,setsar=1,pad=180:180:(ow-iw)/2:(oh-ih)/2,"
               f"tile={cols}x{rows}:nb_frames={len(samples)}:padding=4:color=gray")
    jpeg = _decode(movie, "-map", "0:v:0", "-vf", filters, "-frames:v", "1",
                   "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe", "-")
    if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
        raise ValueError("incomplete feed sheet")
    return {"file": "feed.jpg", "columns": cols, "samples": samples}, jpeg


def inspect_take(project: Path, movie: Path, output: Path, *, loop=False, lufs=None,
                 longform=False) -> dict:
    """Write a new evidence directory, never a creative approval.

    The composite disk/memory start gate always runs before decoding the take or
    creating the output directory; a shortfall or an unsafe path raises BudgetError.
    """
    return _inspect(project, movie, output, loop=loop, lufs=lufs, longform=longform)


def _inspect(project, movie, output, *, loop, lufs, reviewed=None, longform=False):
    longform = _longform(longform)
    if type(loop) is not bool or (lufs is not None and
                                 (type(lufs) not in (int, float) or not -70 <= lufs <= 0)):
        raise ValueError("expected boolean loop and optional target in -70..0 LUFS")
    project, movie, output = Path(project), Path(movie).resolve(strict=True), Path(output)
    if os.path.lexists(output):
        raise FileExistsError(output)
    doc = plan(project, longform=True) if longform else plan(project)
    limit = LONGFORM_LIMIT if longform else LIMIT
    if doc["frames"] > limit:
        raise ValueError(f"inspect up to {limit} frames per take")
    budget.require_start_budget(
        budget.existing_budget_anchor(output),
        width=doc["width"], height=doc["height"], fps=doc["fps"],
        frames=doc["frames"],
        audio_seconds=doc["frames"] / doc["fps"] if "audio" in doc else 0,
        jobs=1, cache_enabled=False, stage="inspect_take",
    )
    text = _text(doc, project.with_suffix(".text.json"))
    digest = file_hash(movie)
    if reviewed is None:
        result = review(project, movie, longform=True) if longform else review(project, movie)
    else:
        # Only editorial supplies a just-completed review. The take was renamed
        # during publication, so validate its bytes and sources at the new path.
        expected, verdict = reviewed
        if digest != expected or media._hashes(media._sources(project, doc)) != verdict["assets"]:
            raise ValueError("reviewed media changed before inspection")
        result = {**verdict, "output": str(movie)}
    if media._stamp(doc, result["assets"]) != result["plan"]:
        raise ValueError("project changed during inspection")

    motion, seam = _scan(movie, doc, loop)
    feed, jpeg = _feed(movie, doc["shots"])
    audio = _audio(movie, lufs) if "audio" in doc else None
    unchecked = ["creative verdict", "real-time playback and listening",
                 "actual glyph bounds and legibility", "first and final frame flash"]
    if not any(r["kind"] == "box" for r in text):
        unchecked.append("text geometry: no boxes")
    if seam is None:
        unchecked.append("loop: fewer than three frames" if loop else "loop: not requested")
    for row in motion:
        if row["mean_mad"] is None:
            unchecked.append(f"motion: single frame in {row['shot']}")
    if audio is None:
        unchecked.append("audio: no track")
    else:
        if audio["integrated_lufs"] is None:
            unchecked.append("integrated loudness: short or below gate")
        if audio["true_peak_dbtp"] is None:
            unchecked.append("true peak: below meter resolution")
        if lufs is None:
            unchecked.append("loudness comparison: no target")

    current = plan(project, longform=True) if longform else plan(project)
    if (file_hash(movie) != digest or current != doc
            or _text(doc, project.with_suffix(".text.json")) != text):
        raise ValueError("inputs changed during inspection")
    report = {"sha256": digest, "review": result, "thresholds": dict(THRESHOLDS),
              "motion": motion, "loop": seam, "feed": feed, "text": text, "audio": audio,
              "unchecked": unchecked, "creative_review": "pending"}
    template = {"fingerprint": None, "reviews": {
        digest: {"verdict": "hold", "shots": [], "reason": ""}}}
    files = {"feed.jpg": jpeg}
    for name, item in (("report.json", report), ("critique.template.json", template)):
        files[name] = json.dumps(item, indent=2, allow_nan=False).encode()
    output.mkdir(parents=True)
    for name, data in files.items():
        with (output / name).open("xb") as stream:
            stream.write(data)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("movie", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--lufs", type=float)
    parser.add_argument("--longform", action="store_true",
                        help="allow up to 432000 frames and stream 48x48 gray decode")
    args = parser.parse_args()
    try:
        report = inspect_take(**vars(args))
    except (ValueError, OSError, subprocess.SubprocessError, RecursionError,
            KeyError, IndexError, ZeroDivisionError) as exc:
        parser.exit(1, f"inspection failed: {exc}\n")
    print(json.dumps(report, allow_nan=False))


if __name__ == "__main__":
    main()
