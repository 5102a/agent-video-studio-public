"""Evidence ledger and exact-time gate decisions. All internal times are ms."""

import itertools
from collections import defaultdict
from fractions import Fraction
from math import ceil, floor, isfinite
from statistics import median


def union_length(intervals):
    end = total = 0
    for a, b in sorted(intervals):
        total += max(0, b - max(a, end))
        end = max(b, end)
    return total


class Ledger:
    def __init__(self, bundle):
        self.duration = bundle["protocol"]["target_duration_ms"]
        self.shots = bundle["shots"]
        self.exceptions = bundle["exceptions"]
        self.observed = {f"G{i:02}": {} for i in range(9)}
        self.events = []
        self.severe = set()
        self.intervals = defaultdict(list)
        if (
            union_length((x["start_ms"], x["end_ms"]) for x in self.exceptions)
            > 0.2 * self.duration
        ):
            self.observed["G03"]["warning"] = "review exceptions over 20 percent"

    def add(
        self,
        gate,
        code,
        value,
        threshold,
        unit,
        start=0,
        end=None,
        *,
        asset=None,
        whole=False,
        waiver=None,
    ):
        end = self.duration if end is None else end
        start = max(0, start)
        end = max(start + Fraction(1, 1000), end)
        scope = {
            "G02": "sync",
            "G05": "audio",
            "G06": "lyrics",
            "G07": "audio",
            "G08": "container",
        }.get(gate, "video")
        if asset is None:
            asset = (
                "master"
                if end - start >= self.duration
                else next(
                    (x["id"] for x in self.shots if x["start_ms"] <= start < x["end_ms"]), scope
                )
            )
        if isinstance(value, Fraction):
            value = float(value)
        event = {
            "id": f"hit-{len(self.events) + 1}",
            "check_id": gate,
            "code": code,
            "start_ms": floor(start),
            "end_ms": ceil(end),
            "scope": scope,
            "asset_id": asset,
            "value": value,
            "threshold": threshold,
            "unit": unit,
            "evidence_id": "qc-" + gate,
            "disposition": "waived" if waiver else "open",
            "exception_id": waiver,
        }
        self.events.append(event)
        if not waiver and code != "E_EVIDENCE":
            if whole:
                self.severe.add(gate)
            elif gate != "G07":
                self.intervals[gate, code].append((start, end))

    def pending(self, gate, why):
        self.add(gate, "E_EVIDENCE", why, "verified", "evidence")
        if gate == "G04" and gate not in self.severe:
            self.observed[gate]["area_review"] = "pending"

    def visual(self, kind, start, end):
        """Log each disposition and return the open spans before rounding to ms."""
        # Split partial overlaps so an approval cannot mask an adjacent defect.
        points = {start, end}
        windows = []
        for x in self.exceptions:
            if x["type"] == kind:
                a = max(x["start_ms"], start)
                b = min(x["end_ms"], x["start_ms"] + x["limit_ms"], end)
                if a < b:
                    points.update((a, b))
                    windows.append((a, b, x["id"]))
        ordered = sorted(points)
        unapproved = []
        for a, b in itertools.pairwise(ordered):
            waiver = next((key for l, r, key in windows if l <= a and b <= r), None)
            if waiver is None:
                unapproved.append((a, b))
            threshold = {"black": 1000, "freeze": 2000, "flash_glitch": float("inf")}[kind]
            self.add(
                "G03",
                "E_" + kind.upper(),
                b - a,
                {"freeze": 800, "black": 0, "flash_glitch": 0}[kind],
                "ms",
                a,
                b,
                whole=b - a >= threshold,
                waiver=waiver,
            )
        return unapproved

    def finish(self):
        for (gate, code), ranges in self.intervals.items():
            shots = {
                x["id"]
                for x in self.shots
                if any(a < x["end_ms"] and b > x["start_ms"] for a, b in ranges)
            }
            if len(shots) >= 3 or 10 * union_length(ranges) >= self.duration:
                self.severe.add(gate)
        checks = []
        for gate, observed in self.observed.items():
            codes = sorted(
                {
                    x["code"]
                    for x in self.events
                    if x["check_id"] == gate and x["disposition"] == "open"
                }
            )
            if gate in self.severe:
                action = "whole_fail"
            elif set(codes) - {"E_EVIDENCE"}:
                action = "rework"
            else:
                action = "hold" if codes else "none"
            result = {"none": "pass", "hold": None}.get(action, "fail")
            checks.append(
                {
                    "id": gate,
                    "action": action,
                    "result": result,
                    "error_codes": codes,
                    "observed": observed,
                    "evidence_id": "qc-" + gate,
                }
            )
        worst = max(
            checks, key=lambda x: ("none", "hold", "rework", "whole_fail").index(x["action"])
        )
        return {
            "status": "pending" if worst["result"] is None else "complete",
            "result": worst["result"],
            "action": worst["action"],
            "checks": checks,
            "events": self.events,
        }


