"""Tests for frozen v1 MV contracts (M1): schemas, pure-stdlib validation, and path sandbox."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from avs.contracts import (
    HYBRID_RENDER_JOB_SCHEMA_VERSION,
    MAX_CONTRACT_BYTES,
    MAX_TIMELINE_BYTES,
    MUSIC_TIMELINE_SCHEMA_VERSION,
    RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
    SECTION_LABELS,
    TEMPLATE_ALLOWLIST,
    ContractError,
    effective_lyrics_overlay,
    hybrid_plan_stamp,
    is_contract_relpath,
    load_contract_json,
    load_schema,
    resolve_workspace_relpath,
    validate_hybrid_render_job,
    validate_music_timeline,
    validate_render_artifact_receipt,
    validate_workspace_root,
)

try:
    import jsonschema
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - pure stdlib environment
    jsonschema = None
    Draft202012Validator = None

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64
HASH_D = "d" * 64
HASH_E = "e" * 64


def sample_music_timeline() -> dict:
    return {
        "schema_version": MUSIC_TIMELINE_SCHEMA_VERSION,
        "generator": {
            "tool": "avs.music_analyze",
            "tool_version": "0.1.0",
            "backend": "librosa",
            "backend_version": "1.0.1",
            "generated_at": "2026-12-29T12:00:00.000Z",
            "config_fingerprint": HASH_A,
            "config": {
                "analysis_sample_rate_hz": 48000,
                "hop_length": 512,
                "hop_ms": 11,
                "frame_length": 2048,
                "bpm_hint": 120.0,
                "deterministic_seed": 42,
            },
        },
        "audio": {
            "source_id": "demo_30s",
            "source_relpath": "inputs/demo_30s.wav",
            "source_sha256": HASH_A,
            "normalized_relpath": "work/music_timeline_48k.wav",
            "normalized_sha256": HASH_B,
            "sample_rate_hz": 48000,
            "channels": 2,
            "total_samples": 480000,
            "duration_ms": 10000,
            "loudness": {
                "integrated_lufs": -14.2,
                "true_peak_dbtp": -1.5,
                "lra_lu": 5.4,
                "method": "ffmpeg_ebur128",
            },
        },
        "timing": {
            "fps": 24,
            "total_frames": 240,
            "bpm": 120.0,
            "bpm_confidence": 0.95,
            "first_beat_ms": 0,
            "time_signature": {"numerator": 4, "denominator": 4},
            "tempo_map": [
                {
                    "start_ms": 0,
                    "end_ms": 10000,
                    "start_frame": 0,
                    "end_frame": 240,
                    "bpm": 120.0,
                    "confidence": 0.95,
                }
            ],
        },
        "beats": [
            {
                "index": 0,
                "time_ms": 0,
                "frame": 0,
                "bar_index": 0,
                "beat_in_bar": 1,
                "is_downbeat": True,
                "strength": 0.95,
                "confidence": 0.92,
            },
            {
                "index": 1,
                "time_ms": 500,
                "frame": 12,
                "bar_index": 0,
                "beat_in_bar": 2,
                "is_downbeat": False,
                "strength": 0.65,
                "confidence": 0.9,
            },
        ],
        "downbeats": [
            {
                "bar_index": 0,
                "beat_index": 0,
                "time_ms": 0,
                "frame": 0,
                "confidence": 0.92,
            }
        ],
        "energy_curve": {
            "step_ms": 10,
            "normalization": "percentile99_0_1",
            "values": [0.2, 0.5, 0.8, 0.4],
            "onset_strength": [0.1, 0.9, 0.3, 0.2],
            "band_energy": {
                "low": [0.3, 0.6, 0.7, 0.3],
                "mid": [0.2, 0.5, 0.8, 0.4],
                "high": [0.1, 0.4, 0.6, 0.2],
            },
        },
        "sections": [
            {
                "id": "sec_001",
                "label": "intro",
                "start_ms": 0,
                "end_ms": 4000,
                "start_frame": 0,
                "end_frame": 96,
                "mean_energy": 0.3,
                "peak_energy": 0.5,
                "confidence": 0.85,
            },
            {
                "id": "sec_002",
                "label": "interlude",
                "start_ms": 4000,
                "end_ms": 10000,
                "start_frame": 96,
                "end_frame": 240,
                "mean_energy": 0.6,
                "peak_energy": 0.9,
                "confidence": 0.88,
            },
        ],
        "lyrics": {
            "aligned_audio_sha256": HASH_B,
            "source_format": "lrc",
            "source_relpath": "inputs/demo.lrc",
            "source_sha256": HASH_C,
            "language": "zh-CN+en",
            "lines": [
                {
                    "index": 1,
                    "id": "lyr_001",
                    "start_ms": 500,
                    "end_ms": 3500,
                    "start_frame": 12,
                    "end_frame": 84,
                    "text": "星河落入深夜的窗台",
                    "translation": "Starlight falls onto the midnight window",
                    "section_id": "sec_001",
                }
            ],
        },
    }


def sample_hybrid_render_job() -> dict:
    return {
        "schema_version": HYBRID_RENDER_JOB_SCHEMA_VERSION,
        "job_id": "job_001",
        "project_id": "proj_mv_01",
        "idempotency_key": "proj_mv_01:job_001:v1",
        "render_mode": "hybrid_composite",
        "paid": False,
        "created_at": "2026-12-29T12:01:00.000Z",
        "inputs": {
            "audio": {"relpath": "work/music_timeline_48k.wav", "sha256": HASH_B},
            "music_timeline": {"relpath": "work/music_timeline.json", "sha256": HASH_C},
        },
        "output_spec": {
            "aspect_preset": "16:9",
            "width": 1920,
            "height": 1080,
            "fps": 24,
            "color_space": "bt709",
            "pixel_format": "yuv420p",
            "video_codec": "libx264",
            "crf": 16,
            "audio_codec": "aac",
            "audio_sample_rate_hz": 48000,
            "audio_bitrate_kbps": 192,
            "output_relpath": "outputs/final_16x9.mp4",
            "clean_output_relpath": "outputs/clean_16x9.mp4",
            "preview_thumbnail_relpath": "outputs/thumb_16x9.jpg",
            "preview_sheet_relpath": "outputs/sheet_16x9.jpg",
        },
        "assets": [
            {
                "asset_id": "plate_01",
                "kind": "image",
                "relpath": "inputs/cover.png",
                "sha256": HASH_D,
                "license": "CC0-1.0",
            },
            {
                "asset_id": "clip_01",
                "kind": "video",
                "relpath": "inputs/seed_clip.mp4",
                "sha256": HASH_E,
                "source_tag": "local_prerender",
            },
        ],
        "shots": [
            {
                "shot_id": "shot_01",
                "kind": "template",
                "timing": {"mode": "frames", "start_frame": 0, "end_frame": 120},
                "template_id": "atmos.starfield_drift",
                "template_version": "1.0.0",
                "params": {
                    "palette": ["#0B1026", "#2B3A67", "#E8F1F2"],
                    "seed": 101,
                    "grain": 0.0,
                    "audio_reactive": {"enabled": True, "source": "rms", "gain": 1.0},
                    "camera": {"motion": "push_in", "amount": 0.12},
                },
                "transition_in": {"kind": "cut", "frames": 0},
            },
            {
                "shot_id": "shot_02",
                "kind": "prerendered_clip",
                "timing": {"mode": "frames", "start_frame": 120, "end_frame": 240},
                "asset_id": "clip_01",
                "fit": "cover",
                "in_frame": 0,
                "out_frame": 120,
                "speed": 1.0,
                "loop_policy": "loop",
                "mute_source_audio": True,
                "transition_in": {"kind": "dissolve", "frames": 8},
            },
        ],
        "lyrics_overlay": {
            "mode": "overlay_layer",
            "font_family": "PingFang SC",
            "font_asset_id": None,
            "font_size_px": 48,
            "safe_margin_ratio": {"horizontal": 0.08, "vertical": 0.08},
            "position": "bottom_center",
            "colors": {
                "primary_hex": "#FFFFFF",
                "secondary_hex": "#D0E0FF",
                "outline_hex": "#0A0E1A",
                "outline_width_px": 3.0,
                "shadow_opacity": 0.65,
            },
            "animation": "fade",
            "bilingual_layout": "stacked_below",
            "translation_scale": 0.72,
        },
        "qa_policy": {
            "max_cut_beat_offset_ms": 80,
            "black_frame_luma_max": 16.0,
            "max_consecutive_black_frames": 12,
            "freeze_frame_mad_max": 0.5,
            "max_freeze_ms": 2500,
            "silence_db_threshold": -60.0,
            "max_silence_ms": 3000,
            "flash_step_mad": 32.0,
            "require_lyric_safe_margin": True,
            "disk_budget_mb": 2048,
            "cleanup_temp_cache": True,
        },
    }


def sample_receipt() -> dict:
    return {
        "schema_version": RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
        "job_id": "job_001",
        "project_id": "proj_mv_01",
        "idempotency_key": "proj_mv_01:job_001:v1",
        "input_job_sha256": HASH_A,
        "timeline_sha256": HASH_C,
        "render_mode": "code_motion",
        "paid": False,
        "status": "ok",
        "exit_code": 0,
        "started_at": "2026-12-29T12:01:00.000Z",
        "finished_at": "2026-12-29T12:01:12.500Z",
        "next_action": None,
        "errors": [],
        "artifacts": [
            {
                "role": "final_mv",
                "relpath": "outputs/final_16x9.mp4",
                "size_bytes": 1024000,
                "sha256": HASH_D,
                "plan_stamp": hybrid_plan_stamp("final_mv", {"job": HASH_A, "music_timeline": HASH_C}),
            },
            {
                "role": "clean_mv",
                "relpath": "outputs/clean_16x9.mp4",
                "size_bytes": 998000,
                "sha256": HASH_E,
                "plan_stamp": hybrid_plan_stamp("clean_mv", {"job": HASH_A, "music_timeline": HASH_C}),
            },
        ],
        "media_probe": {
            "frame_count": 240,
            "fps_int": 24,
            "avg_fps": 24.0,
            "width": 1920,
            "height": 1080,
            "duration_ms": 10000,
            "video_codec": "h264",
            "audio_codec": "aac",
            "audio_sample_rate_hz": 48000,
            "audio_channels": 2,
            "pix_fmt": "yuv420p",
            "color_space": "bt709",
            "color_primaries": "bt709",
            "color_transfer": "bt709",
            "integrated_lufs": -14.2,
            "true_peak_dbtp": -1.5,
            "pcm_sha256": HASH_B,
        },
        "qa": {
            "verify_ok": True,
            "beat_cut_sync": {
                "threshold_ms": 80,
                "cuts_evaluated": 1,
                "max_offset_ms": 0,
                "mean_offset_ms": 0,
                "p95_offset_ms": 0,
                "pass": True,
                "outliers": [],
            },
            "anomalies": {
                "black_frames": {"detected": False, "count": 0, "max_consecutive": 0, "ranges": []},
                "freeze_frames": {"detected": False, "count": 0, "max_duration_ms": 0, "shot_ids": []},
                "silence_gaps": {"detected": False, "count": 0, "max_duration_ms": 0, "ranges_ms": []},
                "flash_frames": {"detected": False, "count": 0, "frames": []},
            },
            "lyric_safe_margin": {
                "checked": True,
                "mode": "overlay_layer",
                "pass": True,
                "min_horizontal_margin_ratio": 0.14,
                "min_vertical_margin_ratio": 0.10,
                "overflow_line_ids": [],
            },
            "unchecked": ["creative_approval"],
            "rework_shots": [],
        },
        "reproducibility": {
            "avs_version": "0.1.0.dev0",
            "template_catalog_version": "1.0.0",
            "templates_used": [
                {"template_id": "atmos.starfield_drift", "template_version": "1.0.0", "shot_count": 1}
            ],
            "input_digests": {"job": HASH_A, "music_timeline": HASH_C},
            "ffmpeg_version": "9.1",
            "ffprobe_version": "9.1",
            "python_version": "3.12.16",
            "platform": "darwin-arm64",
            "render_elapsed_ms": 12500,
            "peak_temp_disk_mb": 42.5,
            "temp_cache_cleaned": True,
        },
    }


def _collect_property_keys(node: object, found: list[str], path: str = "$") -> None:
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            for key in props:
                found.append(f"{path}.{key}")
        for key, value in node.items():
            _collect_property_keys(value, found, f"{path}.{key}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _collect_property_keys(item, found, f"{path}[{idx}]")


def _check_all_objects_closed(node: object, violations: list[str], path: str = "$") -> None:
    if isinstance(node, dict):
        if node.get("type") == "object":
            if node.get("additionalProperties") is not False:
                violations.append(path)
        for key, value in node.items():
            _check_all_objects_closed(value, violations, f"{path}.{key}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _check_all_objects_closed(item, violations, f"{path}[{idx}]")


def _check_all_if_blocks_require_discriminators(node: object, violations: list[str], path: str = "$") -> None:
    if isinstance(node, dict):
        if isinstance(node.get("if"), dict):
            req = node["if"].get("required")
            if not isinstance(req, list) or not req:
                violations.append(path)
        for key, value in node.items():
            _check_all_if_blocks_require_discriminators(value, violations, f"{path}.{key}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _check_all_if_blocks_require_discriminators(item, violations, f"{path}[{idx}]")


class FrozenContractSchemaTests(unittest.TestCase):
    def test_zero_second_suffix_keys_across_all_three_schemas(self) -> None:
        """Hard frozen rule #2: NO property key ending with _s or _seconds in any schema."""
        for version in (
            MUSIC_TIMELINE_SCHEMA_VERSION,
            HYBRID_RENDER_JOB_SCHEMA_VERSION,
            RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
        ):
            schema = load_schema(version)
            keys: list[str] = []
            _collect_property_keys(schema, keys)
            bad = [
                k for k in keys
                if k.rsplit(".", 1)[-1].endswith("_s") or k.rsplit(".", 1)[-1].endswith("_seconds")
            ]
            self.assertEqual(bad, [], f"Forbidden _s/_seconds keys in {version}: {bad}")

    def test_all_object_nodes_enforce_additional_properties_false(self) -> None:
        for version in (
            MUSIC_TIMELINE_SCHEMA_VERSION,
            HYBRID_RENDER_JOB_SCHEMA_VERSION,
            RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
        ):
            schema = load_schema(version)
            violations: list[str] = []
            _check_all_objects_closed(schema, violations)
            self.assertEqual(violations, [], f"Unclosed object schemas in {version}: {violations}")

    def test_schemas_are_valid_draft_2020_12_and_accept_positive_samples(self) -> None:
        pairs = [
            (MUSIC_TIMELINE_SCHEMA_VERSION, sample_music_timeline(), validate_music_timeline),
            (HYBRID_RENDER_JOB_SCHEMA_VERSION, sample_hybrid_render_job(), validate_hybrid_render_job),
            (RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION, sample_receipt(), validate_render_artifact_receipt),
        ]
        for version, doc, validator in pairs:
            res = validator(doc)
            self.assertTrue(res["ok"], f"{version} stdlib errors: {res['errors']}")
            if Draft202012Validator is not None:
                schema = load_schema(version)
                Draft202012Validator.check_schema(schema)
                errs = list(Draft202012Validator(schema).iter_errors(doc))
                self.assertEqual(errs, [], f"{version} jsonschema errors: {errs}")

    def test_all_if_blocks_declare_explicit_required_keys(self) -> None:
        """Prevent vacuous-truth Draft 2020-12 / Ajv if-blocks when properties are omitted."""
        for version in (
            MUSIC_TIMELINE_SCHEMA_VERSION,
            HYBRID_RENDER_JOB_SCHEMA_VERSION,
            RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION,
        ):
            schema = load_schema(version)
            violations: list[str] = []
            _check_all_if_blocks_require_discriminators(schema, violations)
            self.assertEqual(violations, [], f"if-blocks missing required in {version}: {violations}")

    def test_section_labels_and_template_allowlist_counts(self) -> None:
        self.assertEqual(
            SECTION_LABELS,
            ("intro", "verse", "pre_chorus", "chorus", "bridge", "interlude", "outro"),
        )
        self.assertEqual(len(TEMPLATE_ALLOWLIST), 14)


