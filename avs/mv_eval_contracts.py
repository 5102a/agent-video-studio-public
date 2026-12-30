"""Strict local validation for the two frozen MV evaluation schemas.

Only the keywords in the packaged schemas are interpreted. No external references.
"""

import hashlib
import json
import math
import re
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from functools import cache

from .contracts import SCHEMAS_DIR, ContractError, is_contract_relpath

BUNDLE = "mv_eval_bundle.v1"
RECORD = "mv_eval_record.v1"


def _require(valid, message):
    if not valid:
        raise ContractError(message)


@cache
def _schema(name):
    return json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text("utf-8"))


def _match(value, rule, defs, path):
    def matches(subrule, item=value):
        try:
            _match(item, subrule, defs, path)
            return True
        except ContractError:
            return False

    if "$ref" in rule:
        return _match(value, defs[rule["$ref"].split("/")[-1]], defs, path)
    if "const" in rule or "enum" in rule:
        choices = rule.get("enum", [rule.get("const")])
        _require(
            any(type(value) is type(v) and value == v for v in choices), f"{path}: invalid value"
        )
    kind = rule.get("type")
    if kind:
        expected = {
            "integer": (int,),
            "number": (int, float),
            "string": (str,),
            "boolean": (bool,),
            "array": (list,),
            "object": (dict,),
            "null": (type(None),),
        }
        _require(type(value) in expected[kind], f"{path}: expected {kind}")
    if "anyOf" in rule:
        _require(any(matches(x) for x in rule["anyOf"]), f"{path}: no matching variant")
    for clause in rule.get("allOf", []):
        _match(value, clause, defs, path)
    if "if" in rule:
        branch = "then" if matches(rule["if"]) else "else"
        _match(value, rule.get(branch, {}), defs, path)
    if isinstance(value, dict):
        properties = rule.get("properties", {})
        missing = set(rule.get("required", [])) - value.keys()
        _require(not missing, f"{path}: missing {sorted(missing)}")
        if rule.get("additionalProperties") is False:
            _require(
                value.keys() <= properties.keys(),
                f"{path}: unexpected fields {value.keys() - properties.keys()}",
            )
        for key in value.keys() & properties.keys():
            _match(value[key], properties[key], defs, f"{path}.{key}")
    elif isinstance(value, list):
        _require(
            rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", math.inf),
            f"{path}: array length",
        )
        if "contains" in rule:
            hits = sum(matches(rule["contains"], x) for x in value)
            _require(
                rule.get("minContains", 1) <= hits <= rule.get("maxContains", math.inf),
                f"{path}: item count",
            )
        if "items" in rule:
            for j, x in enumerate(value):
                _match(x, rule["items"], defs, f"{path}[{j}]")
    elif isinstance(value, str):
        _require(
            rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", math.inf),
            f"{path}: string length",
        )
        if "pattern" in rule:
            _require(re.search(rule["pattern"], value), f"{path}: invalid format")
    elif type(value) in (float, int):
        _require(
            rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf)
            and value > rule.get("exclusiveMinimum", -math.inf),
            f"{path}: outside range",
        )


def _validate(doc, name):
    try:
        json.dumps(doc, allow_nan=False, ensure_ascii=False).encode()
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ContractError("expected finite JSON") from exc
    schema = _schema(name)
    _match(doc, schema, schema["$defs"], name)
    task = doc["task"]
    _require(
        (task["attempt"] == 1) == (task["prior_sample_id"] is None), "inconsistent prior sample"
    )
    _require(task["prior_sample_id"] != task["sample_id"], "cyclic sample")
    rows = doc["efficiency_input" if name == BUNDLE else "efficiency"]["attempts"]
    _require(
        len(rows) == task["attempt"] == len({x["id"] for x in rows}), "attempt ledger mismatch"
    )


