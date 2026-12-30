"""Full-resolution gates with a separate clean-frame stream for L1 features."""

from collections import defaultdict, deque
from contextlib import closing, nullcontext
from fractions import Fraction
from statistics import mean

import numpy as np

from .mv_eval_flash import ENCODED, Flash, luma
from .mv_eval_l0 import check_timing
from .mv_eval_lyrics import Lyrics, area, intersect
from .mv_eval_media import rgb_frames
from .mv_eval_motion import temporal
from .mv_eval_score import atom, percentile


def tv(a, b):
    return float(np.abs(a - b).sum() * 0.5)


def hist(rgb):
    bins = np.minimum((rgb * 4).astype(int), 3)
    ids = bins[..., 0] * 16 + bins[..., 1] * 4 + bins[..., 2]
    return np.bincount(ids.ravel(), minlength=64) / ids.size


def edge(y):
    if min(y.shape) < 3:
        return None
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(y, 1, mode="edge"), (3, 3))
    filtered = np.median(windows, axis=(2, 3))
    gradient = np.maximum(
        np.abs(np.diff(filtered, axis=0)[:, :-1]), np.abs(np.diff(filtered, axis=1)[:-1])
    )
    return float(np.percentile(gradient, 95))


def crop(rgb, box):
    x, y, u, v = box
    return rgb[y:v, x:u]


def area_mean(image, axis, count):
    """Integrate piecewise-constant pixels, including fractional edge weights."""
    rows = np.moveaxis(image, axis, 0)
    length = len(rows)
    index, remainder = np.divmod(np.arange(count + 1) * length, count)
    integral = np.empty((length + 1, *rows.shape[1:]), dtype=float)
    integral[0] = 0
    np.cumsum(rows, axis=0, dtype=float, out=integral[1:])
    samples = (
        integral[index] + rows[np.minimum(index, length - 1)] * (remainder / count)[:, None, None]
    )
    return np.moveaxis(np.diff(samples, axis=0) * (count / length), 0, axis)


def reduce_frame(rgb, box):
    view = crop(rgb, box)
    # Preserve square pixels and the same 6x6 integration kernel in portrait.
    if view.shape[:2] == (1920, 1080):
        return ENCODED[view].reshape(320, 6, 180, 6, 3).mean(axis=(1, 3))
    if view.shape[:2] == (1080, 1920):
        return ENCODED[view].reshape(180, 6, 320, 6, 3).mean(axis=(1, 3))
    w, h = (320, 180) if rgb.shape[1] >= rgb.shape[0] else (180, 320)
    return area_mean(area_mean(ENCODED[view], 1, w), 0, h).astype("f")


def small_region(frame, active, box):
    l, t, r, b = active
    x, y, u, v = intersect(active, box)
    if x >= u or y >= v:
        return None
    h, w = frame.shape[:2]
    return frame[
        (y - t) * h // (b - t) : int(np.ceil((v - t) * h / (b - t))),
        (x - l) * w // (r - l) : int(np.ceil((u - l) * w / (r - l))),
    ]


