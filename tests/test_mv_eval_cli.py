"""Real offline exports. All fixtures are generated in a fresh temporary workspace."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from avs.contracts import sha256_file
from avs.mv_eval_contracts import (
    BUNDLE,
    RECORD,
    _schema,
    manifest_digest,
    validate_mv_eval_bundle,
    validate_mv_eval_record,
)
from avs.mv_eval_l0 import Ledger
from avs.mv_eval_media import inspect, probe

MEDIA = importlib.util.find_spec("numpy") and all(shutil.which(x) for x in ("ffmpeg", "ffprobe"))


def freeze(root, bundle, name="bundle.json"):
    bundle["protocol"]["manifest_sha256"] = manifest_digest(bundle)
    validate_mv_eval_bundle(bundle)
    (root / name).write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")


def fixture(root, fps, seconds=6):
    import numpy as np

    rng = np.random.default_rng(1024)
    audio = rng.uniform(-1.0, 1.0, (48000 * seconds, 2))
    audio *= 0.185 + 0.025 * np.sin(np.arange(len(audio))[:, None] / 8000)
    with wave.open(str(root / "source.wav"), "wb") as wav:
        wav.setparams((2, 2, 48000, 0, "NONE", ""))
        wav.writeframes((audio * 32767).astype("<i2").tobytes())
    texture = rng.integers(74, 104, (180, 320), dtype="uint8")
    centers = [500, 3000, 5500] if seconds == 6 else [500, 5000, 10000, 15000, 20000, 25000, 29500]
    marks = [t * fps // 1000 for t in centers]
    for clean in (True, False):
        output = "clean.mp4" if clean else "video.mp4"
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-f",
            "rawvideo",
            "-s",
            "320x180",
            "-pix_fmt",
            "gray",
            "-r",
            str(fps),
            "-i",
            "pipe:0",
        ]
        if not clean:
            cmd += ["-i", str(root / "source.wav"), "-c:a", "aac", "-b:a", "256k"]
        cmd += [
            "-vf",
            "scale=1920:1080:flags=neighbor:out_range=tv,setsar=1,setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "tv",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-profile:v",
            "high",
            "-b:v",
            "12M",
            "-maxrate",
            "12M",
            "-minrate",
            "12M",
            "-bufsize",
            "12M",
            "-x264-params",
            "nal-hrd=cbr:colorprim=bt709:transfer=bt709:colormatrix=bt709",
            str(root / output),
        ]
        frames = []
        for i in range(seconds * fps):
            img = np.roll(texture if i < 3 * fps else texture[::-1], i, axis=1)
            if i in marks:
                img[5:10, 5:10] = 180
            if not clean:
                img[135:146, 158:162] = 238
            frames.append(img.tobytes())
        subprocess.run(cmd, check=True, input=b"".join(frames), timeout=90)
    common = {"start_ms": 0, "end_ms": seconds * 1000}
    region = [240, 240, 780, 600]
    hist = [0] * 64
    hist[21] = 1
    return {
        "schema_version": BUNDLE,
        "synthetic": True,
        "task": {
            "id": "job",
            "batch_id": "batch",
            "sample_id": f"test-{fps}",
            "direction_id": "D06",
            "direction": "motion",
            "mode": "B",
            "segment_id": "sample",
            "seed": 1024,
            "attempt": 1,
            "prior_sample_id": None,
            "models": [{"role": "renderer", "id": "test", "version": "1"}],
        },
        "protocol": {
            "protocol_version": f"MV{fps}-SDR-v1",
            "gate_version": "gate.1.0.0",
            "metric_version": "metric.1.0.0",
            "rubric_version": "bars.zh.1",
            "pair_version": "ring.1",
            "manifest_id": "fixture",
            "tool_lock_id": "cpu.1",
            "segment_id": "sample",
            "target_duration_ms": seconds * 1000,
        },
        "video_sha256": sha256_file(root / "video.mp4"),
        "reference_audio": {
            "relpath": "source.wav",
            "sha256": sha256_file(root / "source.wav"),
            "segment_id": "sample",
            "start_sample": 0,
            "end_sample": 48000 * seconds,
        },
        "clean_video_relpath": "clean.mp4",
        "clean_video_sha256": sha256_file(root / "clean.mp4"),
        "active_box": [0, 0, 1920, 1080],
        "beats": ["3/1"],
        "music_accents": [{"id": "main", "beat_time": "3/1", "type": "cut"}],
        "required_cuts": [
            {
                "id": "edit",
                "beat_time": "3/1",
                "design_offset_ms": 0,
                "is_climax": True,
                "shot_id": "second",
            }
        ],
        "required_motion": [],
        "rendered_events": [{"id": "edit", "kind": "cut", "frame": 3 * fps}],
        "sync_anchors": [
            {
                "id": f"mark-{i}",
                "window_start_ms": start,
                "window_end_ms": start + 1000,
                "video_time": f"{i}/{fps}",
                "frame": i,
                "marker_box": [36, 36, 54, 54],
                "marker_rgb": [180] * 3,
            }
            for i, start in zip(marks, [t - 500 for t in centers])
        ],
        "shots": [
            {
                "id": "first",
                "start_ms": 0,
                "end_ms": 3000,
                "source": "synthetic",
                "dynamic": True,
                "style_id": "gray",
            },
            {
                "id": "second",
                "start_ms": 3000,
                "end_ms": seconds * 1000,
                "source": "synthetic",
                "dynamic": True,
                "style_id": "gray",
            },
        ],
        "framing_targets": [
            dict(id="focus", target=region, actual=region, confirmed_absent=False, **common)
        ],
        "protected_regions": [dict(id="subject", box=region, **common)],
        "ui_regions": [],
        "subject_refs": [
            dict(id="subject", box=region, reference=hist, confirmed_absent=False, **common)
        ],
        "style_boards": [{"id": "gray", "histogram": hist}],
        "lyrics": {
            "language": "en",
            "layout_version": "block.1",
            "lines": [
                dict(
                    id="one",
                    text="I",
                    graphemes=["I"],
                    read_start_ms=0,
                    read_end_ms=seconds * 1000,
                    **common,
                )
            ],
            "layouts": [
                {
                    "line_id": "one",
                    "start_frame": 0,
                    "end_frame": seconds * fps,
                    "text": "I",
                    "glyphs": [[948, 810, 972, 876]],
                    "alpha": 1,
                    "plate": None,
                    "plate_alpha": 0,
                    "baseline": [960, 876],
                    "planned_baseline": [960, 876],
                }
            ],
        },
        "exceptions": [],
        "efficiency_input": {
            "currency": "CNY",
            "cost_policy": "incremental",
            "budget_cost": 1,
            "budget_s": 60,
            "attempts": [
                {"id": "run", "generation": 0, "render": 0, "delivery": 0, "other": 0, "l0": None}
            ],
            "critical_path_s": {
                "queue": 1,
                "generation": 0,
                "render": 1,
                "rework_wait": 0,
                "qc": 1,
            },
            "quota_units": 0,
            "labor_min": 0,
        },
    }


def cli(root, output="receipt.json", video="video.mp4", bundle="bundle.json"):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "avs",
            "mv-eval",
            "--workspace",
            str(root),
            "--bundle",
            bundle,
            "--video",
            video,
            "--out",
            output,
        ],
        text=True,
        check=False,
        capture_output=True,
        timeout=300,
    )


def dual(doc):
    if importlib.util.find_spec("jsonschema"):
        from jsonschema import Draft202012Validator

        Draft202012Validator(_schema(doc["schema_version"])).validate(doc)
    return (
        validate_mv_eval_record if doc["schema_version"] == RECORD else validate_mv_eval_bundle
    )(doc)


class TestCLI(unittest.TestCase):
    def test_bad_parameters_schema_and_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            root = parent / "ws"
            root.mkdir()
            (root / "bundle.json").write_text("{}")
            for extra in (
                [],
                ["--unknown"],
                [
                    "--workspace",
                    str(root),
                    "--bundle",
                    "bundle.json",
                    "--video",
                    "v",
                    "--out",
                    "r.json",
                    "--extra",
                ],
            ):
                run = subprocess.run(
                    [sys.executable, "-B", "-m", "avs", "mv-eval", *extra],
                    check=False,
                    capture_output=True,
                )
                self.assertEqual(run.returncode, 1)
            for payload in ("{}", '{"task":1,"task":1}', '{"x":NaN}'):
                (root / "bundle.json").write_text(payload)
                self.assertEqual(cli(root).returncode, 1)
                self.assertFalse((root / "receipt.json").exists())
            try:
                (parent / "link").symlink_to(root, target_is_directory=True)
            except OSError:
                self.skipTest("symlink unavailable")
            for ws in (
                parent / "link",
                Path("./") / Path(os.path.relpath(parent / "link")),
            ):
                r = cli(ws)
                self.assertEqual(r.returncode, 1)
                self.assertIn("symlink", r.stderr)
                self.assertFalse((root / "receipt.json").exists())

    @unittest.skipUnless(MEDIA, "requires local AVS art extra and FFmpeg")
    def test_real_exports(self):
        for fps in (30, 24):
            with self.subTest(fps=fps), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                b = fixture(root, fps)
                freeze(root, b)
                if fps == 30:
                    # Reserialize integral numbers after freezing the integer manifest.
                    b["required_cuts"][0]["design_offset_ms"] = 0.0
                    b["style_boards"][0]["histogram"][21] = 1.0
                    (root / "bundle.json").write_text(json.dumps(b), encoding="utf-8")
                dual(b)

                def run(code, name, video="video.mp4", root=root):
                    result = cli(root, name, video=video)
                    self.assertEqual(result.returncode, code, result.stderr + result.stdout)
                    r = dual(json.loads((root / name).read_text()))
                    self.assertEqual(
                        r["l1"]["vlm"], {"enabled": False, "status": "disabled", "atoms": []}
                    )
                    self.assertIsNone(r["l2"])
                    self.assertIsNone(r["ranking"])
                    self.assertEqual(len(r["l0"]["checks"]), 9)
                    self.assertEqual(len(r["l1"]["atoms"]), 19)
                    self.assertEqual(r["l0"]["result"], {0: "pass", 2: "fail", 3: None}[code])
                    return r

                receipt = run(0, "pass.json")
                gates = {x["id"]: x["observed"] for x in receipt["l0"]["checks"]}
                self.assertTrue(gates["G00"]["hash_ok"])
                for name in ("unapproved_black_frames", "freeze_ms", "flash_glitches"):
                    self.assertEqual(gates["G03"][name], 0)
                self.assertEqual(gates["G04"]["area_review"], "clear")
                self.assertEqual(receipt["l1"]["status"], "complete")
                self.assertEqual(receipt["l0"]["checks"][-1]["observed"]["frames"], 6 * fps)
                self.assertEqual(receipt["artifact"]["video"]["fps"], f"{fps}/1")
                self.assertEqual(cli(root, "pass.json").returncode, 1)
                if fps == 30:
                    # Preserve first/last PTS and stream average while perturbing one frame.
                    vfr = root / "jitter.mp4"
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-v",
                            "error",
                            "-i",
                            str(root / "video.mp4"),
                            "-map",
                            "0:v",
                            "-map",
                            "0:a",
                            "-c:a",
                            "copy",
                            "-vf",
                            r"settb=1/90000,setpts=PTS+if(eq(N\,10)\,20\,0),setparams=color_trc=smpte170m",
                            "-c:v",
                            "libx264",
                            "-threads",
                            "2",
                            "-preset",
                            "veryfast",
                            "-color_trc",
                            "smpte170m",
                            "-enc_time_base",
                            "1:90000",
                            "-fps_mode",
                            "passthrough",
                            "-video_track_timescale",
                            "90000",
                            str(vfr),
                        ],
                        check=True,
                        timeout=90,
                    )
                    log = Ledger(b)
                    artifact, _ = inspect(log, probe(vfr), sha256_file(vfr), fps)
                    self.assertEqual(artifact["video"]["fps"], "30/1")
                    self.assertEqual(artifact["video"]["transfer"], "smpte170m")
                    self.assertEqual(log.observed["G08"]["max_pts_error_ticks"], 20)
                    self.assertTrue({"E_VIDEO_SPEC", "E_VFR"} <= {e["code"] for e in log.events})
                    b["required_cuts"][0]["beat_time"] = "29199/10000"
                    freeze(root, b)
                    failure = run(2, "fail.json")
                    self.assertEqual(failure["l0"]["action"], "rework")
                    self.assertEqual(failure["attribution"][0]["ref"], "E_CUT_80")
                    self.assertEqual(failure["l0"]["events"][0]["value"], 80.1)
                    held = run(3, "pending.json", "absent.mp4")
                    self.assertEqual(held["l0"]["status"], "pending")
                    self.assertEqual(held["l0"]["checks"][4]["observed"]["area_review"], "pending")
                    self.assertEqual(held["l0"]["events"][0]["code"], "E_EVIDENCE")
                    b["exceptions"] = [
                        {
                            "id": "new",
                            "start_ms": 1,
                            "end_ms": 300,
                            "type": "black",
                            "purpose": "test",
                            "limit_ms": 300,
                            "approved_by": "test",
                        }
                    ]
                    (root / "bundle.json").write_text(json.dumps(b))
                    bad = run(2, "hash.json")
                    self.assertEqual(bad["l0"]["events"][0]["code"], "E_INPUT_INTEGRITY")
                    self.assertEqual(bad["l0"]["action"], "whole_fail")
                    broken = root / "broken.mp4"
                    broken.write_bytes(b"not media")
                    b["video_sha256"] = sha256_file(broken)
                    freeze(root, b)
                    undecodable = run(2, "corrupt.json", broken.name)
                    self.assertEqual(undecodable["l0"]["events"][0]["code"], "E_DECODE")
                    for name in (
                        "../escape",
                        "/root",
                        "file:local",
                        "https://invalid",
                        "dir\\file",
                        "a//b",
                    ):
                        with self.subTest(name=name):
                            self.assertEqual(cli(root, video=name).returncode, 1)
                            self.assertEqual(cli(root, output=name).returncode, 1)
                            with self.assertRaises(ValueError):
                                validate_mv_eval_bundle(dict(b, clean_video_relpath=name))
                    (root / "linked").symlink_to(root / "video.mp4")
                    self.assertEqual(cli(root, video="linked").returncode, 1)
                    self.assertFalse((root / "receipt.json").exists())