def check_timing(log, bundle, pts, changes, peaks):
    # pts in seconds, changes indexed by the incoming frame
    observed = log.observed["G01"]
    targets = bundle["required_cuts"] + bundle["required_motion"]
    motion_ids = {x["id"] for x in bundle["required_motion"]}
    if not targets or not bundle["beats"] or bundle["rendered_events"] is None:
        log.pending("G01", "need beat grid, target events and actual render log")
        observed["required"] = len(targets)
        return
    actual = {}
    unavailable = set()
    for event in bundle["rendered_events"] or []:
        is_motion = event["kind"] == "motion"
        if is_motion != (event["id"] in motion_ids):
            continue
        i = event["frame"]
        if event["kind"] == "dissolve":
            weights = event.get("weights", [])
            if not weights:
                log.pending("G01", "missing dissolve weights")
                unavailable.add(event["id"])
                continue
            cross = next((k for k, w in enumerate(weights) if w >= 0.5), None)
            if cross is None:
                continue
            i += cross
        if not 0 < i < len(pts) or not changes[i]:
            continue
        if not is_motion or i in peaks:
            actual[event["id"]] = pts[i]
    missing = over = 0
    errors = {}
    system = False
    for x in targets:
        if x["id"] in unavailable:
            continue
        motion = x["id"] in motion_ids
        target = 1000 * Fraction(x["beat_time"]) + Fraction(str(x["design_offset_ms"]))
        t = actual.get(x["id"])
        err = 1000 * t - target if t is not None else None
        errors[x["id"]] = str(err) if err is not None else None
        if err is None or abs(err) > 80:
            if err is None:
                missing += 1
                system |= x["is_climax"] and not motion
            else:
                over += 1
            start = target if err is None else 1000 * t
            code = "E_MOTION_80" if motion else ("E_CUT_MISS" if err is None else "E_CUT_80")
            log.add(
                "G01",
                code,
                err if err is not None else "missing",
                80,
                "ms",
                start,
                start + 1,
                asset=x["shot_id"],
            )
    if system or (missing + over >= 3 and 4 * (missing + over) >= len(targets)):
        log.add(
            "G01", "E_CUT_SYSTEM", missing + over, "climax or >=3 and >=25%", "events", whole=True
        )
    observed.update(
        required=len(targets),
        missing=missing,
        over_80=over,
        errors_ms=errors,
        max_abs_ms=max(
            (abs(float(Fraction(x))) for x in errors.values() if x is not None), default=None
        ),
    )


def sync_decision(log, times, residuals):
    if (
        len(times) < 3
        or times[-1] - times[0] < Fraction(log.duration, 1250)
        or any(not 0 < b - a <= 5 for a, b in itertools.pairwise(times))
    ):
        log.pending("G02", "need three independent anchors spanning 80%, gaps <=5 s")
        return
    mean = sum(times) / len(times)
    drift = abs(
        sum((t - mean) * d for t, d in zip(times, residuals)) / sum((t - mean) ** 2 for t in times)
    ) * (times[-1] - times[0])
    bad = [abs(d) > 40 for d in residuals]
    for t, d, exceeded in zip(times, residuals, bad):
        if exceeded:
            log.add("G02", "E_AV_LOCAL", d, 40, "ms", t * 1000, t * 1000 + 1)
    center = median(residuals)
    if abs(center) > 40 or any(a and b for a, b in itertools.pairwise(bad)):
        log.add(
            "G02",
            "E_AV_OFFSET",
            center if abs(center) > 40 else "consecutive",
            40,
            "ms",
            whole=True,
        )
    if drift > 40:
        log.add("G02", "E_AV_DRIFT", drift, 40, "ms", whole=True)
    log.observed["G02"].update(
        anchor_times_s=list(map(float, times)),
        residual_ms=list(map(float, residuals)),
        drift_ms=float(drift),
        lip_required=False,
    )


def loudness(log, integrated, short, peaks):
    valid = integrated is not None and isfinite(integrated)
    peak = max(peaks, default=None)
    if integrated is not None and not valid or any(not isfinite(x) for x in peaks + short):
        log.add("G07", "E_AUDIO_MASTER", "nonfinite", "finite", "meter", whole=True)
        return
    if not valid or len(peaks) < 2 or not short:
        log.pending("G07", "incomplete R128 windows or channels")
    if valid and not -15 <= integrated <= -13:
        log.add("G07", "E_LUFS_I", integrated, "[-15,-13]", "LUFS")
    if short and max(short) > -9:
        log.add("G07", "E_LUFS_S", max(short), -9, "LUFS")
    if peak is not None and peak > -2:
        log.add("G07", "E_TRUE_PEAK", peak, -2, "dBTP")
    if (valid and abs(integrated + 14) > 6) or (peak is not None and peak >= 0):
        log.add(
            "G07",
            "E_AUDIO_MASTER",
            f"I={integrated}, TP={peak}",
            "|I+14|<=6 and TP<0",
            "master",
            whole=True,
        )
    log.observed["G07"].update(
        i_lufs=integrated,
        s_max_lufs=max(short, default=None),
        tp_dbtp=peak,
        short_lufs=short,
        channel_tp_dbtp=peaks,
    )
