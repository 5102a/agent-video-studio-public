"""Unit tests for deterministic disk budgets and ownership-scoped cache pruning."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import avs.inspect_take as inspect_take_module
from avs import budget, chapters, jobs, media, sound
from avs.inspect_take import inspect_take


def _run_cli(*args: str) -> tuple[subprocess.CompletedProcess[bytes], dict]:
    result = subprocess.run(
        [sys.executable, "-B", "-m", "avs.budget", *args],
        cwd=".",
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    payload = json.loads(result.stdout.decode("utf-8"))
    return result, payload


def _make_reparse_link(link: Path, target: Path) -> None:
    """Create a symlink when allowed, otherwise a Windows directory junction."""
    try:
        os.symlink(target, link, target_is_directory=True)
        if link.is_symlink() or budget._is_link_or_reparse(link):
            return
    except OSError:
        pass
    if os.name == "nt":
        import _winapi

        try:
            _winapi.CreateJunction(str(target), str(link))
        except OSError:
            pass
        if os.path.lexists(link) and budget._is_link_or_reparse(link):
            return
        result = subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0 and budget._is_link_or_reparse(link):
            return
    raise unittest.SkipTest("symlink/junction creation is unavailable on this host")


def _remove_reparse_link(link: Path) -> None:
    """Remove a directory symlink or Windows junction without following it."""
    if os.name == "nt":
        os.rmdir(link)
    else:
        os.unlink(link)


class EstimateBudgetTests(unittest.TestCase):
    def test_typical_1080p_24fps_one_minute_relationships(self) -> None:
        doc = budget.estimate_budget(1920, 1080, 24, 1440)
        self.assertEqual(doc["schema_version"], budget.SCHEMA_VERSION)
        self.assertEqual(doc["pcm_bytes"], 11_520_000)
        self.assertEqual(doc["ffv1_estimate_bytes"], 6_718_464_000)
        self.assertEqual(doc["final_mp4_estimate_bytes"], 2_351_462_400)
        self.assertEqual(doc["working_bytes"], 9_081_446_400)
        self.assertEqual(doc["cache_bytes"], 6_729_984_000)
        self.assertEqual(doc["total_bytes"], 15_811_430_400)
        self.assertEqual(doc["safety_margin_bytes"], 3_162_286_080)
        self.assertEqual(doc["recommended_free_bytes"], 18_973_716_480)
        self.assertGreaterEqual(
            doc["total_bytes"],
            doc["pcm_bytes"] + doc["ffv1_estimate_bytes"],
        )
        self.assertIn("estimate_note", doc)
        self.assertIn("FFV1", doc["estimate_note"])
        self.assertIn("formula", doc)

    def test_audio_zero_no_cache_and_fraction_rounds_up(self) -> None:
        zero = budget.estimate_budget(640, 360, 24, 240, audio_seconds=0, cache_enabled=False)
        self.assertEqual(zero["pcm_bytes"], 0)
        self.assertEqual(zero["cache_bytes"], 0)
        fraction = budget.estimate_budget(
            640,
            360,
            24,
            240,
            audio_seconds=1.0001,
            margin_ratio=0.1234,
        )
        self.assertEqual(fraction["pcm_bytes"], 192_020)
        self.assertGreater(
            fraction["recommended_free_bytes"],
            fraction["total_bytes"],
        )
        self.assertEqual(
            fraction["safety_margin_bytes"],
            fraction["total_bytes"] * 1234 // 10_000
            + (fraction["total_bytes"] * 1234 % 10_000 > 0),
        )
        self.assertEqual(
            budget.estimate_budget(640, 360, 24, 240, audio_seconds=1.0001),
            budget.estimate_budget(640, 360, 24, 240, audio_seconds=1.0001),
        )

    def test_invalid_parameters_raise_value_error(self) -> None:
        base = {
            "width": 640,
            "height": 360,
            "fps": 24,
            "frames": 240,
            "audio_seconds": 10,
            "jobs": 1,
            "cache_enabled": True,
        }
        bad_cases = [
            {"width": True},
            {"width": -2},
            {"height": -2},
            {"height": 359},
            {"fps": 0},
            {"fps": 121},
            {"frames": -1},
            {"frames": 0},
            {"frames": 10_000_001},
            {"audio_seconds": -1},
            {"jobs": 0},
            {"jobs": 5},
            {"jobs": True},
            {"cache_enabled": 1},
            {"width": 4098},
            {"margin_ratio": -0.01},
            {"margin_ratio": 1.01},
            {"margin_ratio": True},
            {"audio_seconds": float("nan")},
        ]
        for overrides in bad_cases:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                budget.estimate_budget(**(base | overrides))

    def test_staged_disk_and_memory_budget_is_recomputable(self) -> None:
        doc = budget.estimate_budget(1920, 1080, 24, 1440)
        self.assertEqual(set(doc["stages"]), {"chapter", "mix", "review", "final"})
        self.assertEqual(doc["memory_peak_bytes"], 70_886_912)
        self.assertEqual(doc["final_composition_peak_bytes"], 22_583_996_416)
        self.assertEqual(doc["stage_disk_peak_bytes"], 22_583_996_416)
        self.assertEqual(doc["total_peak_disk_bytes"], 22_583_996_416)
        self.assertEqual(doc["peak_safety_margin_bytes"], 4_516_799_284)
        self.assertEqual(doc["peak_recommended_free_bytes"], 27_100_795_700)
        self.assertIn("memory_peak_bytes", doc["formula"])
        self.assertIn("stage", doc["formula"])
        self.assertEqual(doc["constants"]["AUDIO_PCM_BYTES_PER_SECOND"], 192_000)
        self.assertEqual(doc["constants"]["AUDIO_FLOAT32_BYTES_PER_SECOND"], 384_000)
        self.assertEqual(doc["constants"]["INSPECT_FRAME_BYTES"], 2_304)
        self.assertEqual(doc["constants"]["FFV1_GOP_FRAMES"], 12)

        yuv_frame = 1920 * 1080 * 3 // 2
        gop_bytes = yuv_frame * 12
        seam = 960 * 2 * 2 * 2
        pcm = doc["pcm_bytes"]
        ffv1 = doc["ffv1_estimate_bytes"]
        mp4 = doc["final_mp4_estimate_bytes"]
        cache = doc["cache_bytes"]

        chapter = doc["stages"]["chapter"]
        chapter_temp = gop_bytes + pcm + 16 * 1024 * 1024
        self.assertEqual(chapter["temp_bytes"], chapter_temp)
        self.assertEqual(chapter["working_bytes"], pcm + ffv1)
        self.assertEqual(chapter["cache_bytes"], cache)
        self.assertEqual(
            chapter["peak_disk_bytes"],
            chapter["working_bytes"] + chapter_temp + cache,
        )
        self.assertEqual(
            chapter["memory_peak_bytes"],
            32 * 1024 * 1024 + gop_bytes + seam,
        )

        mix = doc["stages"]["mix"]
        self.assertEqual(mix["float32_track_bytes"], 23_040_000)
        self.assertEqual(mix["working_bytes"], pcm)
        self.assertEqual(mix["temp_bytes"], 34 * 23_040_000 + 16 * 1024 * 1024)
        self.assertEqual(mix["cache_bytes"], 0)
        self.assertEqual(
            mix["memory_peak_bytes"],
            32 * 1024 * 1024 + 34 * 384_000 + seam,
        )

        review = doc["stages"]["review"]
        self.assertEqual(review["working_bytes"], mp4)
        self.assertEqual(review["temp_bytes"], 8 * 1024 * 1024 + 2 * 1024 * 1024 + seam)
        self.assertEqual(review["cache_bytes"], cache)
        self.assertEqual(review["inspect_frames"], 1440)
        self.assertEqual(review["inspect_frame_buffer_bytes"], 1440 * 48 * 48)
        self.assertEqual(
            review["memory_peak_bytes"],
            32 * 1024 * 1024 + 1440 * 48 * 48 + 8 * 1024 * 1024 + seam,
        )

        final = doc["stages"]["final"]
        self.assertEqual(final["clip_snapshot_bytes"], ffv1)
        self.assertEqual(final["temp_bytes"], ffv1 + gop_bytes + 16 * 1024 * 1024)
        self.assertEqual(final["cache_bytes"], cache)
        self.assertEqual(
            final["memory_peak_bytes"],
            32 * 1024 * 1024 + gop_bytes + seam,
        )
        for stage in doc["stages"].values():
            self.assertEqual(
                stage["peak_disk_bytes"],
                stage["working_bytes"] + stage["temp_bytes"] + stage["cache_bytes"],
            )
        self.assertEqual(
            doc["total_peak_disk_bytes"],
            max(doc["total_bytes"], *(s["peak_disk_bytes"] for s in doc["stages"].values())),
        )
        self.assertEqual(
            doc["memory_peak_bytes"],
            max(stage["memory_peak_bytes"] for stage in doc["stages"].values()),
        )

    def test_stage_edges_jobs_and_boundary_determinism(self) -> None:
        zero = budget.estimate_budget(
            640,
            360,
            24,
            240,
            audio_seconds=0,
            cache_enabled=False,
        )
        self.assertEqual(zero["pcm_bytes"], 0)
        self.assertEqual(zero["cache_bytes"], 0)
        self.assertEqual(zero["stages"]["mix"]["peak_disk_bytes"], 0)
        self.assertEqual(zero["stages"]["mix"]["memory_peak_bytes"], 32 * 1024 * 1024)
        self.assertIn("audio_seconds=0", zero["stages"]["mix"]["formula"])
        for stage in zero["stages"].values():
            self.assertEqual(stage["cache_bytes"], 0)

        multi = budget.estimate_budget(640, 360, 24, 240, jobs=4)
        single = budget.estimate_budget(640, 360, 24, 240, jobs=1)
        final_memory = multi["stages"]["final"]["memory_peak_bytes"]
        chapter_memory = multi["stages"]["chapter"]["memory_peak_bytes"]
        gop_bytes = multi["stages"]["chapter"]["gop_bytes"]
        self.assertEqual(
            final_memory,
            32 * 1024 * 1024 + 4 * gop_bytes + 960 * 2 * 2 * 2,
        )
        self.assertEqual(chapter_memory, final_memory)
        self.assertEqual(multi["stages"]["chapter"]["jobs"], 4)
        self.assertEqual(single["stages"]["chapter"]["jobs"], 1)
        self.assertGreater(chapter_memory, single["stages"]["chapter"]["memory_peak_bytes"])
        chapter_peaks = [
            budget.estimate_budget(640, 360, 24, 240, jobs=j)["stages"]["chapter"][
                "memory_peak_bytes"
            ]
            for j in (1, 2, 3, 4)
        ]
        self.assertEqual(
            chapter_peaks,
            [32 * 1024 * 1024 + j * gop_bytes + 960 * 2 * 2 * 2 for j in (1, 2, 3, 4)],
        )
        self.assertEqual(chapter_peaks, sorted(chapter_peaks))
        self.assertEqual(len(set(chapter_peaks)), 4)

        maxed = budget.estimate_budget(
            4096,
            4096,
            120,
            10_000_000,
            audio_seconds=7200,
            jobs=4,
            cache_enabled=True,
            margin_ratio=1,
        )
        self.assertEqual(
            maxed["peak_recommended_free_bytes"],
            maxed["total_peak_disk_bytes"] * 2,
        )
        self.assertEqual(
            maxed,
            budget.estimate_budget(
                4096,
                4096,
                120,
                10_000_000,
                audio_seconds=7200,
                jobs=4,
                cache_enabled=True,
                margin_ratio=1,
            ),
        )

    def test_huge_numeric_inputs_raise_value_error_without_overflow(self) -> None:
        huge = 10**400
        finite_huge = sys.float_info.max
        cases = [
            ("margin_ratio", lambda: budget.estimate_budget(640, 360, 24, 24, margin_ratio=huge)),
            ("audio_seconds", lambda: budget.estimate_budget(640, 360, 24, 24, audio_seconds=huge)),
            (
                "margin_float",
                lambda: budget.estimate_budget(640, 360, 24, 24, margin_ratio=finite_huge),
            ),
            (
                "audio_float",
                lambda: budget.estimate_budget(640, 360, 24, 24, audio_seconds=finite_huge),
            ),
        ]
        for name, call in cases:
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as ctx:
                    call()
                self.assertNotIsInstance(ctx.exception, OverflowError)

    def test_high_precision_decimal_margin_has_no_silent_rounding(self) -> None:
        margin = 0.1234567890123456789
        doc = budget.estimate_budget(
            1920,
            1080,
            24,
            1440,
            audio_seconds=0,
            cache_enabled=False,
            margin_ratio=margin,
        )
        scaled = round(doc["total_bytes"] * margin)
        self.assertEqual(doc["safety_margin_bytes"], scaled)


class DiskBudgetTests(unittest.TestCase):
    def test_ok_shortfall_and_invalid_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(budget.shutil, "disk_usage") as usage:
                usage.return_value = types.SimpleNamespace(total=1000, used=400, free=600)
                ok = budget.check_disk_budget(root, 400, margin_ratio=0.2)
                self.assertTrue(ok["ok"])
                self.assertEqual(ok["required_with_margin"], 480)
                self.assertEqual(ok["shortfall_bytes"], 0)
                short = budget.check_disk_budget(root, 501, margin_ratio=0.2)
                self.assertFalse(short["ok"])
                self.assertEqual(short["required_with_margin"], 602)
                self.assertEqual(short["shortfall_bytes"], 2)
            with self.assertRaises(FileNotFoundError):
                budget.check_disk_budget(root / "missing-path", 1)

    def test_rejects_bad_margin_required_and_missing_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for margin in (-0.1, 1.1, True, float("nan")):
                with self.subTest(margin=margin), self.assertRaises(ValueError):
                    budget.check_disk_budget(root, 10, margin_ratio=margin)
            for required in (-1, True):
                with self.subTest(required=required), self.assertRaises(ValueError):
                    budget.check_disk_budget(root, required)
            with self.assertRaises(FileNotFoundError):
                budget.check_disk_budget(root / "absent", 1)
            self.assertEqual(list(root.iterdir()), [])

    def test_huge_byte_inputs_raise_value_error_without_overflow(self) -> None:
        huge = 10**400
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("required", lambda: budget.check_disk_budget(root, huge)),
                ("margin", lambda: budget.check_disk_budget(root, 1, margin_ratio=huge)),
                (
                    "available",
                    lambda: budget.check_disk_budget(root, 1, available_bytes=huge),
                ),
            ]
            for name, call in cases:
                with self.subTest(name=name):
                    with self.assertRaises(ValueError) as ctx:
                        call()
                    self.assertNotIsInstance(ctx.exception, OverflowError)
            self.assertEqual(list(root.iterdir()), [])


class StartBudgetTests(unittest.TestCase):
    def test_composite_gate_checks_stages_disk_and_memory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(
                budget.shutil,
                "disk_usage",
                side_effect=AssertionError("real disk usage must not be probed"),
            ):
                ok = budget.check_start_budget(
                    root,
                    width=1920,
                    height=1080,
                    fps=24,
                    frames=1440,
                    available_bytes=30_000_000_000,
                    memory_available_bytes=100_000_000,
                )
            self.assertEqual(ok["mode"], "start_budget")
            self.assertTrue(ok["ok"])
            self.assertTrue(ok["ready_for_start"])
            self.assertTrue(ok["disk_ok"])
            self.assertTrue(ok["memory_ok"])
            self.assertTrue(ok["memory_checked"])
            self.assertEqual(ok["blocked_stages"], [])
            self.assertEqual(ok["memory_peak_bytes"], 70_886_912)
            self.assertEqual(ok["total_peak_disk_bytes"], 22_583_996_416)
            self.assertEqual(ok["shortfall_bytes"], 0)
            self.assertEqual(ok["memory_shortfall_bytes"], 0)
            self.assertTrue(
                all(gate["shortfall_bytes"] == 0 for gate in ok["stage_results"].values())
            )
            self.assertTrue(all(gate["ok"] for gate in ok["stage_results"].values()))

            disk_short = budget.check_start_budget(
                root,
                width=1920,
                height=1080,
                fps=24,
                frames=1440,
                available_bytes=20_000_000_000,
                memory_available_bytes=100_000_000,
            )
            self.assertFalse(disk_short["ok"])
            self.assertFalse(disk_short["ready_for_start"])
            self.assertFalse(disk_short["disk_ok"])
            self.assertTrue(disk_short["memory_ok"])
            self.assertEqual(disk_short["blocked_stages"], ["final", "total"])
            for passed in ("chapter", "mix", "review", "memory"):
                self.assertEqual(disk_short["stage_shortfalls"][passed], 0)
            expected_gap = 27_100_795_700 - 20_000_000_000
            self.assertEqual(disk_short["stage_shortfalls"]["final"], expected_gap)
            self.assertEqual(disk_short["stage_shortfalls"]["total"], expected_gap)
            self.assertEqual(disk_short["shortfall_bytes"], expected_gap)
            self.assertEqual(disk_short["disk_shortfall_bytes"], expected_gap)
            self.assertEqual(disk_short["memory_shortfall_bytes"], 0)
            self.assertGreater(
                disk_short["stages"]["final"]["required_with_margin"],
                disk_short["available_bytes"],
            )

            memory_short = budget.check_start_budget(
                root,
                width=640,
                height=360,
                fps=24,
                frames=240,
                available_bytes=10_000_000_000,
                memory_available_bytes=1_000_000,
            )
            self.assertFalse(memory_short["ok"])
            self.assertTrue(memory_short["disk_ok"])
            self.assertFalse(memory_short["memory_ok"])
            self.assertEqual(memory_short["blocked_stages"], ["memory"])
            self.assertEqual(
                memory_short["memory_shortfall_bytes"],
                memory_short["memory_peak_bytes"] - 1_000_000,
            )
            self.assertEqual(memory_short["shortfall_bytes"], 0)

            with mock.patch.object(budget, "_probe_available_memory_bytes", return_value=None):
                unknown = budget.check_start_budget(
                    root,
                    width=640,
                    height=360,
                    fps=24,
                    frames=240,
                    available_bytes=10_000_000_000,
                )
            self.assertFalse(unknown["ok"])
            self.assertFalse(unknown["memory_checked"])
            self.assertFalse(unknown["memory_ok"])
            self.assertIn("memory", unknown["blocked_stages"])
            self.assertIsNone(unknown["memory_shortfall_bytes"])

    def test_start_gate_rejects_invalid_and_huge_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for overrides in (
                {"width": 641},
                {"height": -2},
                {"fps": 0},
                {"frames": 0},
                {"audio_seconds": 10**400},
                {"margin_ratio": 10**400},
                {"jobs": 5},
                {"cache_enabled": 1},
            ):
                with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                    budget.check_start_budget(
                        root,
                        **overrides,
                        available_bytes=10**9,
                        memory_available_bytes=10**9,
                    )
            for key in ("available_bytes", "memory_available_bytes"):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    budget.check_start_budget(root, **{key: 10**400})
            with self.assertRaises(ValueError) as ctx:
                budget.check_start_budget(
                    root,
                    width=640,
                    height=360,
                    fps=24,
                    frames=24,
                    available_bytes=10**9,
                    memory_available_bytes=10**9,
                    margin_ratio=sys.float_info.max,
                )
            self.assertNotIsInstance(ctx.exception, OverflowError)
            self.assertEqual(list(root.iterdir()), [])

    def test_disk_and_start_reject_windows_junction_and_child_paths(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows junction probe requires Windows")
        try:
            import _winapi
        except (ImportError, AttributeError) as exc:
            self.skipTest(f"_winapi unavailable: {type(exc).__name__}")
        create_junction = getattr(_winapi, "CreateJunction", None)
        if create_junction is None:
            self.skipTest("_winapi.CreateJunction unavailable on this host")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real"
            leaf = real / "leaf"
            leaf.mkdir(parents=True)
            link = base / "cache-link"
            try:
                create_junction(str(real), str(link))
            except OSError as exc:
                self.skipTest(
                    f"junction creation not permitted on this host: {type(exc).__name__}"
                )
            try:
                self.assertTrue(budget._is_link_or_reparse(link))
                for target in (
                    link,
                    link / "leaf",
                    link / "missing-leaf",
                    link / ".." / "real",
                ):
                    with self.subTest(target=str(target.relative_to(base))):
                        with self.assertRaisesRegex(budget.BudgetError, "reparse"):
                            budget.check_disk_budget(target, 1, available_bytes=10**9)
                        with self.assertRaisesRegex(budget.BudgetError, "reparse"):
                            budget.check_start_budget(
                                target,
                                frames=1,
                                available_bytes=10**9,
                                memory_available_bytes=10**9,
                            )
            finally:
                if os.path.lexists(link):
                    os.rmdir(link)


class OwnershipTests(unittest.TestCase):
    def test_register_update_negative_cases_and_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_root = root / "cache"
            cache_root.mkdir()
            (cache_root / "job-a").mkdir()
            (cache_root / "job-a" / "file.bin").write_bytes(b"abc")
            outside = root / "outside"
            outside.mkdir()
            _make_reparse_link(cache_root / "escape", outside)

            manifest = budget.register_owner(cache_root, "job-a", "job-a", 123)
            self.assertEqual(manifest["schema_version"], budget.OWNERSHIP_SCHEMA_VERSION)
            manifest = budget.register_owner(cache_root, "job-a", "job-a", 456)
            entry = manifest["entries"][0]
            self.assertEqual(entry["bytes"], 456)
            self.assertIn("T", entry["created_at"])

            for bad_dir in (
                "../outside",
                str(outside),
                "job-a\\sub",
                "C:/outside",
                "escape",
                "escape/sub",
                ".",
                "",
            ):
                with self.subTest(bad_dir=bad_dir), self.assertRaises(ValueError):
                    budget.register_owner(cache_root, "job-b", bad_dir, 1)
            for bad_owner in ("../evil", "a/b", "a\\b", "bad owner", "", "a..b"):
                with self.subTest(bad_owner=bad_owner), self.assertRaises(ValueError):
                    budget.register_owner(cache_root, bad_owner, "job-c", 1)
            with self.assertRaises(ValueError):
                budget.register_owner(cache_root, "job-b", "job-a", 1)
            updated = budget.register_owner(cache_root, "job-a", "job-b", 789)
            self.assertEqual(
                [(e["owner_id"], e["cache_dir"], e["bytes"]) for e in updated["entries"]],
                [("job-a", "job-a", 456), ("job-a", "job-b", 789)],
            )
            with self.assertRaises(ValueError):
                budget.register_owner(cache_root, "job-a", "job-a/sub", 1)
            with self.assertRaises(ValueError):
                budget.register_owner(cache_root, "job-b", "job-b", -1)
            self.assertFalse((outside / "escape" / "created").exists())

    def test_custom_manifest_must_stay_inside_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            budget.register_owner(
                cache_root, "job-a", "job-a", 1, manifest_name="owners.json"
            )
            self.assertTrue((cache_root / "owners.json").is_file())
            with self.assertRaises(ValueError):
                budget.register_owner(
                    cache_root, "job-b", "OWNERS.Json/nested", 1, manifest_name="owners.json"
                )
            for bad_name in ("../owners.json", str(cache_root / "x.json"), "sub/x.json", "a\\b"):
                with self.subTest(bad_name=bad_name), self.assertRaises(ValueError):
                    budget.plan_prune(cache_root, "job-a", 0, manifest_name=bad_name)
            (cache_root / "owners.json").write_bytes(b"{broken")
            (cache_root / "job-a").mkdir()
            (cache_root / "job-a" / "data.bin").write_bytes(b"keep")
            with self.assertRaises(budget.OwnershipManifestError):
                budget.plan_prune(cache_root, "job-a", 0, manifest_name="owners.json")
            self.assertTrue((cache_root / "job-a" / "data.bin").is_file())

    def test_manifest_corruption_rejects_without_deleting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            (cache_root / "job-a").mkdir()
            (cache_root / "job-a" / "data.bin").write_bytes(b"keep")
            budget.register_owner(cache_root, "job-a", "job-a", 100)
            manifest_path = cache_root / budget.OWNERSHIP_FILENAME
            for raw in (
                b"{broken",
                b'{"schema_version":"avs.cache_ownership.v1","entries":[],"extra":1}',
                b'{"schema_version":"wrong","entries":[]}',
                b'{"schema_version":"avs.cache_ownership.v1","entries":[{"owner_id":"x"}]}',
            ):
                with self.subTest(raw=raw[:16]):
                    manifest_path.write_bytes(raw)
                    with self.assertRaises(budget.OwnershipManifestError):
                        budget.apply_prune(cache_root, "job-a", 0, confirm=True)
                    self.assertTrue((cache_root / "job-a" / "data.bin").is_file())
            manifest_path.unlink()
            with self.assertRaises(budget.OwnershipManifestError):
                budget.apply_prune(cache_root, "job-a", 0, confirm=True)
            self.assertTrue((cache_root / "job-a" / "data.bin").is_file())

    def test_junction_root_and_parent_chain_rejected_before_manifest_write(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows junction probe requires Windows")
        try:
            import _winapi
        except (ImportError, AttributeError) as exc:
            self.skipTest(f"_winapi unavailable: {type(exc).__name__}")
        create_junction = getattr(_winapi, "CreateJunction", None)
        if create_junction is None:
            self.skipTest("_winapi.CreateJunction unavailable on this host")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real"
            leaf = real / "parent" / "leaf"
            leaf.mkdir(parents=True)
            victim = leaf / "payload.bin"
            victim.write_bytes(b"safe")
            root_link = base / "cache-link"
            parent_link = base / "linked-parent"
            created: list[Path] = []
            try:
                try:
                    create_junction(str(real), str(root_link))
                    created.append(root_link)
                    create_junction(str(real / "parent"), str(parent_link))
                    created.append(parent_link)
                except OSError as exc:
                    self.skipTest(
                        f"junction creation not permitted on this host: {type(exc).__name__}"
                    )
                self.assertTrue(budget._is_link_or_reparse(root_link))
                self.assertTrue(budget._is_link_or_reparse(parent_link))
                for cache_root in (
                    root_link,
                    root_link / "parent" / "leaf",
                    parent_link,
                    parent_link / "leaf",
                ):
                    with self.subTest(cache_root=cache_root.name), self.assertRaises(ValueError):
                        budget.register_owner(cache_root, "owner-x", "leaf", 3)
                self.assertFalse((real / "ownership.json").exists())
                self.assertFalse((leaf / "ownership.json").exists())
                self.assertEqual(victim.read_bytes(), b"safe")

                real_cache = real / "real-cache"
                real_cache.mkdir()
                (real_cache / "owned").mkdir()
                owned = real_cache / "owned" / "data.bin"
                owned.write_bytes(b"owned")
                budget.register_owner(real_cache, "owner-x", "owned", 5)
                manifest_before = (real_cache / "ownership.json").read_bytes()
                prune_link = base / "prune-link"
                create_junction(str(real_cache), str(prune_link))
                created.append(prune_link)
                for action in (
                    lambda: budget.plan_prune(prune_link, "owner-x", 0),
                    lambda: budget.apply_prune(prune_link, "owner-x", 0, confirm=True),
                ):
                    with self.assertRaises(ValueError):
                        action()
                self.assertTrue(owned.is_file())
                self.assertEqual((real_cache / "ownership.json").read_bytes(), manifest_before)
            finally:
                for link in reversed(created):
                    if os.path.lexists(link):
                        os.rmdir(link)

    def test_manifest_created_at_must_be_timezone_aware_datetime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            (cache_root / "owned").mkdir()
            data = cache_root / "owned" / "data.bin"
            data.write_bytes(b"keep")
            budget.register_owner(cache_root, "owner-a", "owned", 4)
            manifest_path = cache_root / "ownership.json"
            original = manifest_path.read_bytes()
            document = json.loads(original.decode("utf-8"))
            document["entries"][0]["created_at"] = "2026-01-01T08:00:00+08:00"
            manifest_path.write_text(json.dumps(document), encoding="utf-8")
            loaded = budget._load_manifest(cache_root)
            self.assertEqual(loaded["entries"][0]["created_at"], "2026-01-01T08:00:00+08:00")
            self.assertEqual(budget.plan_prune(cache_root, "owner-a", 0)["delete_dirs"], ["owned"])

            for bad in (
                "2026-01-01",
                "2026-01-01T12:00:00",
                "2026-01-01T12:00:00+99:99",
                "not-a-date",
            ):
                document["entries"][0]["created_at"] = bad
                raw = json.dumps(document).encode("utf-8")
                manifest_path.write_bytes(raw)
                with self.subTest(bad=bad):
                    for call in (
                        lambda: budget._load_manifest(cache_root),
                        lambda: budget.plan_prune(cache_root, "owner-a", 0),
                        lambda: budget.apply_prune(cache_root, "owner-a", 0, confirm=True),
                    ):
                        with self.assertRaises(budget.OwnershipManifestError):
                            call()
                    self.assertTrue(data.is_file())
                    self.assertEqual(manifest_path.read_bytes(), raw)

            document["entries"][0]["created_at"] = "2026-01-01T12:00:00Z"
            manifest_path.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(
                budget._load_manifest(cache_root)["entries"][0]["created_at"],
                "2026-01-01T12:00:00Z",
            )

    def test_api_and_manifest_reject_huge_byte_counts(self) -> None:
        huge = 10**400
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            (cache_root / "owned").mkdir()
            data = cache_root / "owned" / "data.bin"
            data.write_bytes(b"keep")
            for value in (huge, sys.float_info.max):
                with self.subTest(value=type(value).__name__):
                    with self.assertRaises(ValueError) as ctx:
                        budget.register_owner(cache_root, "owner-a", "owned", value)
                    self.assertNotIsInstance(ctx.exception, OverflowError)
            self.assertFalse((cache_root / "ownership.json").exists())

            budget.register_owner(cache_root, "owner-a", "owned", 4)
            manifest_path = cache_root / "ownership.json"
            manifest_before = manifest_path.read_bytes()
            for call in (
                lambda: budget.plan_prune(cache_root, "owner-a", huge),
                lambda: budget.apply_prune(cache_root, "owner-a", huge, confirm=True),
                lambda: budget.apply_prune(cache_root, "owner-a", huge, confirm=False),
            ):
                with self.assertRaises(ValueError) as ctx:
                    call()
                self.assertNotIsInstance(ctx.exception, OverflowError)
            self.assertTrue(data.is_file())
            self.assertEqual(manifest_path.read_bytes(), manifest_before)

            document = json.loads(manifest_before.decode("utf-8"))
            document["entries"][0]["bytes"] = huge
            manifest_path.write_text(json.dumps(document), encoding="utf-8")
            corrupted = manifest_path.read_bytes()
            for call in (
                lambda: budget._load_manifest(cache_root),
                lambda: budget.plan_prune(cache_root, "owner-a", 0),
                lambda: budget.apply_prune(cache_root, "owner-a", 0, confirm=True),
            ):
                with self.assertRaises(budget.OwnershipManifestError) as ctx:
                    call()
                self.assertNotIsInstance(ctx.exception, OverflowError)
            self.assertTrue(data.is_file())
            self.assertEqual(manifest_path.read_bytes(), corrupted)


class PruneTests(unittest.TestCase):
    def test_multi_owner_plan_dry_run_and_confirm_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            for owner, rel, size in (
                ("owner-a", "a-large", 500),
                ("owner-a", "a-small", 100),
                ("owner-b", "b-owned", 700),
            ):
                target = cache_root / rel
                target.mkdir()
                (target / "payload.bin").write_bytes(b"x" * size)
                budget.register_owner(cache_root, owner, rel, size)
            manifest_before = (cache_root / "ownership.json").read_bytes()
            tree_before = sorted(str(path.relative_to(cache_root)) for path in cache_root.rglob("*"))

            plan = budget.plan_prune(cache_root, "owner-a", 100)
            self.assertEqual(plan["delete_dirs"], ["a-large"])
            self.assertEqual(plan["freed_bytes"], 500)
            self.assertEqual(
                sorted(str(path.relative_to(cache_root)) for path in cache_root.rglob("*")),
                tree_before,
            )
            self.assertEqual((cache_root / "ownership.json").read_bytes(), manifest_before)
            dry = budget.apply_prune(cache_root, "owner-a", 100, confirm=False)
            self.assertFalse(dry["applied"])
            self.assertEqual(dry["freed_bytes"], 0)
            self.assertTrue((cache_root / "a-large").is_dir())
            self.assertEqual((cache_root / "ownership.json").read_bytes(), manifest_before)

            applied = budget.apply_prune(cache_root, "owner-a", 100, confirm=True)
            self.assertTrue(applied["applied"])
            self.assertEqual(applied["freed_bytes"], 500)
            self.assertEqual([item["owner_id"] for item in applied["deleted"]], ["owner-a"])
            self.assertFalse((cache_root / "a-large").exists())
            self.assertTrue((cache_root / "a-small" / "payload.bin").is_file())
            self.assertTrue((cache_root / "b-owned" / "payload.bin").is_file())
            self.assertTrue((cache_root / "ownership.json").is_file())
            remaining = budget._load_manifest(cache_root)
            self.assertEqual(
                {(e["owner_id"], e["cache_dir"]) for e in remaining["entries"]},
                {("owner-a", "a-small"), ("owner-b", "b-owned")},
            )

            manifest_before_noop = (cache_root / "ownership.json").read_bytes()
            no_delete = budget.apply_prune(cache_root, "owner-a", 100, confirm=True)
            self.assertEqual(no_delete["freed_bytes"], 0)
            self.assertTrue((cache_root / "a-small" / "payload.bin").is_file())
            self.assertEqual(
                (cache_root / "ownership.json").read_bytes(), manifest_before_noop
            )

    def test_apply_rederives_plan_after_manifest_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            for rel, size in (("a-large", 500), ("a-small", 100)):
                target = cache_root / rel
                target.mkdir()
                (target / "payload.bin").write_bytes(b"x" * size)
                budget.register_owner(cache_root, "owner-a", rel, size)
            real_plan_prune = budget.plan_prune
            calls = 0

            def mutate_after_first_plan(*args: object, **kwargs: object) -> dict:
                nonlocal calls
                calls += 1
                result = real_plan_prune(*args, **kwargs)
                if calls == 1:
                    budget.register_owner(cache_root, "owner-a", "a-large", 200)
                return result

            with mock.patch.object(
                budget, "plan_prune", side_effect=mutate_after_first_plan
            ):
                result = budget.apply_prune(cache_root, "owner-a", 100, confirm=True)
            self.assertEqual(result["freed_bytes"], 200)
            self.assertFalse((cache_root / "a-large").exists())
            self.assertTrue((cache_root / "a-small" / "payload.bin").is_file())

    def test_apply_revalidates_symlink_escape_and_never_deletes_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache_root = base / "cache"
            cache_root.mkdir()
            (cache_root / "good").mkdir()
            (cache_root / "good" / "payload").write_bytes(b"ok")
            outside = base / "outside"
            outside.mkdir()
            (outside / "victim").write_bytes(b"safe")
            budget.register_owner(cache_root, "job", "good", 100)

            # A reparse escape present before pruning must be rejected and leave
            # both the manifest and the outside directory untouched.
            (cache_root / "bad").mkdir()
            budget.register_owner(cache_root, "other", "bad", 200)
            shutil.rmtree(cache_root / "bad")
            _make_reparse_link(cache_root / "bad", outside)
            manifest_before = (cache_root / "ownership.json").read_bytes()
            with self.assertRaises((ValueError, budget.BudgetError)):
                budget.apply_prune(cache_root, "other", 0, confirm=True)
            self.assertTrue((outside / "victim").is_file())
            self.assertEqual((cache_root / "ownership.json").read_bytes(), manifest_before)

            # Remove the link without following it and ensure root itself can
            # never be targeted as a registered directory.
            _remove_reparse_link(cache_root / "bad")
            with self.assertRaises(ValueError):
                budget.register_owner(cache_root, "root-owner", ".", 1)
            self.assertTrue((outside / "victim").is_file())

            # A symlink/reparse inside a registered directory is rejected
            # before deletion, and the directory plus outside target survive.
            nested_out = outside / "nested"
            nested_out.mkdir()
            (nested_out / "victim2").write_bytes(b"safe2")
            (cache_root / "good" / "nested-link").mkdir()
            os.rmdir(cache_root / "good" / "nested-link")
            _make_reparse_link(cache_root / "good" / "nested-link", nested_out)
            with self.assertRaises((ValueError, budget.BudgetError)):
                budget.apply_prune(cache_root, "job", 0, confirm=True)
            self.assertTrue((cache_root / "good" / "payload").is_file())
            self.assertTrue((nested_out / "victim2").is_file())
            _remove_reparse_link(cache_root / "good" / "nested-link")

    def test_prune_orders_largest_first_and_keep_enough_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            for owner, rel, size in (
                ("owner-a", "a-small", 100),
                ("owner-a", "a-large", 500),
                ("owner-a", "a-mid", 300),
                ("owner-b", "b-large", 900),
            ):
                target = cache_root / rel
                target.mkdir()
                (target / "payload.bin").write_bytes(b"x" * size)
                budget.register_owner(cache_root, owner, rel, size)

            plan = budget.plan_prune(cache_root, "owner-a", 200)
            self.assertEqual(plan["delete_dirs"], ["a-large", "a-mid"])
            self.assertEqual(plan["freed_bytes"], 800)
            self.assertEqual(plan["kept_bytes"], 100)
            self.assertEqual(plan["total_owner_bytes"], 900)
            self.assertEqual(plan["delete_entries"][0]["cache_dir"], "a-large")

            manifest_before = (cache_root / "ownership.json").read_bytes()
            files_before = sorted(
                str(path.relative_to(cache_root))
                for path in cache_root.rglob("*")
                if path.is_file()
            )
            noop = budget.apply_prune(cache_root, "owner-a", 10_000, confirm=True)
            self.assertTrue(noop["applied"])
            self.assertEqual(noop["delete_dirs"], [])
            self.assertEqual(noop["deleted"], [])
            self.assertEqual(noop["freed_bytes"], 0)
            self.assertEqual((cache_root / "ownership.json").read_bytes(), manifest_before)
            self.assertEqual(
                sorted(
                    str(path.relative_to(cache_root))
                    for path in cache_root.rglob("*")
                    if path.is_file()
                ),
                files_before,
            )

            applied = budget.apply_prune(cache_root, "owner-a", 200, confirm=True)
            self.assertEqual(applied["freed_bytes"], 800)
            self.assertEqual(applied["delete_dirs"], ["a-large", "a-mid"])
            self.assertEqual(
                sorted(entry["cache_dir"] for entry in applied["kept_entries"]),
                ["a-small"],
            )
            self.assertFalse((cache_root / "a-large").exists())
            self.assertFalse((cache_root / "a-mid").exists())
            self.assertTrue((cache_root / "a-small" / "payload.bin").is_file())
            self.assertTrue((cache_root / "b-large" / "payload.bin").is_file())
            self.assertTrue((cache_root / "ownership.json").is_file())
            remaining = budget._load_manifest(cache_root)
            self.assertEqual(
                {(entry["owner_id"], entry["cache_dir"]) for entry in remaining["entries"]},
                {("owner-a", "a-small"), ("owner-b", "b-large")},
            )

    def test_custom_manifest_name_and_reserved_temp_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            (cache_root / "owned").mkdir()
            (cache_root / "owned" / "payload.bin").write_bytes(b"x" * 10)
            with self.assertRaises(ValueError):
                budget.register_owner(
                    cache_root,
                    "owner-a",
                    ".owners.json.tmp",
                    1,
                    manifest_name="owners.json",
                )
            budget.register_owner(
                cache_root, "owner-a", "owned", 10, manifest_name="owners.json"
            )
            manifest_path = cache_root / "owners.json"
            manifest_before = manifest_path.read_bytes()
            applied = budget.apply_prune(
                cache_root,
                "owner-a",
                0,
                confirm=True,
                manifest_name="owners.json",
            )
            self.assertEqual(applied["freed_bytes"], 10)
            self.assertFalse((cache_root / "owned").exists())
            self.assertTrue(manifest_path.is_file())
            self.assertEqual(budget._load_manifest(cache_root, "owners.json")["entries"], [])
            self.assertNotEqual(manifest_path.read_bytes(), manifest_before)


class BudgetCliTests(unittest.TestCase):
    def test_estimate_cli_positive_negative_and_no_absolute_paths(self) -> None:
        result, payload = _run_cli(
            "--estimate",
            "--width",
            "1920",
            "--height",
            "1080",
            "--fps",
            "24",
            "--frames",
            "1440",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(payload["schema_version"], "avs.budget.v1")
        self.assertIn("python", payload["tool_versions"])
        text = result.stdout.decode("utf-8")
        if os.name == "nt":
            self.assertNotIn(str(Path.cwd().anchor), text)
        else:
            # The POSIX anchor '/' legitimately appears in the formula
            # ("B/pixel", divisions); check concrete absolute path prefixes.
            self.assertNotIn(str(Path.cwd()), text)
            self.assertNotIn(str(Path.home()), text)
            for root in ("/home/", "/Users/", "/root/", "/tmp/", "/var/", "/opt/", "/mnt/"):
                self.assertNotIn(root, text)
        self.assertNotIn("C:/", text)
        self.assertNotIn("E:/", text)
        self.assertNotIn("C:\\", text)
        self.assertNotIn("E:\\", text)
        self.assertNotIn("Users", text)

        bad, bad_payload = _run_cli(
            "--estimate",
            "--width",
            "641",
            "--height",
            "360",
            "--fps",
            "24",
            "--frames",
            "10",
        )
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(bad_payload["schema_version"], "avs.budget.v1")

    def test_check_cli_ok_shortage_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            disk = shutil.disk_usage(root)
            ok, ok_payload = _run_cli("--check", str(root), "--required", "0")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertTrue(ok_payload["ok"])
            ok_text = ok.stdout.decode("utf-8")
            self.assertNotIn(str(root), ok_text)
            self.assertNotIn("C:/", ok_text)
            self.assertNotIn("E:/", ok_text)
            self.assertNotIn("Users", ok_text)

            needed = str(disk.free + 1)
            short, short_payload = _run_cli("--check", str(root), "--required", needed)
            self.assertEqual(short.returncode, 2, short.stderr)
            self.assertFalse(short_payload["ok"])
            self.assertGreater(short_payload["shortfall_bytes"], 0)
            short_text = short.stdout.decode("utf-8")
            self.assertNotIn(str(root), short_text)
            self.assertNotIn("C:/", short_text)
            self.assertNotIn("E:/", short_text)
            self.assertNotIn("Users", short_text)

            missing, missing_payload = _run_cli("--check", str(root / "absent"), "--required", "1")
            self.assertEqual(missing.returncode, 1)
            self.assertFalse(missing_payload["ok"])

    def test_prune_cli_dry_run_apply_and_other_owner_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            for owner, rel, size in (
                ("owner-a", "a-old", 300),
                ("owner-a", "a-new", 100),
                ("owner-b", "b-kept", 250),
            ):
                directory = cache_root / rel
                directory.mkdir()
                (directory / "data").write_bytes(b"d" * size)
                budget.register_owner(cache_root, owner, rel, size)

            dry, dry_payload = _run_cli(
                "--prune", str(cache_root), "--owner", "owner-a", "--keep-bytes", "100"
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertFalse(dry_payload["applied"])
            self.assertEqual(dry_payload["delete_dirs"], ["a-old"])
            self.assertTrue((cache_root / "a-old").is_dir())
            dry_text = dry.stdout.decode("utf-8")
            self.assertNotIn(str(cache_root), dry_text)
            self.assertNotIn("C:/", dry_text)
            self.assertNotIn("E:/", dry_text)
            self.assertNotIn("Users", dry_text)

            applied, applied_payload = _run_cli(
                "--prune",
                str(cache_root),
                "--owner",
                "owner-a",
                "--keep-bytes",
                "100",
                "--apply",
            )
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertTrue(applied_payload["applied"])
            self.assertEqual(applied_payload["freed_bytes"], 300)
            self.assertFalse((cache_root / "a-old").exists())
            self.assertTrue((cache_root / "a-new").is_dir())
            self.assertTrue((cache_root / "b-kept" / "data").is_file())
            self.assertTrue((cache_root / "ownership.json").is_file())
            applied_text = applied.stdout.decode("utf-8")
            self.assertNotIn(str(cache_root), applied_text)
            self.assertNotIn("C:/", applied_text)
            self.assertNotIn("E:/", applied_text)
            self.assertNotIn("Users", applied_text)

    def test_prune_cli_corrupt_manifest_and_escape_exit_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            (cache_root / "data").mkdir()
            (cache_root / "data" / "file").write_bytes(b"x")
            (cache_root / "ownership.json").write_text("{bad", encoding="utf-8")
            bad, payload = _run_cli(
                "--prune", str(cache_root), "--owner", "owner-a", "--keep-bytes", "0", "--apply"
            )
            self.assertEqual(bad.returncode, 1)
            self.assertFalse(payload["ok"])
            self.assertTrue((cache_root / "data" / "file").is_file())
            bad_text = bad.stdout.decode("utf-8")
            self.assertNotIn(str(cache_root), bad_text)
            self.assertNotIn("C:/", bad_text)
            self.assertNotIn("E:/", bad_text)
            self.assertNotIn("Users", bad_text)

            escape, escape_payload = _run_cli(
                "--prune",
                str(cache_root / ".." / "outside"),
                "--owner",
                "owner-a",
                "--keep-bytes",
                "0",
            )
            self.assertEqual(escape.returncode, 1)
            self.assertFalse(escape_payload["ok"])

    def test_estimate_cli_staged_fields_and_huge_numbers_exit_1(self) -> None:
        result, payload = _run_cli(
            "--estimate",
            "--width",
            "1920",
            "--height",
            "1080",
            "--fps",
            "24",
            "--frames",
            "1440",
            "--audio-seconds",
            "60",
            "--jobs",
            "2",
            "--no-cache",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(payload["stages"]), {"chapter", "mix", "review", "final"})
        self.assertEqual(payload["cache_bytes"], 0)
        self.assertEqual(payload["memory_peak_bytes"], 108_211_712)
        self.assertEqual(
            payload["peak_recommended_free_bytes"],
            payload["total_peak_disk_bytes"] + payload["peak_safety_margin_bytes"],
        )
        text = result.stdout.decode("utf-8")
        for forbidden in ("C:/", "E:/", "C:\\", "E:\\", "Users"):
            self.assertNotIn(forbidden, text)

        huge = "1" + "0" * 400
        for flag in ("--margin", "--audio-seconds"):
            args = [
                "--estimate",
                "--width",
                "640",
                "--height",
                "360",
                "--fps",
                "24",
                "--frames",
                "24",
                flag,
                huge,
            ]
            bad, bad_payload = _run_cli(*args)
            self.assertEqual(bad.returncode, 1, bad.stderr)
            self.assertFalse(bad_payload["ok"])
            self.assertEqual(bad_payload["error"]["code"], "invalid_budget_request")
            bad_text = bad.stdout.decode("utf-8")
            for forbidden in ("C:/", "E:/", "C:\\", "E:\\", "Users"):
                self.assertNotIn(forbidden, bad_text)

    def test_check_cli_composite_gate_exit_0_2_memory_and_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            common = (
                "--check",
                str(root),
                "--width",
                "1920",
                "--height",
                "1080",
                "--fps",
                "24",
                "--frames",
                "1440",
            )
            ok, ok_payload = _run_cli(
                *common,
                "--available-bytes",
                "30000000000",
                "--memory-available-bytes",
                "100000000",
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertTrue(ok_payload["ok"])
            self.assertEqual(ok_payload["mode"], "start_budget")
            self.assertEqual(ok_payload["blocked_stages"], [])
            self.assertEqual(ok_payload["memory_peak_bytes"], 70_886_912)

            short, short_payload = _run_cli(
                *common,
                "--available-bytes",
                "20000000000",
                "--memory-available-bytes",
                "100000000",
            )
            self.assertEqual(short.returncode, 2, short.stderr)
            self.assertFalse(short_payload["ok"])
            self.assertEqual(short_payload["blocked_stages"], ["final", "total"])
            self.assertEqual(short_payload["stage_shortfalls"]["final"], 7_100_795_700)
            self.assertEqual(short_payload["stage_shortfalls"]["total"], 7_100_795_700)

            mem, mem_payload = _run_cli(
                "--check",
                str(root),
                "--width",
                "640",
                "--height",
                "360",
                "--fps",
                "24",
                "--frames",
                "240",
                "--available-bytes",
                "10000000000",
                "--memory-available-bytes",
                "1000000",
            )
            self.assertEqual(mem.returncode, 2, mem.stderr)
            self.assertFalse(mem_payload["ok"])
            self.assertEqual(mem_payload["blocked_stages"], ["memory"])
            self.assertGreater(mem_payload["memory_shortfall_bytes"], 0)

            for result in (ok, short, mem):
                text = result.stdout.decode("utf-8")
                self.assertNotIn(str(root), text)
                for forbidden in ("C:/", "E:/", "C:\\", "E:\\", "Users"):
                    self.assertNotIn(forbidden, text)

            huge = "1" + "0" * 400
            for args in (
                ("--check", str(root), "--required", huge),
                (
                    "--check",
                    str(root),
                    "--width",
                    "640",
                    "--height",
                    "360",
                    "--fps",
                    "24",
                    "--frames",
                    "24",
                    "--memory-available-bytes",
                    huge,
                ),
            ):
                bad, bad_payload = _run_cli(*args)
                self.assertEqual(bad.returncode, 1, bad.stderr)
                self.assertFalse(bad_payload["ok"])
                self.assertEqual(bad_payload["error"]["code"], "invalid_budget_request")
                bad_text = bad.stdout.decode("utf-8")
                self.assertNotIn(str(root), bad_text)

    def test_prune_cli_huge_keep_bytes_exit_1_without_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            cache_root.mkdir()
            (cache_root / "owned").mkdir()
            data = cache_root / "owned" / "data.bin"
            data.write_bytes(b"x" * 10)
            budget.register_owner(cache_root, "owner-a", "owned", 10)
            manifest_before = (cache_root / "ownership.json").read_bytes()
            huge = "1" + "0" * 400
            result, payload = _run_cli(
                "--prune",
                str(cache_root),
                "--owner",
                "owner-a",
                "--keep-bytes",
                huge,
                "--apply",
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "invalid_budget_request")
            self.assertTrue(data.is_file())
            self.assertEqual((cache_root / "ownership.json").read_bytes(), manifest_before)
            text = result.stdout.decode("utf-8")
            self.assertNotIn(str(cache_root), text)
            for forbidden in ("C:/", "E:/", "C:\\", "E:\\", "Users"):
                self.assertNotIn(forbidden, text)

    def test_prune_cli_junction_root_exit_1_without_delete(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows junction probe requires Windows")
        try:
            import _winapi
        except (ImportError, AttributeError) as exc:
            self.skipTest(f"_winapi unavailable: {type(exc).__name__}")
        create_junction = getattr(_winapi, "CreateJunction", None)
        if create_junction is None:
            self.skipTest("_winapi.CreateJunction unavailable on this host")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real"
            (real / "owned").mkdir(parents=True)
            data = real / "owned" / "data.bin"
            data.write_bytes(b"safe")
            budget.register_owner(real, "owner-a", "owned", 4)
            manifest_before = (real / "ownership.json").read_bytes()
            link = base / "cache-link"
            try:
                create_junction(str(real), str(link))
            except OSError as exc:
                self.skipTest(
                    f"junction creation not permitted on this host: {type(exc).__name__}"
                )
            try:
                result, payload = _run_cli(
                    "--prune",
                    str(link),
                    "--owner",
                    "owner-a",
                    "--keep-bytes",
                    "0",
                    "--apply",
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertFalse(payload["ok"])
                self.assertTrue(data.is_file())
                self.assertEqual((real / "ownership.json").read_bytes(), manifest_before)
                text = result.stdout.decode("utf-8")
                self.assertNotIn(str(base), text)
                for forbidden in ("C:/", "E:/", "C:\\", "E:\\", "Users"):
                    self.assertNotIn(forbidden, text)
            finally:
                if os.path.lexists(link):
                    os.rmdir(link)

    def test_check_cli_junction_and_child_exit_1_ok_false(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows junction probe requires Windows")
        try:
            import _winapi
        except (ImportError, AttributeError) as exc:
            self.skipTest(f"_winapi unavailable: {type(exc).__name__}")
        create_junction = getattr(_winapi, "CreateJunction", None)
        if create_junction is None:
            self.skipTest("_winapi.CreateJunction unavailable on this host")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real"
            (real / "leaf").mkdir(parents=True)
            link = base / "cache-link"
            try:
                create_junction(str(real), str(link))
            except OSError as exc:
                self.skipTest(
                    f"junction creation not permitted on this host: {type(exc).__name__}"
                )
            try:
                for target in (link, link / "leaf"):
                    for args in (
                        ("--check", str(target), "--required", "1", "--available-bytes", "10"),
                        (
                            "--check",
                            str(target),
                            "--frames",
                            "1",
                            "--available-bytes",
                            "1000000000",
                            "--memory-available-bytes",
                            "1000000000",
                        ),
                    ):
                        with self.subTest(target=target.name, args=args[2:]):
                            result, payload = _run_cli(*args)
                            self.assertEqual(result.returncode, 1, result.stderr)
                            self.assertFalse(payload["ok"])
                            self.assertEqual(payload["error"]["code"], "invalid_budget_request")
                            text = result.stdout.decode("utf-8")
                            self.assertNotIn(str(base), text)
                            for forbidden in ("C:/", "E:/", "C:\\", "E:\\", "Users"):
                                self.assertNotIn(forbidden, text)
            finally:
                if os.path.lexists(link):
                    os.rmdir(link)


_BLOCKED_GATE = {
    "ok": False,
    "ready_for_start": False,
    "blocked_stages": ["memory"],
    "disk_shortfall_bytes": 0,
    "memory_shortfall_bytes": 4096,
}
_OK_GATE = {
    "ok": True,
    "ready_for_start": True,
    "blocked_stages": [],
    "disk_shortfall_bytes": 0,
    "memory_shortfall_bytes": 0,
}


class ProductionStartGateTests(unittest.TestCase):
    """The composite start gate must be automatic on every production entry."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _project(self, folder: Path, name: str = "project.json", **overrides):
        doc = {
            "version": 1,
            "width": 160,
            "height": 90,
            "fps": 24,
            "shots": [{"id": "a", "frames": 2, "color": "#ff0000"}],
        }
        doc.update(overrides)
        path = folder / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def _score(self, folder: Path, duration: float = 1):
        path = folder / "score.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "duration": duration,
                    "tracks": [
                        {
                            "role": "sfx",
                            "events": [{"kind": "click", "start": 0, "duration": 0.1}],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return path

    def _chapters(self, folder: Path):
        project = self._project(
            folder,
            "chapter.json",
            shots=[{"id": "a", "frames": 4, "color": "#ff0000"}],
        )
        master = folder / "master.wav"
        master.write_bytes(b"RIFF")
        manifest = folder / "chapters.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "audio": "master.wav",
                    "chapters": [{"id": "part", "project": project.name}],
                }
            ),
            encoding="utf-8",
        )
        return manifest

    def _entries(self, base: Path):
        build_dir = base / "build"
        build_dir.mkdir()
        build_project = self._project(build_dir)
        chapters_dir = base / "chapters"
        chapters_dir.mkdir()
        manifest = self._chapters(chapters_dir)
        sound_dir = base / "sound"
        sound_dir.mkdir()
        score = self._score(sound_dir)
        inspect_dir = base / "inspect"
        inspect_dir.mkdir()
        inspect_project = self._project(inspect_dir)
        movie = inspect_dir / "movie.mp4"
        movie.write_bytes(b"not-media")
        return [
            (
                "build",
                build_dir,
                lambda dir=build_dir, project=build_project: jobs.build(
                    project, dir / "out.mp4", cache=dir / "cache", jobs=2
                ),
            ),
            (
                "chapters",
                chapters_dir,
                lambda dir=chapters_dir, manifest=manifest: chapters.assemble(
                    manifest, dir / "out", cache=dir / "cache", jobs=2
                ),
            ),
            (
                "sound",
                sound_dir,
                lambda dir=sound_dir, score=score: sound.mix(score, dir / "mix.wav"),
            ),
            (
                "inspect_take",
                inspect_dir,
                lambda dir=inspect_dir, project=inspect_project, movie=movie: inspect_take(
                    project, movie, dir / "evidence"
                ),
            ),
        ]

    def _snapshot(self, folder: Path) -> set[Path]:
        return {path.relative_to(folder) for path in folder.rglob("*")}

    def test_production_entries_fail_before_writes_when_gate_blocks_or_raises(self) -> None:
        for mode in ("blocked", "raised"):
            base = self.root / mode
            base.mkdir()
            for name, folder, call in self._entries(base):
                with self.subTest(mode=mode, entry=name):
                    before = self._snapshot(folder)
                    with (
                        mock.patch.object(
                            media,
                            "_run",
                            side_effect=AssertionError("FFmpeg ran before the start gate"),
                        ),
                        mock.patch.object(
                            sound,
                            "_run",
                            side_effect=AssertionError("FFmpeg ran before the start gate"),
                        ),
                    ):
                        if mode == "blocked":
                            gate = mock.patch.object(
                                budget, "check_start_budget", return_value=dict(_BLOCKED_GATE)
                            )
                        else:
                            gate = mock.patch.object(
                                budget,
                                "require_start_budget",
                                side_effect=budget.BudgetError("simulated start gate failure"),
                            )
                        with gate, self.assertRaises(budget.BudgetError):
                            call()
                    self.assertEqual(self._snapshot(folder), before)
                    self.assertFalse((folder / "out").exists())
                    self.assertFalse((folder / "out.mp4").exists())
                    self.assertFalse((folder / "mix.wav").exists())
                    self.assertFalse((folder / "evidence").exists())
                    self.assertFalse((folder / "cache").exists())

    def test_production_entries_pass_real_parameters_and_proceed_when_gate_is_ok(self) -> None:
        calls: list[tuple[Path, dict]] = []

        def fake_check(path, **kwargs):
            calls.append((Path(path), kwargs))
            return dict(_OK_GATE)

        sentinel = RuntimeError("passed the start gate")

        # build: real dimensions/frames/audio duration, jobs, output and cache anchors.
        folder = self.root / "param-build"
        folder.mkdir()
        cache = folder / "cache"
        cache.mkdir()
        project = folder / "project.json"
        project.write_text(
            json.dumps(
                {
                    "version": 1,
                    "width": 160,
                    "height": 90,
                    "fps": 24,
                    "audio": "voice",
                    "assets": {"voice": {"kind": "audio", "path": "voice.wav"}},
                    "shots": [{"id": "a", "frames": 2, "color": "#ff0000"}],
                }
            ),
            encoding="utf-8",
        )
        with (
            mock.patch.object(budget, "require_start_budget", side_effect=fake_check),
            mock.patch.object(jobs, "_prepare", side_effect=sentinel),
            self.assertRaises(RuntimeError) as caught,
        ):
            jobs.build(project, folder / "out.mp4", cache=cache, jobs=2)
        self.assertIs(caught.exception, sentinel)
        self.assertEqual([path for path, _ in calls], [folder, cache])
        self.assertEqual(calls[0][1]["stage"], "build output")
        self.assertEqual(calls[0][1]["width"], 160)
        self.assertEqual(calls[0][1]["height"], 90)
        self.assertEqual(calls[0][1]["fps"], 24)
        self.assertEqual(calls[0][1]["frames"], 2)
        self.assertEqual(calls[0][1]["audio_seconds"], 2 / 24)
        self.assertEqual(calls[0][1]["jobs"], 2)
        self.assertTrue(calls[0][1]["cache_enabled"])
        self.assertEqual(calls[1][1]["stage"], "build cache")
        self.assertFalse((folder / "out.mp4").exists())
        self.assertEqual(self._snapshot(folder), {Path("cache"), Path("project.json")})

        # chapters: real timeline width/height/fps/frames/audio duration and jobs.
        calls.clear()
        folder = self.root / "param-chapters"
        folder.mkdir()
        cache = folder / "cache"
        cache.mkdir()
        manifest = self._chapters(folder)
        with (
            mock.patch.object(budget, "require_start_budget", side_effect=fake_check),
            mock.patch.object(chapters, "build", side_effect=sentinel),
            self.assertRaises(RuntimeError) as caught,
        ):
            chapters.assemble(manifest, folder / "out", cache=cache, jobs=2)
        self.assertIs(caught.exception, sentinel)
        self.assertEqual([path for path, _ in calls], [folder, cache])
        self.assertEqual(calls[0][1]["stage"], "chapters output")
        self.assertEqual(calls[0][1]["width"], 160)
        self.assertEqual(calls[0][1]["height"], 90)
        self.assertEqual(calls[0][1]["fps"], 24)
        self.assertEqual(calls[0][1]["frames"], 4)
        self.assertEqual(calls[0][1]["audio_seconds"], 4 / 24)
        self.assertEqual(calls[0][1]["jobs"], 2)
        self.assertTrue(calls[0][1]["cache_enabled"])
        self.assertEqual(calls[1][1]["stage"], "chapters cache")
        self.assertFalse((folder / "out").exists())

        # sound: real duration, audio-only flags, no cache.
        calls.clear()
        folder = self.root / "param-sound"
        folder.mkdir()
        score = self._score(folder, duration=2.5)
        with (
            mock.patch.object(budget, "require_start_budget", side_effect=fake_check),
            mock.patch.object(sound, "_hashes", side_effect=sentinel),
            self.assertRaises(RuntimeError) as caught,
        ):
            sound.mix(score, folder / "mix.wav")
        self.assertIs(caught.exception, sentinel)
        self.assertEqual([path for path, _ in calls], [folder])
        self.assertEqual(calls[0][1]["stage"], "sound mix")
        self.assertEqual(calls[0][1]["width"], 2)
        self.assertEqual(calls[0][1]["height"], 2)
        self.assertEqual(calls[0][1]["fps"], 1)
        self.assertEqual(calls[0][1]["frames"], 1)
        self.assertEqual(calls[0][1]["audio_seconds"], 2.5)
        self.assertEqual(calls[0][1]["jobs"], 1)
        self.assertFalse(calls[0][1]["cache_enabled"])
        self.assertFalse((folder / "mix.wav").exists())

        # inspect_take: real project dimensions/frames/audio duration, no cache.
        calls.clear()
        folder = self.root / "param-inspect"
        folder.mkdir()
        project = folder / "project.json"
        project.write_text(
            json.dumps(
                {
                    "version": 1,
                    "width": 160,
                    "height": 90,
                    "fps": 24,
                    "audio": "voice",
                    "assets": {"voice": {"kind": "audio", "path": "voice.wav"}},
                    "shots": [{"id": "a", "frames": 6, "color": "#ff0000"}],
                }
            ),
            encoding="utf-8",
        )
        movie = folder / "movie.mp4"
        movie.write_bytes(b"not-media")
        with (
            mock.patch.object(budget, "require_start_budget", side_effect=fake_check),
            mock.patch.object(inspect_take_module, "review", side_effect=sentinel),
            self.assertRaises(RuntimeError) as caught,
        ):
            inspect_take(project, movie, folder / "evidence")
        self.assertIs(caught.exception, sentinel)
        self.assertEqual([path for path, _ in calls], [folder])
        self.assertEqual(calls[0][1]["stage"], "inspect_take")
        self.assertEqual(calls[0][1]["width"], 160)
        self.assertEqual(calls[0][1]["height"], 90)
        self.assertEqual(calls[0][1]["fps"], 24)
        self.assertEqual(calls[0][1]["frames"], 6)
        self.assertEqual(calls[0][1]["audio_seconds"], 6 / 24)
        self.assertEqual(calls[0][1]["jobs"], 1)
        self.assertFalse(calls[0][1]["cache_enabled"])
        self.assertFalse((folder / "evidence").exists())

    def test_real_start_gate_allows_small_production_entries(self) -> None:
        folder = self.root / "real-build"
        folder.mkdir()
        project = self._project(
            folder, shots=[{"id": "a", "frames": 2, "color": "#ff0000"}]
        )
        movie = folder / "take.mp4"
        report = jobs.build(project, movie, cache=folder / "cache")
        self.assertTrue(movie.is_file())
        self.assertEqual(report["frames"], 2)

        evidence = folder / "evidence"
        inspected = inspect_take(project, movie, evidence)
        self.assertEqual(inspected["sha256"], report["final"]["sha256"])
        self.assertTrue((evidence / "report.json").is_file())

        sound_dir = self.root / "real-sound"
        sound_dir.mkdir()
        score = self._score(sound_dir, duration=0.25)
        wav = sound_dir / "mix.wav"
        receipt = sound.mix(score, wav)
        self.assertTrue(wav.is_file())
        self.assertEqual(receipt["sample_rate"], sound.RATE)

        chapters_dir = self.root / "real-chapters"
        chapters_dir.mkdir()
        for index, color in enumerate(("#ff0000", "#0000ff")):
            self._project(
                chapters_dir,
                f"p{index}.json",
                shots=[{"id": "a", "frames": 1, "color": color}],
            )
        manifest = chapters_dir / "chapters.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "chapters": [
                        {"id": "first", "project": "p0.json"},
                        {"id": "second", "project": "p1.json"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        result = chapters.assemble(
            manifest, chapters_dir / "out", cache=chapters_dir / "cache"
        )
        self.assertEqual(result["frames"], 2)
        self.assertTrue((chapters_dir / "out" / "video.mp4").is_file())

    def test_chapters_cli_passes_jobs_through_start_gate(self) -> None:
        folder = self.root / "cli-chapters"
        folder.mkdir()
        self._project(
            folder,
            "p0.json",
            shots=[{"id": "a", "frames": 1, "color": "#00ff00"}],
        )
        manifest = folder / "chapters.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "chapters": [{"id": "only", "project": "p0.json"}],
                }
            ),
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "avs",
                "chapters",
                str(manifest),
                str(folder / "out"),
                "--cache",
                str(folder / "cache"),
                "--jobs",
                "2",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(payload["frames"], 1)
        self.assertTrue((folder / "out" / "video.mp4").is_file())

    def test_production_entries_reject_junction_output_paths_before_writes(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows junction probe requires Windows")
        try:
            import _winapi
        except (ImportError, AttributeError) as exc:
            self.skipTest(f"_winapi unavailable: {type(exc).__name__}")
        create_junction = getattr(_winapi, "CreateJunction", None)
        if create_junction is None:
            self.skipTest("_winapi.CreateJunction unavailable on this host")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real = base / "real"
            real.mkdir()
            link = base / "linked"
            try:
                create_junction(str(real), str(link))
            except OSError as exc:
                self.skipTest(
                    f"junction creation not permitted on this host: {type(exc).__name__}"
                )
            try:
                project = self._project(base)
                score = self._score(base)
                with self.assertRaisesRegex(budget.BudgetError, "reparse"):
                    jobs.build(project, link / "take.mp4", cache=base / "cache")
                with self.assertRaisesRegex(budget.BudgetError, "reparse"):
                    sound.mix(score, link / "mix.wav")
                self.assertEqual(list(real.iterdir()), [])
                self.assertFalse((base / "cache").exists())
            finally:
                if os.path.lexists(link):
                    os.rmdir(link)


if __name__ == "__main__":
    unittest.main()