def _normalize_numbers(value):
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    if (
        isinstance(value, float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value.is_integer()
    ):
        return int(value)
    return value


def manifest_digest(bundle):
    """SHA-256 of sorted, compact UTF-8 JSON omitting the digest itself."""
    protocol = dict(bundle["protocol"])
    protocol.pop("manifest_sha256", None)
    data = json.dumps(
        _normalize_numbers(dict(bundle, protocol=protocol)),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return hashlib.sha256(data).hexdigest()


def fps_for(protocol):
    return 30 if protocol["protocol_version"] == "MV30-SDR-v1" else 24


MV_RASTERS = ((1920, 1080), (1080, 1920))


def _box(rect, rasters=MV_RASTERS):
    x, y, u, v = rect
    _require(
        x < u
        and y < v
        and (rasters is None or any(0 <= x < u <= w and 0 <= y < v <= h for w, h in rasters)),
        "invalid rectangle",
    )


def validate_mv_eval_bundle(doc, *, raster=None):
    _validate(doc, BUNDLE)
    p = doc["protocol"]
    duration = p["target_duration_ms"]
    audio = doc["reference_audio"]
    _require(
        is_contract_relpath(audio["relpath"]) and is_contract_relpath(doc["clean_video_relpath"]),
        "unsafe media path",
    )
    _require(
        audio["end_sample"] - audio["start_sample"] == 48 * duration, "invalid reference range"
    )
    # Until the video is probed all evidence must fit at least one common raster.
    rasters = [size for size in MV_RASTERS if raster is None or raster == size]

    def check_box(rect):
        _box(rect, rasters)
        rasters[:] = [(w, h) for w, h in rasters if rect[2] <= w and rect[3] <= h]

    check_box(doc["active_box"])
    for rect in doc["ui_regions"]:
        check_box(rect)
    lines = doc["lyrics"]["lines"]
    for rows in [lines] + [
        doc[k] or []
        for k in (
            "shots",
            "rendered_events",
            "sync_anchors",
            "music_accents",
            "framing_targets",
            "style_boards",
            "subject_refs",
            "protected_regions",
            "exceptions",
        )
    ]:
        _require(len(rows) == len({x["id"] for x in rows}), "duplicate evidence ID")
        for x in rows:
            if "start_ms" in x:
                _require(x["start_ms"] < x["end_ms"] <= duration, "invalid time interval")
            for key in ("box", "target", "actual", "marker_box"):
                if x.get(key):
                    check_box(x[key])
            for key in ("reference", "histogram"):
                if key in x:
                    _require(
                        math.isclose(sum(x[key]), 1, abs_tol=1e-6), "histogram must sum to one"
                    )
            if "weights" in x:
                _require(x["kind"] == "dissolve", "weights require dissolve")
            if "read_start_ms" in x:
                _require(
                    x["read_start_ms"] < x["read_end_ms"] <= duration, "invalid reading window"
                )
    for layout in doc["lyrics"]["layouts"] or []:
        _require(layout["start_frame"] < layout["end_frame"], "layout interval")
        for rect in layout["glyphs"] + [layout["plate"]]:
            if rect:
                _box(rect, None)
    shots = doc["shots"]
    _require(
        [0] + [x["end_ms"] for x in shots] == [x["start_ms"] for x in shots] + [duration],
        "shot coverage",
    )
    targets = doc["required_cuts"] + doc["required_motion"]
    _require(len({x["id"] for x in targets}) == len(targets), "duplicate target")
    _require(all(x["shot_id"] in {j["id"] for j in shots} for x in targets), "unknown shot")
    for t in doc["beats"] + [x["beat_time"] for x in targets]:
        _require(0 <= Fraction(t) * 1000 <= duration, "invalid beat")
    for x in doc["music_accents"]:
        _require(200 <= Fraction(x["beat_time"]) * 1000 <= duration - 200, "accent near endpoint")
    return doc


def costs(rows):
    values = [x[k] for x in rows for k in ("generation", "render", "delivery", "other")]
    return None if None in values else float(sum(Decimal(str(v)) for v in values))


def validate_mv_eval_record(doc):
    _validate(doc, RECORD)
    eff = doc["efficiency"]
    _require(costs(eff["attempts"]) == eff["total_cost"], "cost mismatch")
    if None in (eff["total_cost"], eff["cost_per_s"]):
        _require(eff.get("missing_reason"), "missing cost reason")
    _require(
        math.isclose(sum(eff["critical_path_s"].values()), eff["wall_s"]), "wall time mismatch"
    )
    l0 = doc["l0"]
    _require(eff["attempts"][-1]["l0"] == (l0["result"] or "pending"), "attempt verdict mismatch")
    _require(
        eff["first_pass"] == (eff["attempts"][0]["l0"] == "pass")
        and eff["reworked"] == (len(eff["attempts"]) > 1),
        "attempt history mismatch",
    )
    _require(len(l0["events"]) == len({x["id"] for x in l0["events"]}), "duplicate event")
    checks = {x["id"]: x for x in l0["checks"]}
    priority = ("none", "hold", "rework", "whole_fail")
    _require(
        l0["action"] == max((c["action"] for c in l0["checks"]), key=priority.index),
        "wrong disposition",
    )
    for x in l0["events"]:
        _require(x["start_ms"] < x["end_ms"], "empty event")
        if x["disposition"] == "waived":
            _require(x["exception_id"] in doc["protocol"]["exception_ids"], "unknown waiver")
        if x["disposition"] == "open":
            _require(x["code"] in checks[x["check_id"]]["error_codes"], "unreported event")
    for check in l0["checks"]:
        if check["result"] == "fail":
            _require(set(check["error_codes"]) - {"E_EVIDENCE"}, "evidence alone cannot fail")
        if check["result"] is None:
            _require(check["error_codes"] == ["E_EVIDENCE"], "pending check has definitive failure")
        for code in check["error_codes"]:
            _require(
                any(
                    x["check_id"] == check["id"]
                    and x["code"] == code
                    and x["disposition"] == "open"
                    for x in l0["events"]
                ),
                "missing open event",
            )
    l1 = doc["l1"]
    if l1:
        from .mv_eval_score import MAP

        for item in l1["atoms"]:
            key, raw, score = item["id"], item["raw_value"], item["normalized_0_100"]
            if "expected" in item:
                _require(0 <= item.get("valid", -1) <= item["expected"], "invalid sample count")
                if score is not None:
                    _require(
                        item["expected"] and item["valid"] >= 0.8 * item["expected"],
                        "insufficient coverage",
                    )
            if key not in MAP or raw is None:
                continue
            if key == "A01":
                _require(
                    raw["cuts"] + raw["motion"] == raw["events"]
                    and raw["matched_cuts"] <= raw["cuts"]
                    and raw["matched_motion"] <= raw["motion"]
                    and raw["weight_sum"]
                    <= raw["matched_cuts"] + raw["matched_motion"]
                    <= raw["targets"],
                    "inconsistent matching totals",
                )
            _require(
                score is not None and math.isclose(score, MAP[key](raw), abs_tol=1e-6),
                f"{key}: invalid mapping",
            )
    if l1 and l1["status"] == "complete":
        from .mv_eval_score import aggregate

        summary = aggregate(l1["atoms"])
        for k in ("g", "cap", "offline_score"):
            _require(math.isclose(l1[k], summary[k], abs_tol=1e-6), f"incorrect {k}")
        for k, v in summary["groups"].items():
            _require(math.isclose(l1["groups"][k], v, abs_tol=1e-6), "incorrect group")
        cal = doc["calibration"]
        calibrated = min(l1["cap"], sum(l1["groups"][k] * w for k, w in cal["weights"].items()))
        _require(
            cal["calibrated_score"] is not None
            and math.isclose(calibrated, cal["calibrated_score"], abs_tol=1e-6),
            "incorrect calibration",
        )
    _require(math.isclose(sum(doc["calibration"]["weights"].values()), 1), "invalid weights")
    if doc.get("l2"):
        review = doc["l2"]
        h = 25 * (
            sum(review["scores"][k] * w for k, w in zip("VRLNW", (0.2, 0.25, 0.15, 0.15, 0.25))) - 1
        )
        _require(math.isclose(h, review["total"], abs_tol=1e-6), "invalid owner total")
    ranking = doc.get("ranking") or {}
    for k in ("ci95", "rank_ci95"):
        if k in ranking:
            _require(ranking[k][0] <= ranking[k][1], "reversed interval")
    audit = {k: datetime.fromisoformat(v) for k, v in doc["audit"].items() if k.endswith("_at")}
    _require(audit["started_at"] <= audit["qc_at"] <= audit["computed_at"], "audit order")
    if "revealed_at" in audit:
        _require(
            all(
                k in audit and audit[k] < audit["revealed_at"]
                for k in ("sealed_at", "pairs_sealed_at")
            ),
            "early reveal",
        )
    return doc
