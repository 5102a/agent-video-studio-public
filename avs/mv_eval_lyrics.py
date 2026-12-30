"""Frame-indexed compositing geometry, text and reading measurements."""

import math
import unicodedata
from itertools import combinations, pairwise

import numpy as np

from .mv_eval_flash import luma
from .mv_eval_l0 import union_length
from .mv_eval_score import atom, percentile


def area(rect):
    l, t, r, b = rect
    return max(0, r - l) * max(0, b - t)


def intersect(a, b):
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def union(rects):
    xs = sorted({x for r in rects for x in (r[0], r[2])})
    return sum(
        (b - a) * union_length((r[1], r[3]) for r in rects if r[0] <= a < r[2])
        for a, b in pairwise(xs)
    )


def normalize(text):
    return unicodedata.normalize("NFC", text)


def grapheme_count(line):
    # The frozen layout exports segmented clusters. Do not split ZWJ/combining sequences.
    if normalize("".join(line["graphemes"])) != normalize(line["text"]):
        return None
    return sum(
        any(
            not c.isspace() and not unicodedata.category(c).startswith("P")
            for c in normalize(cluster)
        )
        for cluster in line["graphemes"]
    )


class Lyrics:
    def __init__(self, log, bundle, raster=(1920, 1080)):
        self.log = log
        self.lines = {x["id"]: x for x in bundle["lyrics"]["lines"]}
        self.layouts = bundle["lyrics"]["layouts"]
        w, h = raster
        self.canvas = (0, 0, w, h)
        self.safe = (
            math.ceil(0.05 * w),
            math.ceil(0.08 * h),
            math.floor(0.95 * w),
            math.floor(0.88 * h),
        )
        self.ui = bundle["ui_regions"]
        self.protected = bundle["protected_regions"]
        self.seen = set()
        self.affected = set()
        self.read = {key: 0 for key in self.lines}
        self.last = {}
        self.jitter = []
        self.expected_pairs = 0
        self.contrast = []
        self.expected_text = 0
        self.areas = []
        self.overlap = self.cover = self.outside = 0
        self.issues = {}
        self.text_ok = True
        if not self.lines or self.layouts is None or not self.protected:
            log.pending("G06", "need target lines, exported geometry and a protected focus")
        if any(grapheme_count(line) is None for line in self.lines.values()):
            log.pending("G06", "grapheme export disagrees with target")

    def issue(self, code, ids, value, threshold, unit, t, end):
        self.affected.update(ids)
        if code == "E_LYR_TEXT":
            self.text_ok = False
        key = code, tuple(ids)
        if key in self.issues and self.issues[key]["end_ms"] >= math.floor(t):
            hit = self.issues[key]
            hit["end_ms"] = math.ceil(end)
            hit["value"] = max(value, hit["value"])
            self.log.intervals["G06", code].append((t, end))
            return
        self.log.add("G06", code, value, threshold, unit, t, end, asset=ids[0])
        self.issues[key] = self.log.events[-1]

    def frame(self, i, t, end, rgb, bg, grid):
        if self.layouts is None:
            return
        visible = [r for r in self.layouts if r["start_frame"] <= i < r["end_frame"]]
        blocks = {}
        painted = []
        cores = []
        active_ids = []
        for row in visible:
            key = row["line_id"]
            line = self.lines.get(key)
            glyphs = row["glyphs"] if row["alpha"] >= 0.5 else []
            rects = list(glyphs)
            if row["plate"] and row["plate_alpha"] >= 0.5:
                rects.append(row["plate"])
            if rects:
                blocks.setdefault(key, []).extend(rects)
                painted += rects
            if (
                not line
                or not (line["read_start_ms"] <= t < line["read_end_ms"])
                or normalize(row["text"]) != normalize(line["text"])
            ):
                self.issue("E_LYR_TEXT", [key], 1, 0, "line", t, end)
            if not glyphs or not line:
                continue
            active_ids.append(key)
            self.seen.add(key)
            count = grapheme_count(line)
            if count and len(glyphs) < count:
                self.issue("E_LYR_TEXT", [key], count - len(glyphs), 0, "glyphs", t, end)
            if grid is None:
                continue
            center = grid * 100 + 50
            if (
                count
                and len(glyphs) >= 0.9 * count
                and row["alpha"] >= 0.8
                and max(line["read_start_ms"], line["start_ms"] - 250)
                <= center
                < min(line["read_end_ms"], line["end_ms"] + 250)
            ):
                self.read[key] += 1
            residual = tuple(a - b for a, b in zip(row["baseline"], row["planned_baseline"]))
            if key in self.last and self.last[key][0] + 1 == grid:
                self.expected_pairs += 1
                self.jitter.append(math.dist(residual, self.last[key][1]) / self.canvas[3])
            self.last[key] = (grid, residual)
            if bg is None or row["alpha"] < 0.9:
                continue
            before = len(cores)
            for rect in glyphs:
                l, y, r, b = intersect(rect, self.canvas)
                if r - l <= 2 or b - y <= 2:
                    continue
                region = np.s_[y + 1 : b - 1, l + 1 : r - 1]
                fg, back = luma(rgb[region]), luma(bg[region])
                cores.append(
                    ((np.maximum(fg, back) + 0.05) / (np.minimum(fg, back) + 0.05)).ravel()
                )
            if len(cores) > before and all(np.all(c == 1) for c in cores[before:]):
                self.issue("E_LYR_TEXT", [key], 1, 0, "invisible line", t, end)
        for key, line in self.lines.items():
            if line["start_ms"] <= t < line["end_ms"] and key not in active_ids:
                self.issue("E_LYR_TEXT", [key], 1, 0, "line", t, end)
        if len(active_ids) != len(set(active_ids)):
            self.issue("E_LYR_TEXT", active_ids, 1, 0, "duplicate", t, end)
        bounds = {}
        for key, rects in blocks.items():
            bounds[key] = tuple(
                fn(r[k] for r in rects) for k, fn in enumerate((min, min, max, max))
            )
            for rect in rects:
                inside = intersect(rect, self.safe)
                overflow = (
                    area(rect) - area(inside) + sum(area(intersect(inside, u)) for u in self.ui)
                )
                self.outside = max(overflow, self.outside)
                if overflow:
                    self.issue("E_LYR_BOUNDS", [key], overflow, 0, "px", t, end)
        for (ka, a), (kb, b) in combinations(bounds.items(), 2):
            ratio = area(intersect(a, b)) / min(area(a), area(b))
            self.overlap = max(ratio, self.overlap)
            if ratio > 0.02:
                self.issue("E_LYR_OVERLAP", [ka, kb], ratio, 0.02, "ratio", t, end)
        for region in self.protected:
            if region["start_ms"] <= t < region["end_ms"]:
                zone = region["box"]
                hits = [intersect(zone, r) for r in painted if area(intersect(zone, r))]
                ratio = union(hits) / area(zone)
                self.cover = max(ratio, self.cover)
                if ratio > 0.05:
                    ids = [
                        key
                        for key, rects in blocks.items()
                        if any(area(intersect(zone, r)) for r in rects)
                    ]
                    self.issue("E_LYR_OCCLUDE", ids, ratio, 0.05, "ratio", t, end)
        if grid is not None:
            self.areas.append(
                union([intersect(r, self.canvas) for r in painted]) / area(self.canvas)
            )
            if active_ids:
                self.expected_text += 1
            if cores:
                self.contrast.append(float(np.percentile(np.concatenate(cores), 10)))

    def finish(self, tool):
        if self.layouts is not None:
            for key in self.lines.keys() - self.seen:
                line = self.lines[key]
                self.issue("E_LYR_TEXT", [key], 1, 0, "line", line["start_ms"], line["end_ms"])
            if self.affected and 5 * len(self.affected) >= len(self.lines):
                self.log.severe.add("G06")
        self.log.observed["G06"].update(
            overflow_px=self.outside,
            overlap_max=self.overlap,
            protected_max=self.cover,
            missing_lines=len(self.lines.keys() - self.seen),
            text_match=self.text_ok,
        )
        rates = []
        unreadable = False
        for key, line in self.lines.items():
            count = grapheme_count(line)
            if count and self.read[key]:
                rates.append(10 * count / self.read[key])
            elif count:
                unreadable = True
        cps = (
            {"unreadable": True}
            if unreadable and self.layouts is not None
            else percentile(rates, 90)
        )
        return [
            atom(
                "A09", percentile(self.contrast, 10), tool, len(self.contrast), self.expected_text
            ),
            atom("A10", cps, tool, len(self.lines) if unreadable else len(rates), len(self.lines)),
            atom("A11", percentile(self.jitter, 95), tool, len(self.jitter), self.expected_pairs),
            atom("U03", percentile(self.areas, 95), tool, len(self.areas), len(self.areas)),
        ]
