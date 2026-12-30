"""Immutable offline MV receipts. No review, publishing or model endpoints."""

import itertools
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path

from . import mv_eval_media as media
from .contracts import (
    atomic_write_json,
    load_contract_json,
    resolve_workspace_relpath,
    sha256_file,
    validate_workspace_root,
)
from .mv_eval_contracts import (
    RECORD,
    fps_for,
    manifest_digest,
    validate_mv_eval_bundle,
    validate_mv_eval_record,
)
from .mv_eval_l0 import Ledger
from .mv_eval_score import QUALITY, WEIGHTS, aggregate, atom, efficiency


def stamp():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def attribution(l0, atoms):
    actions = {
        "G00": "Verify frozen input hashes and re-export both tracks.",
        "G01": "Compare the rendered event frame with its rational beat target.",
        "G02": "Check marker PTS, master window and audio clock at this anchor.",
        "G03": "Repair the unexpected black, held or inserted frames.",
        "G04": "Isolate without playback. Reduce flashing and rerun the full scan.",
        "G05": "Rebuild this audio interval from the master and inspect sample peaks.",
        "G06": "Check the line, glyph coverage, safe bounds and subject mask.",
        "G07": "Adjust master gain or limiter and remeasure the AAC export.",
        "G08": "Re-encode to the selected SDR profile and verify each PTS.",
    }
    advice = [
        "Compare unmatched cuts and motion peaks against the accent grid.",
        "Compare movement and audio energy at fixed 100 ms cells.",
        "Inspect high residuals after motion compensation.",
        "Compare the visible subject with its frozen reference.",
        "Compare each shot palette with its style board.",
        "Review focus detail and sharpening at analysis resolution.",
        "Check highlight and shadow clipping.",
        "Check measured focus placement.",
        "Inspect the lowest contrast lyric cores.",
        "Extend readable time within the allowed window.",
        "Stabilize baseline residuals.",
        "Check dynamic coverage.",
        "Replace repeated loops.",
        "Reduce the painted caption area.",
    ]
    output = []
    for action in ("whole_fail", "rework", "hold"):
        for check in l0["checks"]:
            if check["action"] != action:
                continue
            for x in l0["events"]:
                if x["check_id"] == check["id"] and x["disposition"] == "open":
                    output.append(
                        dict(
                            source="l0",
                            ref=x["code"],
                            priority=len(output) + 1,
                            action=actions[check["id"]],
                            **{k: x[k] for k in ("start_ms", "end_ms", "asset_id")},
                            event_id=x["id"],
                        )
                    )
    weak = [a for a in atoms if a["id"] in QUALITY and a["normalized_0_100"] is not None]
    for a in sorted(weak, key=lambda a: a["normalized_0_100"])[:3]:
        output.append(
            {
                "source": "offline",
                "ref": a["id"],
                "priority": len(output) + 1,
                "action": advice[QUALITY.index(a["id"])],
            }
        )
    return output


def run_checks(log, bundle, video, refpath, clean, artifact):
    from .mv_eval_audio import anchors, check_pcm, packet_gaps
    from .mv_eval_visual import scan

    info = media.probe(video)
    if not media.tracks(info, "audio") or not media.tracks(info, "video"):
        log.add("G00", "E_DECODE", "missing stream", "both tracks", "decode", whole=True)
        return artifact, [], {}, None
    media.decode(video)
    log.observed["G00"]["decode_errors"] = 0
    fps = fps_for(bundle["protocol"])
    artifact, pts = media.inspect(log, info, artifact["sha256"], fps)
    duration = media.seconds(media.tracks(info, "video")[0])
    if not pts:
        log.add("G00", "E_DECODE", "empty", "video frames", "decode", whole=True)
        return artifact, [], {}, None
    track = media.tracks(info, "audio")[0]
    origin = pts[0]
    audio_start = int(track.get("start_pts", 0)) * Fraction(track["time_base"]) - origin
    pts = [t - origin for t in pts]
    out = media.pcm(video)
    packet_gaps(log, info, origin)
    try:
        media.meter(log, video)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        log.pending("G07", "R128 meter unavailable")
    ref = []
    if refpath:
        audio = bundle["reference_audio"]
        ref = media.pcm(refpath)[audio["start_sample"] : audio["end_sample"]]
        if len(ref) != log.duration * 48:
            log.add("G00", "E_INPUT_INTEGRITY", len(ref), log.duration * 48, "samples", whole=True)
            ref = []
    if len(ref):
        check_pcm(log, ref, out[: len(ref)])
    else:
        log.pending("G05", "missing master PCM")
        log.pending("G02", "missing master PCM")
    v = media.tracks(info, "video")[0]
    raster = v["width"], v["height"]
    if clean:
        bg = media.probe(clean)
        streams = media.tracks(bg, "video")
        times = media.pts_list(bg, streams[0]) if len(streams) == 1 else []
        if (
            not times
            or [x - times[0] for x in times] != pts
            or (streams[0]["width"], streams[0]["height"]) != raster
        ):
            log.pending("G00", "unpaired background PTS or dimensions")
            clean = None
    atoms, evidence = [], {}
    if (
        raster in media.MV_RASTERS
        and len(pts) <= 901
        and all(a < b for a, b in itertools.pairwise(pts))
    ):
        if any(
            v.get(key) != "bt709" for key in ("color_space", "color_primaries", "color_transfer")
        ):
            log.pending("G04", "untrusted SDR conversion")
        validate_mv_eval_bundle(bundle, raster=raster)
        markers, atoms, evidence = scan(log, bundle, video, clean, pts, ref, raster)
        if len(ref):
            anchors(log, bundle["sync_anchors"], pts, markers, ref, out, audio_start)
    return artifact, atoms, evidence, float(duration)


