"""Stage 1 scoring. All mappings operate on unrounded measurements."""

from fractions import Fraction
from math import exp, floor
from statistics import median

from .mv_eval_contracts import costs

WEIGHTS = {"R": 0.25, "E": 0.15, "T": 0.2, "V": 0.2, "L": 0.2}
QUALITY = [f"A{i:02}" for i in range(1, 12)] + ["U01", "U02", "U03"]


def up(x, a, b):
    return 100 * min(1, max(0, (x - a) / (b - a)))


def down(x, a, b):
    return 100 - up(x, a, b)


def band(x, a, b, c, d):
    return min(up(x, a, b), down(x, c, d))


def percentile(values, q):
    if not values:
        return None
    values = sorted(values)
    pos = (len(values) - 1) * q / 100
    i = floor(pos)
    return float(values[i] + (values[min(i + 1, len(values) - 1)] - values[i]) * (pos - i))


MAP = {
    "A01": lambda x: 200 * x["weight_sum"] / (x["events"] + x["targets"]),
    "A02": lambda x: up(x, 0, 0.60),
    "A03": lambda x: down(x, 0.01, 0.06),
    "A04": lambda x: down(x, 0.05, 0.35),
    "A05": lambda x: down(x, 0.05, 0.45),
    "A06": lambda x: band(x, 0.02, 0.10, 0.20, 0.35),
    "A07": lambda x: down(x, 0.02, 0.22),
    "A08": lambda x: up(x, 0.35, 0.85),
    "A09": lambda x: up(x, 2, 4.5),
    "A10": lambda x: 0 if isinstance(x, dict) else down(x, 6, 12),
    "A11": lambda x: down(x, 0.002, 0.012),
    "U01": lambda x: up(x, 0.10, 0.40),
    "U02": lambda x: down(x, 0.30, 0.80),
    "U03": lambda x: down(x, 0.18, 0.35),
}


def atom(key, raw, tool, valid=1, expected=1, reason=None, score=None):
    if not expected or valid < 0.8 * expected:
        raw = None
    if raw is not None and key in MAP:
        score = MAP[key](raw)
    row = {
        "id": key,
        "raw_value": raw,
        "normalized_0_100": score,
        "tool_version": tool,
        "category_offline_or_vlm": "offline",
        "valid": valid,
        "expected": expected,
    }
    if score is None:
        row["missing_reason"] = reason or (
            "empty denominator" if not expected else "insufficient coverage or evidence"
        )
    return row


def aggregate(atoms):
    scores = {x["id"]: x["normalized_0_100"] for x in atoms}
    if any(scores.get(k) is None for k in QUALITY):
        return {"status": "partial", "groups": None, "g": None, "cap": None, "offline_score": None}
    r, e, f, h, s, z, x, b, c, p, j, u, rpt, area = (scores[k] for k in QUALITY)
    g = min(u, rpt) / 100
    groups = {
        "R": r,
        "E": e,
        "T": min(0.50 * f + 0.25 * h + 0.25 * s, 100 * g, 40 + 0.60 * z),
        "V": 0.40 * z + 0.30 * x + 0.30 * b,
        "L": min(0.50 * c + 0.30 * p + 0.20 * j, area),
    }
    cap = min(100, 55 + 45 * g, 60 + 0.40 * z, 60 + 0.40 * area)
    q = min(sum(groups[k] * w for k, w in WEIGHTS.items()), cap)
    return {"status": "complete", "groups": groups, "g": g, "cap": cap, "offline_score": q}


def efficiency(bundle, result, duration):
    p = bundle["protocol"]
    eff = dict(bundle["efficiency_input"])
    rows = [dict(x) for x in eff["attempts"]]
    rows[-1]["l0"] = result or "pending"
    cost = costs(rows)
    per = cost / duration if cost is not None and result == "pass" and duration else None
    wall = sum(eff["critical_path_s"].values())
    eff.update(
        attempts=rows,
        total_cost=cost,
        cost_per_s=per,
        wall_s=wall,
        first_pass=rows[0]["l0"] == "pass",
        reworked=len(rows) > 1,
    )
    if per is None:
        eff["missing_reason"] = "unknown cost" if cost is None else "no accepted duration"
    budget = eff["budget_cost"]
    atoms = []
    for idx, (raw, limit) in enumerate(
        (
            (cost, budget),
            (per, budget / (p["target_duration_ms"] / 1000)),
            (wall, eff["budget_s"]),
            (int(eff["reworked"]), 1),
            (int(eff["first_pass"]), 1),
        ),
        1,
    ):
        score = None
        if raw is not None and limit:
            score = (
                down(raw, 0.5 * limit, 2 * limit)
                if idx < 4
                else 100 * ((1 - raw) if idx == 4 else raw)
            )
        atoms.append(
            atom(
                f"E{idx:02}",
                raw,
                p["tool_lock_id"],
                int(raw is not None),
                1,
                eff.get("missing_reason") if raw is None else "zero budget",
                score,
            )
        )
    return eff, atoms


def match_events(events, accents):
    """Ordered maximum-weight matching with traceback. Times are exact seconds."""
    if not accents:
        return None
    targets = sorted((Fraction(x["beat_time"]), x["type"]) for x in accents)
    events = sorted(events)
    prev = [0.0] * (len(targets) + 1)
    decisions = []
    for t, kind in events:
        row = [0.0]
        trace = bytearray(len(targets) + 1)
        for j, (beat, allowed) in enumerate(targets, 1):
            best = max(prev[j], row[-1])
            trace[j] = int(row[-1] > prev[j])
            err = (t - beat) * 1000
            if abs(err) <= 160 and allowed in (kind, "any"):
                pair = prev[j - 1] + exp(-(float(err) ** 2) / 7200)
                if pair > best:
                    best = pair
                    trace[j] = 2
            row.append(best)
        prev = row
        decisions.append(trace)
    i, j = len(events), len(targets)
    errors = []
    by_kind = {"cut": [], "motion": []}
    while i and j:
        choice = decisions[i - 1][j]
        if choice == 2:
            t, kind = events[i - 1]
            error = float(1000 * (t - targets[j - 1][0]))
            errors.append(error)
            by_kind[kind].append(exp(-(error**2) / 7200))
        i -= choice != 1
        j -= choice != 0
    raw = {
        "events": len(events),
        "targets": len(targets),
        "weight_sum": prev[-1],
        "p50_ms": percentile(list(map(abs, errors)), 50),
        "p95_ms": percentile(list(map(abs, errors)), 95),
        "median_ms": median(errors) if errors else None,
        "errors_ms": errors[::-1],
    }
    for kind, weights in by_kind.items():
        count = sum(k == kind for _, k in events)
        label = "cuts" if kind == "cut" else "motion"
        raw[label] = count
        raw["matched_" + label] = len(weights)
        raw[kind + "_hit"] = 100 * sum(weights) / count if count else None
    return raw