def spatial(bundle, samples, evidence):
    tool = bundle["protocol"]["tool_lock_id"]
    subjects, styles, edges, exposure, boxes = [], [], [], [], []
    expected = 0
    boards = {x["id"]: np.array(x["histogram"]) for x in bundle["style_boards"]}
    by_shot = defaultdict(list)
    for shot, t, rgb, y in samples:
        by_shot[shot["id"]].append(hist(rgb))
        exposure.append(float(np.mean((y <= 0.01) | (y >= 0.99))))
        active = bundle["active_box"]
        for sub in bundle["subject_refs"]:
            if sub["start_ms"] <= t < sub["end_ms"]:
                expected += 1
                region = small_region(rgb, active, sub["box"])
                if sub["confirmed_absent"]:
                    subjects.append(1.0)
                elif region is not None:
                    subjects.append(tv(hist(region), sub["reference"]))
        focus = next(
            (x["target"] for x in bundle["framing_targets"] if x["start_ms"] <= t < x["end_ms"]),
            None,
        )
        if focus:
            region = small_region(y, active, focus)
            if region is not None and (z := edge(region)) is not None:
                edges.append(z)
    for shot in bundle["shots"]:
        if shot["style_id"] in boards and by_shot[shot["id"]]:
            styles.append(tv(np.mean(by_shot[shot["id"]], axis=0), boards[shot["style_id"]]))
    for target in bundle["framing_targets"]:
        a, b = target["target"], target["actual"]
        if target["confirmed_absent"]:
            boxes.append(0.0)
        elif b and area(b) < 1920 * 1080:
            common = area(intersect(a, b))
            boxes.append(common / (area(a) + area(b) - common))
    evidence.update(subject_tv=subjects, style_tv=styles, edge=edges, exposure=exposure, iou=boxes)
    return [
        atom("A04", percentile(subjects, 90), tool, len(subjects), expected),
        atom("A05", mean(styles) if styles else None, tool, len(styles), len(bundle["shots"])),
        atom("A06", percentile(edges, 50), tool, len(edges), len(samples)),
        atom("A07", percentile(exposure, 90), tool, len(exposure), len(samples)),
        atom(
            "A08", mean(boxes) if boxes else None, tool, len(boxes), len(bundle["framing_targets"])
        ),
    ]


def _open_frames(log, kind, spans, openings, ends):
    # Coalesce adjacent candidates before splitting at waiver boundaries. Count a
    # partially approved frame once, even if multiple open spans touch it.
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    frames = set()
    for a, b in merged:
        unapproved = log.visual(kind, openings[a], ends[b - 1])
        for i in range(a, b):
            if any(start < ends[i] and end > openings[i] for start, end in unapproved):
                frames.add(i)
    return frames


def glitches(log, pts, black, mad, outer):
    from .mv_eval_audio import runs

    openings = [1000 * t for t in pts]
    ends = openings[1:] + [log.duration]
    black_runs = [(a, b) for a, b in runs(black) if b - a >= 2 or 0 < a and b < len(pts)]
    open_black = _open_frames(log, "black", black_runs, openings, ends)
    moving = [
        any(x["dynamic"] and x["start_ms"] <= t < x["end_ms"] for x in log.shots) for t in openings
    ]
    freeze_ms = 0
    for a, b in runs(
        [i > 0 and moving[i - 1] and moving[i] and v <= 0.002 for i, v in enumerate(mad)]
    ):
        # Each MAD value describes a pair. Include both the first frame of
        # the first pair and the entire last frame of the final pair.
        start, end = openings[a - 1], ends[b - 1]
        if end - start >= 800:
            freeze_ms += sum(r - l for l, r in log.visual("freeze", start, end))
    open_flashes = _open_frames(log, "flash_glitch", outer, openings, ends)
    log.observed["G03"].update(
        black_frames=sum(map(int, black)),
        mad=mad,
        unapproved_black_frames=len(open_black),
        freeze_ms=float(freeze_ms) if freeze_ms else 0,
        flash_glitches=sum(any(i in open_flashes for i in range(a, b)) for a, b in outer),
    )