class ContractSecurityAndBoundaryTests(unittest.TestCase):
    # --- Strict JSON & path safety ---
    def test_reject_duplicate_json_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "dup.json"
            p.write_text('{"a": 1, "a": 2}', encoding="utf-8")
            with self.assertRaises(ContractError):
                load_contract_json(p)

    def test_reject_nan_and_infinity_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for payload in ('{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}'):
                p = Path(td) / "bad.json"
                p.write_text(payload, encoding="utf-8")
                with self.assertRaises(ContractError):
                    load_contract_json(p)

    def test_reject_oversized_json_over_1mib(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "big.json"
            p.write_bytes(b'{"x":"' + b"a" * MAX_CONTRACT_BYTES + b'"}')
            with self.assertRaises(ContractError) as ctx:
                load_contract_json(p)
            self.assertEqual(ctx.exception.code, "payload_too_large")

    def test_reject_unsafe_relative_paths(self) -> None:
        bad_paths = [
            "/etc/passwd",
            "https://example.com/a.mp4",
            "file:///tmp/a.mp4",
            "../secret.wav",
            "inputs/../../secret.wav",
            "inputs\\windows.wav",
            "C:/audio.wav",
            "inputs/./a.wav",
            "inputs//a.wav",
            "inputs/trailing.",
            "inputs/CON.wav",
            "",
        ]
        for bad in bad_paths:
            self.assertFalse(is_contract_relpath(bad), f"Should reject {bad!r}")
        self.assertTrue(is_contract_relpath("inputs/demo_30s.wav"))
        self.assertTrue(is_contract_relpath("outputs/final_16x9.mp4", extensions=(".mp4",)))
        self.assertFalse(is_contract_relpath("outputs/final.mov", extensions=(".mp4",)))

    def test_workspace_rejects_user_symlink_and_allows_tmp_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = validate_workspace_root(td)
            real = root / "inputs" / "real.wav"
            real.parent.mkdir()
            real.write_bytes(b"RIFF")
            link = root / "inputs" / "link.wav"
            os.symlink(real, link)
            self.assertEqual(
                resolve_workspace_relpath(root, "inputs/real.wav"), real.resolve()
            )
            with self.assertRaises(ContractError) as ctx:
                resolve_workspace_relpath(root, "inputs/link.wav")
            self.assertEqual(ctx.exception.code, "symlink_rejected")

            # Symlink workspace itself must fail (both absolute and relative paths)
            ws_link = Path(td) / "ws_link"
            os.symlink(real.parent, ws_link)
            with self.assertRaises(ContractError) as ctx_abs:
                validate_workspace_root(ws_link)
            self.assertEqual(ctx_abs.exception.code, "unsafe_workspace_symlink")

            sub = root / "sub"
            sub.mkdir()
            prev_cwd = os.getcwd()
            try:
                os.chdir(root)
                for rel_ws in ("./ws_link", "ws_link", "sub/../ws_link"):
                    with self.assertRaises(ContractError) as ctx_rel:
                        validate_workspace_root(rel_ws)
                    self.assertEqual(ctx_rel.exception.code, "unsafe_workspace_symlink")
            finally:
                os.chdir(prev_cwd)

    def test_timeline_16mib_cap_allows_over_1mib_and_rejects_over_16mib(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p_ok = Path(td) / "tl_2mib.json"
            p_ok.write_bytes(b'{"pad":"' + b"x" * (2 * 1024 * 1024) + b'"}')
            doc, digest = load_contract_json(p_ok, max_bytes=MAX_TIMELINE_BYTES)
            self.assertEqual(len(doc["pad"]), 2 * 1024 * 1024)
            self.assertEqual(len(digest), 64)

            p_big = Path(td) / "tl_17mib.json"
            p_big.write_bytes(b'{"pad":"' + b"x" * (MAX_TIMELINE_BYTES + 1024) + b'"}')
            with self.assertRaises(ContractError) as ctx:
                load_contract_json(p_big, max_bytes=MAX_TIMELINE_BYTES)
            self.assertEqual(ctx.exception.code, "payload_too_large")

    # --- music_timeline.v1 negative cases ---
    def test_timeline_rejects_instrumental_label(self) -> None:
        doc = sample_music_timeline()
        doc["sections"][1]["label"] = "instrumental"
        self.assertFalse(validate_music_timeline(doc)["ok"])

    def test_timeline_rejects_mismatched_aligned_audio_sha256(self) -> None:
        doc = sample_music_timeline()
        doc["lyrics"]["aligned_audio_sha256"] = HASH_A
        res = validate_music_timeline(doc)
        self.assertFalse(res["ok"])
        self.assertTrue(any("aligned_audio_sha256" in e for e in res["errors"]))

    def test_timeline_rejects_zero_based_lyric_index(self) -> None:
        doc = sample_music_timeline()
        doc["lyrics"]["lines"][0]["index"] = 0
        self.assertFalse(validate_music_timeline(doc)["ok"])

    def test_timeline_rejects_non_48khz_audio(self) -> None:
        doc = sample_music_timeline()
        doc["audio"]["sample_rate_hz"] = 44100
        self.assertFalse(validate_music_timeline(doc)["ok"])

    def test_timeline_rejects_gapped_sections(self) -> None:
        doc = sample_music_timeline()
        doc["sections"][1]["start_frame"] = 100
        self.assertFalse(validate_music_timeline(doc)["ok"])

    def test_timeline_rejects_none_lyrics_with_lines(self) -> None:
        doc = sample_music_timeline()
        doc["lyrics"]["source_format"] = "none"
        doc["lyrics"]["source_relpath"] = None
        doc["lyrics"]["source_sha256"] = None
        self.assertFalse(validate_music_timeline(doc)["ok"])
        doc["lyrics"]["lines"] = []
        self.assertTrue(validate_music_timeline(doc)["ok"])

    def test_timeline_rejects_extra_property_and_seconds_key(self) -> None:
        doc = sample_music_timeline()
        doc["extra_field"] = 123
        self.assertFalse(validate_music_timeline(doc)["ok"])
        doc2 = sample_music_timeline()
        doc2["audio"]["duration_s"] = 10.0
        res = validate_music_timeline(doc2)
        self.assertFalse(res["ok"])
        self.assertTrue(any("_s" in e for e in res["errors"]))

    # --- hybrid_render_job.v1 negative cases ---
    def test_job_rejects_paid_true_fail_closed(self) -> None:
        doc = sample_hybrid_render_job()
        doc["paid"] = True
        res = validate_hybrid_render_job(doc)
        self.assertFalse(res["ok"])
        self.assertTrue(any("paid_mode_forbidden" in e for e in res["errors"]))

    def test_job_rejects_non_allowlisted_template(self) -> None:
        doc = sample_hybrid_render_job()
        doc["shots"][0]["template_id"] = "shell.exec_ffmpeg"
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_invalid_fps(self) -> None:
        doc = sample_hybrid_render_job()
        doc["output_spec"]["fps"] = 60
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_mismatched_aspect_dimensions(self) -> None:
        doc = sample_hybrid_render_job()
        doc["output_spec"]["aspect_preset"] = "9:16"
        # width/height still 1920x1080
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])
        doc["output_spec"]["width"] = 1080
        doc["output_spec"]["height"] = 1920
        self.assertTrue(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_clean_output_colliding_with_final(self) -> None:
        doc = sample_hybrid_render_job()
        doc["output_spec"]["clean_output_relpath"] = doc["output_spec"]["output_relpath"]
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_url_in_audio_input(self) -> None:
        doc = sample_hybrid_render_job()
        doc["inputs"]["audio"]["relpath"] = "https://cdn.example.com/song.wav"
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_markup_injection_in_title_text(self) -> None:
        doc = sample_hybrid_render_job()
        doc["shots"][0]["params"]["title_text"] = "<script>alert(1)</script>"
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_ken_burns_without_plate_asset(self) -> None:
        doc = sample_hybrid_render_job()
        doc["shots"][0]["template_id"] = "plate.ken_burns_image"
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])
        doc["shots"][0]["params"]["plate_asset_id"] = "plate_01"
        self.assertTrue(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_duplicate_shot_id(self) -> None:
        doc = sample_hybrid_render_job()
        doc["shots"][1]["shot_id"] = "shot_01"
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])

    def test_job_rejects_cut_transition_with_nonzero_frames(self) -> None:
        doc = sample_hybrid_render_job()
        doc["shots"][0]["transition_in"] = {"kind": "cut", "frames": 4}
        self.assertFalse(validate_hybrid_render_job(doc)["ok"])

    def test_job_code_motion_forbids_prerendered_clip_and_paid_true_in_schema_and_runtime(self) -> None:
        # P1-1: code_motion + prerendered_clip rejected by both stdlib and Draft 2020-12
        doc_clip = sample_hybrid_render_job()
        doc_clip["render_mode"] = "code_motion"
        res_clip = validate_hybrid_render_job(doc_clip)
        self.assertFalse(res_clip["ok"])
        self.assertTrue(any("code_motion_forbids_prerendered_clip" in e for e in res_clip["errors"]))
        if Draft202012Validator is not None:
            schema = load_schema(HYBRID_RENDER_JOB_SCHEMA_VERSION)
            self.assertTrue(list(Draft202012Validator(schema).iter_errors(doc_clip)))

        # P2-3: paid: true rejected directly by schema across ALL render modes
        for mode in ("code_motion", "ai_video", "hybrid_composite"):
            doc_paid = sample_hybrid_render_job()
            doc_paid["render_mode"] = mode
            if mode == "code_motion":
                doc_paid["shots"] = [doc_paid["shots"][0]]
            doc_paid["paid"] = True
            self.assertFalse(validate_hybrid_render_job(doc_paid)["ok"])
            if mode == "code_motion":
                self.assertFalse(validate_hybrid_render_job(doc_paid, allow_paid=True)["ok"])
            if Draft202012Validator is not None:
                schema = load_schema(HYBRID_RENDER_JOB_SCHEMA_VERSION)
                self.assertTrue(
                    list(Draft202012Validator(schema).iter_errors(doc_paid)),
                    f"Schema must reject paid=true for render_mode={mode}",
                )

    def test_job_allows_lyrics_overlay_none_and_omitted_lyrics_overlay(self) -> None:
        # P2-2: {"mode": "none"} must NOT trigger CustomAssetFont font_asset_id requirement
        doc_none = sample_hybrid_render_job()
        doc_none["lyrics_overlay"] = {"mode": "none"}
        res_none = validate_hybrid_render_job(doc_none)
        self.assertTrue(res_none["ok"], res_none["errors"])
        if Draft202012Validator is not None:
            schema = load_schema(HYBRID_RENDER_JOB_SCHEMA_VERSION)
            self.assertEqual(list(Draft202012Validator(schema).iter_errors(doc_none)), [])

        # P2-2: omitting lyrics_overlay completely must pass schema & resolve default overlay_layer
        doc_omit = sample_hybrid_render_job()
        del doc_omit["lyrics_overlay"]
        res_omit = validate_hybrid_render_job(doc_omit)
        self.assertTrue(res_omit["ok"], res_omit["errors"])
        self.assertEqual(effective_lyrics_overlay(doc_omit)["mode"], "overlay_layer")
        if Draft202012Validator is not None:
            schema = load_schema(HYBRID_RENDER_JOB_SCHEMA_VERSION)
            self.assertEqual(list(Draft202012Validator(schema).iter_errors(doc_omit)), [])

    def test_job_rejects_unsupported_template_version(self) -> None:
        # P2-5
        doc = sample_hybrid_render_job()
        doc["shots"][0]["template_version"] = "99.0.0"
        res = validate_hybrid_render_job(doc)
        self.assertFalse(res["ok"])
        self.assertTrue(any("unsupported_template_version" in e for e in res["errors"]))

    # --- render_artifact_receipt.v1 negative cases ---
    def test_receipt_binds_video_roles_and_all_asset_digests(self) -> None:
        doc = sample_receipt()
        final, clean = doc["artifacts"]
        self.assertNotEqual(final["plan_stamp"], clean["plan_stamp"])
        final["plan_stamp"], clean["plan_stamp"] = clean["plan_stamp"], final["plan_stamp"]
        result = validate_render_artifact_receipt(doc)
        self.assertEqual(sum("plan_stamp" in error for error in result["errors"]), 2)
        doc = sample_receipt()
        doc["reproducibility"]["input_digests"]["asset:clip"] = HASH_E
        self.assertFalse(validate_render_artifact_receipt(doc)["ok"])

    def test_receipt_rejects_status_exit_code_mismatch(self) -> None:
        doc = sample_receipt()
        doc["exit_code"] = 2
        self.assertFalse(validate_render_artifact_receipt(doc)["ok"])

    def test_receipt_rejects_ok_without_final_mv(self) -> None:
        doc = sample_receipt()
        doc["artifacts"] = [a for a in doc["artifacts"] if a["role"] != "final_mv"]
        self.assertFalse(validate_render_artifact_receipt(doc)["ok"])
        if Draft202012Validator is not None:
            schema = load_schema(RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION)
            self.assertTrue(list(Draft202012Validator(schema).iter_errors(doc)))

    def test_receipt_rejects_ok_with_beat_sync_failure(self) -> None:
        doc = sample_receipt()
        doc["qa"]["beat_cut_sync"]["pass"] = False
        self.assertFalse(validate_render_artifact_receipt(doc)["ok"])

    def test_receipt_p2_3_code_motion_paid_true_and_ok_blocker_error_rejected(self) -> None:
        schema = (
            load_schema(RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION)
            if Draft202012Validator is not None
            else None
        )

        # (a) code_motion + paid=true rejected in both stdlib & Draft 2020-12
        doc_paid = sample_receipt()
        doc_paid["render_mode"] = "code_motion"
        doc_paid["paid"] = True
        self.assertFalse(validate_render_artifact_receipt(doc_paid)["ok"])
        if Draft202012Validator is not None and schema is not None:
            self.assertTrue(list(Draft202012Validator(schema).iter_errors(doc_paid)))

        # (b) status="ok" + blocker error rejected in both stdlib & Draft 2020-12
        doc_blocker = sample_receipt()
        doc_blocker["errors"] = [
            {
                "code": "unexpected_blocker",
                "severity": "blocker",
                "message": "blocker must not appear in ok receipt",
                "retryable": False,
            }
        ]
        self.assertFalse(validate_render_artifact_receipt(doc_blocker)["ok"])
        if Draft202012Validator is not None and schema is not None:
            self.assertTrue(list(Draft202012Validator(schema).iter_errors(doc_blocker)))

        # status="ok" + warning-only error remains valid
        doc_warn = sample_receipt()
        doc_warn["errors"] = [
            {
                "code": "advisory_notice",
                "severity": "warning",
                "message": "non-blocking advisory warning",
                "retryable": False,
            }
        ]
        self.assertTrue(validate_render_artifact_receipt(doc_warn)["ok"])
        if Draft202012Validator is not None and schema is not None:
            self.assertEqual(list(Draft202012Validator(schema).iter_errors(doc_warn)), [])

    def test_receipt_rejects_failed_without_errors_or_next_action(self) -> None:
        doc = copy.deepcopy(sample_receipt())
        doc["status"] = "failed"
        doc["exit_code"] = 1
        doc["errors"] = []
        doc["next_action"] = None
        self.assertFalse(validate_render_artifact_receipt(doc)["ok"])
        doc["next_action"] = "fix_job_input"
        doc["errors"] = [
            {
                "code": "paid_mode_forbidden",
                "severity": "blocker",
                "message": "Phase 1 forbids paid=true",
                "retryable": False,
            }
        ]
        self.assertTrue(validate_render_artifact_receipt(doc)["ok"])

    def test_receipt_accepts_needs_review_with_rework_shots(self) -> None:
        doc = copy.deepcopy(sample_receipt())
        doc["status"] = "needs_review"
        doc["exit_code"] = 2
        doc["next_action"] = "rework_offbeat_shots"
        doc["qa"]["verify_ok"] = False
        doc["qa"]["beat_cut_sync"]["pass"] = False
        doc["qa"]["beat_cut_sync"]["max_offset_ms"] = 125
        doc["qa"]["beat_cut_sync"]["outliers"] = [
            {"shot_id": "shot_02", "cut_frame": 123, "nearest_beat_frame": 120, "offset_ms": 125}
        ]
        doc["qa"]["rework_shots"] = [
            {
                "shot_id": "shot_02",
                "severity": "blocker",
                "reasons": ["beat_sync_exceeded"],
                "frame_range": [123, 240],
                "detail": "Cut at frame 123 deviates 125 ms from beat frame 120 (> 80 ms)",
            }
        ]
        res = validate_render_artifact_receipt(doc)
        self.assertTrue(res["ok"], res["errors"])
        if Draft202012Validator is not None:
            schema = load_schema(RENDER_ARTIFACT_RECEIPT_SCHEMA_VERSION)
            self.assertEqual(list(Draft202012Validator(schema).iter_errors(doc)), [])


if __name__ == "__main__":
    unittest.main()