def evaluate(workspace, bundle_relpath, video_relpath, out_relpath):
    started = stamp()
    root = validate_workspace_root(workspace)

    def resolve(name):
        return resolve_workspace_relpath(root, name, must_exist=False)

    manifest = resolve(bundle_relpath)
    output = resolve(out_relpath)
    if output.exists():
        raise ValueError("receipt already exists")
    bundle, bundle_sha = load_contract_json(manifest, max_bytes=16 * 1024**2)
    validate_mv_eval_bundle(bundle)
    protocol = bundle["protocol"]
    tool = protocol["tool_lock_id"]
    video = resolve(video_relpath)
    ref = resolve(bundle["reference_audio"]["relpath"])
    clean = resolve(bundle["clean_video_relpath"])
    if output in (manifest, video, ref, clean):
        raise ValueError("receipt conflicts with input")
    log = Ledger(bundle)
    digests = {manifest: bundle_sha}
    failures = []
    for path, expected, label in [
        (video, bundle["video_sha256"], "video"),
        (ref, bundle["reference_audio"]["sha256"], "master"),
        (clean, bundle["clean_video_sha256"], "background"),
    ]:
        if not path.exists():
            log.pending("G00", "missing " + label)
        else:
            digests[path] = sha256_file(path)
            if digests[path] != expected:
                failures.append(label)
    segment = (
        bundle["task"]["segment_id"]
        == protocol["segment_id"]
        == bundle["reference_audio"]["segment_id"]
    )
    if not segment:
        failures.append("segment")
    if manifest_digest(bundle) != protocol["manifest_sha256"]:
        failures.append("manifest")
    log.observed["G00"].update(
        hash_ok=not failures and all(x in digests for x in (video, clean, ref)), segment_ok=segment
    )
    for failure in failures:
        log.add("G00", "E_INPUT_INTEGRITY", failure, "match", "digest or ID", whole=True)
    tools = {
        "python": sys.version.split()[0],
        "scripts": {
            x.name: sha256_file(x) for x in sorted(Path(__file__).parent.glob("mv_eval*.py"))
        },
    }
    artifact = (
        {"sha256": digests[video], "missing_reason": "no verified decode"}
        if video in digests
        else None
    )
    atoms, evidence, duration = [], {}, None
    if artifact and not failures:
        try:
            import numpy

            tools.update(numpy=numpy.__version__)
            for name in ("ffmpeg", "ffprobe"):
                binary = shutil.which(name)
                if not binary:
                    raise FileNotFoundError(name)
                tools[name] = {
                    "version": media.run([binary, "-version"]).decode().splitlines()[0],
                    "sha256": sha256_file(Path(binary)),
                }
            artifact, atoms, evidence, duration = run_checks(
                log,
                bundle,
                video,
                ref if ref in digests else None,
                clean if clean in digests else None,
                artifact,
            )
        except (FileNotFoundError, ImportError, subprocess.TimeoutExpired) as exc:
            log.pending("G00", type(exc).__name__)
        except (subprocess.CalledProcessError, EOFError) as exc:
            log.observed["G00"]["decode_errors"] = 1
            log.add("G00", "E_DECODE", getattr(exc, "returncode", 1), 0, "decode", whole=True)
    for path, digest in digests.items():
        if sha256_file(path) != digest:
            log.add("G00", "E_INPUT_INTEGRITY", "input changed", "unchanged", "digest", whole=True)
    for key, observed in log.observed.items():
        if not observed.keys() - {"warning"} and not any(x["check_id"] == key for x in log.events):
            log.pending(key, "required evidence unavailable")
    l0 = log.finish()
    eff, eff_atoms = efficiency(bundle, l0["result"], duration)
    measured = {x["id"]: x for x in atoms}
    quality = [
        measured.get(k) or atom(k, None, tool, 0, 0, "no verified extraction") for k in QUALITY
    ]
    atoms = quality + eff_atoms
    l1 = dict(
        **aggregate(atoms),
        atoms=atoms,
        evidence_id="features-" + bundle_sha[:16],
        evidence=evidence,
        coverage_min=min(a["valid"] / a["expected"] if a["expected"] else 0 for a in quality),
        vlm={"enabled": False, "status": "disabled", "atoms": []},
    )
    qc = stamp()
    record = {
        "schema_version": RECORD,
        "record_id": str(uuid.uuid4()),
        "synthetic": bundle["synthetic"],
        "task": bundle["task"],
        "protocol": {
            k: v for k, v in protocol.items() if k not in ("segment_id", "target_duration_ms")
        },
        "artifact": artifact,
        "efficiency": eff,
        "l0": l0,
        "l1": l1,
        "l2": None,
        "ranking": None,
        "calibration": {
            "calibration_version": "cal.1.0.0",
            "weights": WEIGHTS,
            "calibrated_score": l1["offline_score"],
            "state": "prior",
        },
        "attribution": attribution(l0, atoms),
        "audit": {
            "started_at": started,
            "qc_at": qc,
            "computed_at": stamp(),
            "supersedes_id": None,
            "bundle_sha256": bundle_sha,
            "tools": tools,
        },
    }
    if not artifact:
        record["audit"]["missing_reason"] = "missing delivery"
    record["protocol"]["exception_ids"] = [x["id"] for x in bundle["exceptions"]]
    validate_mv_eval_record(record)
    output = resolve(out_relpath)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / "receipt.json"
        atomic_write_json(staged, record)
        os.link(staged, output)
    return record, {"pass": 0, "fail": 2, None: 3}[l0["result"]]
