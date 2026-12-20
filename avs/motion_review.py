"""Read-only direction audit. No aesthetic pass/fail inferred from counts."""
import argparse
import json
from collections import defaultdict
from itertools import groupby, pairwise
from math import isfinite

from .cache import file_hash
from .director import _read
from .motion_plan import MotionPlan
from .project import _fields
from .staging import Staging


def audit(plan, *, onset_window=.2, observed=None):
    """Flag repeated acting, missing travel and unsupported evidence.

    observed maps shot numbers to subject names and measurements, when
    available. Unknown or ambiguous tracks are never counted as frozen.
    """
    if not isfinite(onset_window) or onset_window < 0:
        raise ValueError("invalid onset window")
    evidence = {}
    if observed is not None:
        if not isinstance(observed, dict):
            raise ValueError("measurements must be indexed by shot")
        for key, data in observed.items():
            if (type(key) not in (str, int) or not str(key).isascii()
                    or not str(key).isdecimal() or not 1 <= int(key) <= len(plan.staging.shots)):
                raise ValueError(f"invalid shot number {key!r}")
            number = int(key)
            if number in evidence or not isinstance(data, dict):
                raise ValueError(f"duplicate or invalid measurements for shot {number}")
            available = plan.by_start[plan.staging.starts[number-1]].subjects
            if any(label not in available or not isinstance(item, dict)
                   or item.get("state") not in ("moving", "still", "unknown")
                   for label, item in data.items()):
                raise ValueError(f"unrecognized subject or measurement for shot {number}")
            evidence[number] = data
    counts = defaultdict(list)
    onsets = defaultdict(list)
    gestures = defaultdict(list)
    findings = []
    unmeasured = []
    for number, row in enumerate(plan.by_start.values(), 1):
        active = row.active()
        driven = {c.target for c in row.cues.values() if c.name in active
                  and c.role not in ("camera", "accent")}
        for label, obj in row.subjects.items():
            if obj.state != "mobile":
                continue
            if label not in driven:
                findings.append({"kind": "unmotivated_hold", "shot": number, "subject": label})
            result = evidence.get(number, {}).get(label)
            if not result or result.get("state") not in ("moving", "still"):
                unmeasured.append([number, label])
            elif result["state"] == "still":
                findings.append({"kind": "still_mobile_object", "shot": number, "subject": label})
        for name, cue in row.cues.items():
            counts[name].append([number, cue.keep])
            if not cue.keep or not cue.track:
                continue
            keys = row.shot.tracks[cue.track]
            values = [v for _, v in keys]
            if max(values) == min(values):
                findings.append({"kind": "constant_action", "shot": number, "action": name})
                continue
            if cue.role != "actor":
                continue
            # First motion, not the optional leading hold key.
            first = next(i for i, x in enumerate(values) if x != values[0]) - 1
            t = keys[first][0] / plan.staging.fps
            onsets[name].append((t, number))
            # Compare the path through extremes independently of duration.
            path = values[first:]
            # A simple closure followed by reopening is biologically ordinary.
            # Flag repeated reversals such as the same prop overshoot, not a blink.
            steps = [1 if b > a else -1 for a, b in pairwise(path) if a != b]
            pattern = tuple(sign for sign, _ in groupby(steps))
            if len(pattern) >= 3:
                gestures[name, pattern].append(number)
    usage = {}
    for name, attempted in counts.items():
        used = [i for i, enabled in attempted if enabled]
        usage[name] = {"considered": len(attempted), "used": used}
        roles = {plan.by_start[plan.staging.starts[i-1]].cues[name].role
                 for i, _ in attempted}
        if roles == {"actor"} and len(used) == len(attempted) >= 3:
            findings.append({"kind": "every_opportunity", "action": name, "shots": used})
    for name, items in onsets.items():
        items.sort()
        left = 0
        for right, (t, _) in enumerate(items):
            while t - items[left][0] > onset_window + 1e-9:
                left += 1
            # Report every maximal window, skipping prefixes of a larger group.
            if right - left + 1 < 3 or (right + 1 < len(items)
                    and items[right+1][0] - items[left][0] <= onset_window + 1e-9):
                continue
            group = [i for _, i in items[left:right+1]]
            findings.append({"kind": "similar_onset", "action": name, "shots": group,
                                 "window_s": onset_window})
    for (name, _), group in gestures.items():
        if len(group) >= 3:
            findings.append({"kind": "similar_pose_sequence", "action": name, "shots": group})
    return {"usage": usage, "findings": findings, "unmeasured": unmeasured,
                "decisions": plan.decisions()}


def identity(staging, direction, movie):
    """Record when collecting measurements; keep the paths out of the receipt."""
    return {"staging": file_hash(staging), "direction": file_hash(direction),
            "movie": file_hash(movie)}


def audit_files(staging, direction, *, movie=None, evidence=None):
    """Reject a stale, incomplete or conflicting set of motion measurements."""
    if (movie is None) != (evidence is None):
        raise ValueError("provide movie and evidence together")
    binding = None
    observed = None
    if evidence is not None:
        record = _read(evidence)
        _fields(record, {"identity", "observed"}, set(), "evidence")
        binding = identity(staging, direction, movie)
        if binding != record["identity"] or not isinstance(record["observed"], dict):
            raise ValueError("motion measurements are stale or invalid")
        observed = record["observed"]
    plan = MotionPlan(Staging(_read(staging)), _read(direction))
    report = audit(plan, observed=observed)
    if binding is not None:
        if identity(staging, direction, movie) != binding:
            raise ValueError("inputs changed during motion review")
        report["identity"] = binding
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging")
    parser.add_argument("direction")
    parser.add_argument("--movie")
    parser.add_argument("--evidence")
    args = parser.parse_args()
    try:
        report = audit_files(args.staging, args.direction, movie=args.movie, evidence=args.evidence)
        print(json.dumps(report, ensure_ascii=False))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
