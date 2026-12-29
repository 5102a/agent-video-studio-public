"""Exhaustive motion compensation and temporal features on clean 320x180 frames."""

import itertools
from fractions import Fraction
from statistics import median

import numpy as np

from .mv_eval_score import atom, match_events, percentile

OFFSETS = sorted(
    ((dy, dx) for dy in range(-4, 5) for dx in range(-4, 5)),
    key=lambda p: (p[0] ** 2 + p[1] ** 2, p),
)
DY, DX = np.array(OFFSETS).T
Y, X = np.indices((22, 40)).reshape(2, -1) * 8


def search(source, dest, ys, xs):
    """Offsets are ordered to resolve ties by length and then (dy, dx)."""
    ref = source[ys, xs]
    best = np.full(len(ys), np.inf)
    choice = np.zeros(len(ys), int)
    for k, (dy, dx) in enumerate(OFFSETS):
        y, x = ys + dy, xs + dx
        valid = (y >= 0) & (x >= 0) & (y < dest.shape[0]) & (x < dest.shape[1])
        err = np.abs(ref[valid] - dest[y[valid], x[valid]]).mean(axis=(1, 2))
        idx = np.flatnonzero(valid)[err < best[valid]]
        choice[idx] = k
        best[valid] = np.minimum(best[valid], err)
    return DY[choice], DX[choice]


def warp(current, other, mask=None, *, exact_repeat=None):
    src, dst = (np.lib.stride_tricks.sliding_window_view(x, (8, 8)) for x in (current, other))
    valid = np.ones(len(Y), bool)
    if mask is not None:
        valid &= (
            np.lib.stride_tricks.sliding_window_view(mask, (8, 8))[Y, X].mean(axis=(1, 2)) <= 0.20
        )
    if exact_repeat or (exact_repeat is None and np.array_equal(current, other)):
        return valid, np.zeros(len(Y)), src[Y, X]
    dy, dx = search(src, dst, Y, X)
    matched = dst[Y + dy, X + dx]
    valid &= matched.std(axis=(1, 2)) >= 0.02
    ry, rx = search(dst, src, (Y + dy)[valid], (X + dx)[valid])
    valid[valid] = np.hypot((dy[valid] + ry), (dx[valid] + rx)) <= 1
    return valid, np.hypot(dy, dx), matched


def motion(frames, excluded, repeats):
    values = [None] * len(frames)
    residuals = {}
    uncertain = []
    for i, y in enumerate(frames):
        if not i or i in excluded:
            continue
        valid, lengths, prev = warp(y, frames[i - 1], exact_repeat=i in repeats)
        uncertain.append(int((~valid).sum()))
        if valid.mean() < 0.10:
            continue
        values[i] = float(np.percentile(lengths[valid], 75))
        if i + 1 < len(frames):
            forward, _, nxt = warp(y, frames[i + 1], exact_repeat=i + 1 in repeats)
            both = valid & forward
            if both.mean() >= 0.10:
                src = np.lib.stride_tricks.sliding_window_view(y, (8, 8))[Y[both], X[both]]
                residuals[i] = float(np.abs(src - (prev[both] + nxt[both]) * 0.5).mean())
    smooth = [None] * len(frames)
    for i in range(1, len(frames) - 1):
        window = values[i - 1 : i + 2]
        if None not in window:
            smooth[i] = median(window)
    return smooth, residuals, uncertain


def onsets(smooth, pts, cuts):
    diff = [0] + [
        max(0, b - a) if a is not None and b is not None else 0
        for a, b in itertools.pairwise(smooth)
    ]
    candidates = [
        i
        for i in range(1, len(diff) - 1)
        if diff[i] >= 0.5 and diff[i - 1] < diff[i] >= diff[i + 1]
    ]
    selected = []
    for i in sorted(candidates, key=lambda i: (-diff[i], pts[i])):
        if all(abs(pts[i] - pts[j]) >= Fraction(1, 5) for j in selected):
            selected.append(i)
    return sorted(i for i in selected if all(abs(pts[i] - pts[j]) * 1000 > 80 for j in cuts))


def energy(v, a, expected):
    if len(v) < 50 or len(v) < 0.8 * expected:
        return None, "insufficient common cells"
    x, y = (np.clip(values, *np.percentile(values, [5, 95])) for values in (v, a))
    if np.ptp(x) == 0:
        return 0, "constant_motion"
    if np.ptp(y) == 0:
        return None, "constant_audio"
    return float(np.clip(np.corrcoef(x, y)[0, 1], -1, 1)), None


def repeat(thumbnails, dynamic):
    return [
        int(
            any(
                np.abs(frame - thumbnails[k]).mean() < 0.01
                for k in range(i - 20, i - 4)
                if dynamic[k]
            )
        )
        for i, frame in enumerate(thumbnails)
        if i >= 20 and dynamic[i]
    ]


def temporal(bundle, pts, frames, cuts, dissolves, thumbs, ref, evidence, repeats):
    tool = bundle["protocol"]["tool_lock_id"]
    excluded = {i + d for i in cuts | dissolves for d in range(-2, 3)}
    smooth, residuals, uncertain = motion(frames, excluded, repeats)
    peaks = onsets(smooth, pts, cuts)
    match = match_events(
        [(pts[i], "cut") for i in cuts] + [(pts[i], "motion") for i in peaks],
        bundle["music_accents"],
    )
    grid = [[] for _ in thumbs]
    for t, value in zip(pts, smooth):
        if value is not None and 0 <= int(t * 10) < len(grid):
            grid[int(t * 10)].append(value)
    motion_cells = [sum(g) / len(g) if g else None for g in grid]
    dynamic = [
        any(s["dynamic"] and s["start_ms"] <= 100 * i + 50 < s["end_ms"] for s in bundle["shots"])
        for i in range(len(grid))
    ]
    active = [int(v is not None and v >= 0.5) for v, d in zip(motion_cells, dynamic) if d]
    rpt = repeat(thumbs, dynamic)
    v, a = [], []
    for i, value in enumerate(motion_cells):
        if value is not None and (i + 1) * 4800 <= len(ref):
            rms = float(np.sqrt(np.mean(ref[i * 4800 : (i + 1) * 4800] ** 2)))
            a.append(float(20 * np.log10(max(rms, 1e-6))))
            v.append(value)
    r, reason = energy(v, a, len(grid))
    indices = [
        i
        for i in range(1, len(frames) - 1)
        if i not in excluded
        and not any(
            x["type"] == "lighting" and x["start_ms"] <= pts[i] * 1000 < x["end_ms"]
            for x in bundle["exceptions"]
        )
    ]
    residual = [residuals[i] for i in indices if i in residuals]
    evidence.update(
        motion=smooth,
        motion_cells=motion_cells,
        energy_db=a,
        energy_status=reason or "ok",
        uncertain_blocks=uncertain,
        residual=residual,
        repeats=rpt,
        active=active,
        cut_frames=sorted(cuts),
        motion_frames=peaks,
    )
    return peaks, [
        atom("A01", match, tool, len(bundle["music_accents"]), len(bundle["music_accents"])),
        atom("A02", r, tool, len(v), len(grid), reason),
        atom("A03", percentile(residual, 95), tool, len(residual), len(indices)),
        atom("U01", sum(active) / len(active) if active else None, tool, len(active), len(active)),
        atom("U02", sum(rpt) / len(rpt) if rpt else None, tool, len(rpt), len(rpt)),
    ]