def scan(log, bundle, path, clean, pts, ref, raster=(1920, 1080)):
    """Consume final and background streams in lockstep. Never preview suspect flashes."""
    evidence = {}
    lyrics = Lyrics(log, bundle, raster)
    flash = Flash()
    tool = bundle["protocol"]["tool_lock_id"]
    markers = set()
    original_repeats = set()
    previous_bg = None
    previous_mark = {}

    def nearest(ms):
        return min(range(len(pts)), key=lambda i: abs(pts[i] * 1000 - ms))

    cells = {nearest(t): i for i, t in enumerate(range(50, log.duration, 100))}
    midpoints = defaultdict(list)
    for shot in bundle["shots"]:
        for a in range(shot["start_ms"], shot["end_ms"], 500):
            t = Fraction(a + min(a + 500, shot["end_ms"]), 2)
            midpoints[nearest(t)].append((shot, t))
    black, mad, outer, thumbs, frames, samples = [], [], [], [], [], []
    history = deque(maxlen=3)
    candidates = set()
    prev_hist = None
    with (
        closing(rgb_frames(path, raster)) as full,
        closing(rgb_frames(clean, raster)) if clean else nullcontext(iter(())) as background,
    ):
        for i, t in enumerate(pts):
            frame = next(full, None)
            bg = next(background, None)
            if frame is None or (clean and bg is None):
                raise EOFError("frame count disagrees with evidence")
            if bg is not None and np.array_equal(previous_bg, bg):
                original_repeats.add(i)
            previous_bg = bg
            flash.frame(t, frame)
            for x in bundle["sync_anchors"]:
                if x["frame"] in (i, i + 1):
                    value = crop(frame, x["marker_box"]).mean(axis=(0, 1))
                    match = np.max(np.abs(value - x["marker_rgb"])) <= 10
                    if x["frame"] == i + 1:
                        previous_mark[x["id"]] = match
                    elif match and not previous_mark.get(x["id"]):
                        markers.add(x["id"])
            y = luma(crop(frame, bundle["active_box"]), ENCODED)
            black.append(bool(np.mean(y <= 0.05) >= 0.98))
            mad.append(float(np.abs(y - history[-1]).mean()) if history else 0.0)
            for k in (1, 2):
                if (
                    len(history) > k
                    and min(mad[i], mad[i - k]) >= 0.25
                    and np.abs(y - history[-k - 1]).mean() <= 0.05
                ):
                    outer.append((i - k, i))
            history.append(y)
            grid = cells.get(i)
            end = pts[i + 1] * 1000 if i + 1 < len(pts) else log.duration
            lyrics.frame(i, 1000 * t, end, frame, bg, grid)
            rgb = reduce_frame(bg if clean else frame, bundle["active_box"])
            small = 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]
            # Temporal matching uses a fixed 40 x 22 block grid.
            frames.append(small if raster[0] > raster[1] else small.T)
            if grid is not None:
                h, w = small.shape
                thumbs.append(rgb.reshape(h // 10, 10, w // 10, 10, 3).mean(axis=(1, 3)))
            for shot, at in midpoints[i]:
                samples.append((shot, at, rgb, small))
            current = (
                np.bincount(np.minimum((small * 32).astype(int), 31).ravel(), minlength=32)
                / small.size
            )
            if prev_hist is not None and tv(current, prev_hist) > 0.45:
                candidates.add(i)
            prev_hist = current
        if next(full, None) is not None or next(background, None) is not None:
            raise EOFError("unpaired presentation frames")
    flash.finish(log)
    glitches(log, pts, black, mad, outer)
    atoms = lyrics.finish(tool)
    evidence.update(
        contrast=lyrics.contrast, areas=lyrics.areas, read_cells=lyrics.read, jitter=lyrics.jitter
    )
    cuts = set()
    dissolves = set()
    for event in bundle["rendered_events"] or []:
        i = event["frame"]
        if event["kind"] == "dissolve":
            weights = event.get("weights", [])
            dissolves.update(range(i, i + len(weights)))
            i += next((k for k, w in enumerate(weights) if w >= 0.5), len(pts))
        if event["kind"] != "motion" and 0 < i < len(pts) and mad[i]:
            cuts.add(i)
    unlisted = candidates - cuts - dissolves
    if unlisted:
        log.observed["G01"]["unlisted_cut_candidates"] = sorted(unlisted)
    cuts.update(unlisted)
    peaks, temporal_atoms = temporal(
        bundle, pts, frames, cuts, dissolves, thumbs, ref, evidence, original_repeats
    )
    check_timing(log, bundle, pts, mad, peaks)
    if clean:
        atoms += temporal_atoms + spatial(bundle, samples, evidence)
    return markers, atoms, evidence
