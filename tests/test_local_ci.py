"""Tests for tools/local_ci.py without running full recursive CI tiers."""

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "tools" / "local_ci.py"
PREFLIGHT = REPO_ROOT / "avs" / "preflight.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("local_ci", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _git_init(repo: Path) -> None:
    git_bin = shutil.which("git")
    if not git_bin:
        raise unittest.SkipTest("git not available on PATH")
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    subprocess.run(
        [git_bin, "init", "-q"],
        cwd=str(repo),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class LocalCITests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()
        self.real_run_step = self.mod.run_step

    def _passed_step(self, name: str) -> dict[str, object]:
        return {
            "name": name,
            "status": "passed",
            "exit_code": 0,
            "elapsed_s": 0.01,
            "required": True,
            "command": name,
            "stdout_summary": "",
            "stderr_summary": "",
        }

    def _mock_regression_dependencies(self, *, bench_exit_code: int = 0):
        def smoke_side_effect(
            run_dir: Path,
            *,
            keep: bool = True,
            manifest=None,
            include_preflight: bool = True,
        ):
            run_dir.mkdir(parents=True, exist_ok=True)
            movie = run_dir / "smoke.mp4"
            movie.write_bytes(b"deterministic-smoke-movie")
            return (
                [
                    self._passed_step("preflight"),
                    self._passed_step("build"),
                    self._passed_step("inspect_take"),
                ],
                {
                    "movie": str(movie),
                    "wall_s": 1.0,
                    "artifacts_retained": keep,
                },
            )

        def run_step_side_effect(name, argv, **kwargs):
            if name == "bench-smoke":
                step = self.real_run_step(
                    "bench-smoke",
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        f"raise SystemExit({bench_exit_code})",
                    ],
                    required=kwargs.get("required", True),
                    description=kwargs.get("description"),
                )
                return step
            return self._passed_step(name)

        def preflight_side_effect(manifest=None, **kwargs):
            return self._passed_step("preflight")

        return smoke_side_effect, run_step_side_effect, preflight_side_effect

    def _run_cli(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=str(cwd) if cwd else None,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _run_preflight(
        self,
        root: Path,
        *extra: str,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "avs.preflight", str(root), "--dry-run", "--json", *extra],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _make_git_fixture(
        self,
        root: Path,
        *,
        with_gitignore: bool = False,
    ) -> None:
        _git_init(root)
        (root / "README.md").write_text("# Synthetic local_ci fixture\n", encoding="utf-8")
        gitignore = "/outputs/\n" if with_gitignore else ""
        (root / ".gitignore").write_text(gitignore, encoding="utf-8")
        tests_dir = root / "tests"
        tests_dir.mkdir()
        (tests_dir / "fixture.py").write_text("VALUE = 1\n", encoding="utf-8")
        tools_dir = root / "tools"
        tools_dir.mkdir()
        shutil.copy2(SCRIPT, tools_dir / "local_ci.py")
        avs_dir = root / "avs"
        avs_dir.mkdir()
        shutil.copy2(PREFLIGHT, avs_dir / "preflight.py")

    def test_invalid_tier_and_jobs_rejected(self):
        proc = self._run_cli("--tier", "bogus")
        self.assertEqual(proc.returncode, 2)
        jobs = self._run_cli("--tier", "fast", "--jobs", "2")
        self.assertEqual(jobs.returncode, 2)

    def test_existing_nonempty_out_dir_and_file_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "existing"
            out.mkdir()
            sentinel = out / "keep.txt"
            sentinel.write_text("do not delete", encoding="utf-8")
            proc = self._run_cli("--tier", "fast", "--out", str(out))
            self.assertEqual(proc.returncode, 2)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not delete")

            file_out = Path(tmp) / "not-a-dir"
            file_out.write_text("x", encoding="utf-8")
            proc2 = self._run_cli("--tier", "fast", "--out", str(file_out))
            self.assertEqual(proc2.returncode, 2)

    def test_repo_root_resolved_from_other_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = (
                "import importlib.util, sys; "
                f"s=importlib.util.spec_from_file_location('local_ci', {str(SCRIPT)!r}); "
                "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
                "print(m.REPO_ROOT)"
            )
            proc = subprocess.run(
                [sys.executable, "-B", "-c", code],
                cwd=tmp,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(Path(proc.stdout.strip()).resolve(), REPO_ROOT.resolve())

    def test_error_propagation_and_reports_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run-fail"
            fake_steps = [
                {
                    "name": "preflight",
                    "status": "passed",
                    "exit_code": 0,
                    "elapsed_s": 0.02,
                    "required": True,
                    "command": "python -B -m avs.preflight . --dry-run",
                    "stdout_summary": "ok",
                    "stderr_summary": "",
                    "preflight_status": "ok",
                    "findings_count": 0,
                    "blocker_count": 0,
                    "warning_count": 0,
                    "provenance_assets_checked": 0,
                },
                {
                    "name": "required-bad",
                    "status": "failed",
                    "exit_code": 1,
                    "elapsed_s": 0.1,
                    "required": True,
                    "command": "fake fail",
                    "stderr_summary": "boom",
                },
                {
                    "name": "optional-skip",
                    "status": "skipped",
                    "exit_code": None,
                    "elapsed_s": 0.0,
                    "required": False,
                    "command": "ruff check",
                },
            ]
            with mock.patch.object(self.mod, "_run_layer", return_value=(fake_steps, {"excluded": ["x"]})):
                report = self.mod.execute_ci("fast", out)
            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)
            self.assertEqual(report["summary"]["required_failed"], 1)
            self.assertEqual(report["summary"]["optional_skipped"], 1)

            json_path = out / "ci_report.json"
            md_path = out / "ci_report.md"
            self.assertTrue(json_path.is_file())
            self.assertTrue(md_path.is_file())
            saved = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["schema_version"], "avs.local_ci.v1")
            self.assertEqual(saved["exit_code"], 1)
            self.assertIn("report_paths", saved)
            md = md_path.read_text(encoding="utf-8")
            self.assertIn("Local CI report — fast", md)
            self.assertIn("**FAIL**", md)
            self.assertIn("required-bad", md)
            self.assertIn("boom", md)

    def test_optional_skip_keeps_overall_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run-pass"
            fake_steps = [
                {
                    "name": "preflight",
                    "status": "passed",
                    "exit_code": 0,
                    "elapsed_s": 0.02,
                    "required": True,
                    "command": "python -B -m avs.preflight . --dry-run",
                    "stdout_summary": "ok",
                    "stderr_summary": "",
                    "preflight_status": "ok",
                    "findings_count": 0,
                    "blocker_count": 0,
                    "warning_count": 0,
                    "provenance_assets_checked": 0,
                },
                {
                    "name": "syntax-ast",
                    "status": "passed",
                    "exit_code": 0,
                    "elapsed_s": 0.05,
                    "required": True,
                    "command": "ast",
                },
                {
                    "name": "ruff-check",
                    "status": "skipped",
                    "exit_code": None,
                    "elapsed_s": 0.0,
                    "required": False,
                    "command": "ruff",
                },
            ]
            with mock.patch.object(self.mod, "_run_layer", return_value=(fake_steps, {})):
                report = self.mod.execute_ci("fast", out)
            self.assertTrue(report["ok"])
            self.assertEqual(report["exit_code"], 0)

    def test_fast_ruff_installed_and_failing_is_required_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fast-fail"

            def fake_run_step(name, argv, **kwargs):
                if name == "ruff-check":
                    return self.real_run_step(
                        "ruff-check",
                        [sys.executable, "-B", "-c", "raise SystemExit(7)"],
                        required=kwargs.get("required", True),
                        description=kwargs.get("description"),
                    )
                return self._passed_step(name)

            with (
                mock.patch.object(
                    self.mod,
                    "_find_command",
                    side_effect=lambda name: "C:/fake/ruff" if name == "ruff" else None,
                ),
                mock.patch.object(self.mod, "run_step", side_effect=fake_run_step),
                mock.patch.object(
                    self.mod, "preflight_step", side_effect=lambda *a, **kw: self._passed_step("preflight")
                ),
                mock.patch.object(self.mod, "_tool_versions", return_value={}),
            ):
                report = self.mod.execute_ci("fast", out)

            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)
            self.assertEqual(report["summary"]["required_failed"], 1)
            ruff = next(step for step in report["steps"] if step["name"] == "ruff-check")
            self.assertTrue(ruff["required"])
            self.assertEqual(ruff["status"], "failed")
            self.assertEqual(ruff["exit_code"], 7)
            saved = json.loads((out / "ci_report.json").read_text(encoding="utf-8"))
            self.assertFalse(saved["ok"])
            self.assertEqual(saved["exit_code"], 1)
            saved_ruff = next(step for step in saved["steps"] if step["name"] == "ruff-check")
            self.assertTrue(saved_ruff["required"])
            self.assertEqual(saved_ruff["status"], "failed")

    def test_fast_ruff_unavailable_is_explicitly_skipped_not_faked(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fast-skip"

            with (
                mock.patch.object(self.mod, "_find_command", return_value=None),
                mock.patch.object(
                    self.mod, "run_step", side_effect=lambda name, argv, **kw: self._passed_step(name)
                ),
                mock.patch.object(
                    self.mod, "preflight_step", side_effect=lambda *a, **kw: self._passed_step("preflight")
                ),
                mock.patch.object(self.mod, "_tool_versions", return_value={}),
            ):
                report = self.mod.execute_ci("fast", out)

            self.assertTrue(report["ok"])
            self.assertEqual(report["exit_code"], 0)
            ruff = next(step for step in report["steps"] if step["name"] == "ruff-check")
            self.assertFalse(ruff["required"])
            self.assertEqual(ruff["status"], "skipped")
            self.assertIsNone(ruff["exit_code"])
            self.assertIn("not found on PATH", ruff["stderr_summary"])
            self.assertEqual(report["summary"]["optional_skipped"], 1)
            self.assertEqual(report["summary"]["required_failed"], 0)
            self.assertTrue(report["summary"]["preflight_required"])
            self.assertTrue(report["summary"]["preflight_passed"])

    def test_regression_bench_failure_propagates_exit_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "regression-bench-fail"
            smoke_side_effect, run_step_side_effect, preflight_side_effect = self._mock_regression_dependencies(
                bench_exit_code=9
            )
            with (
                mock.patch.object(
                    self.mod, "smoke_workflow", side_effect=smoke_side_effect
                ),
                mock.patch.object(self.mod, "run_step", side_effect=run_step_side_effect),
                mock.patch.object(self.mod, "preflight_step", side_effect=preflight_side_effect),
                mock.patch.object(
                    self.mod,
                    "_bench_availability",
                    return_value={"available": True, "module": "avs.bench", "status": "available"},
                ),
                mock.patch.object(self.mod, "_tool_versions", return_value={}),
            ):
                report = self.mod.execute_ci("regression", out)

            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)
            bench = next(step for step in report["steps"] if step["name"] == "bench-smoke")
            self.assertTrue(bench["required"])
            self.assertEqual(bench["status"], "failed")
            self.assertEqual(bench["exit_code"], 9)
            self.assertEqual(report["summary"]["required_failed"], 1)

    def test_missing_media_tools_fails_smoke_explicitly(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            plan_step = {
                "name": "plan",
                "status": "passed",
                "exit_code": 0,
                "elapsed_s": 0.01,
                "required": True,
                "command": "plan",
                "stdout_summary": "{}",
            }
            with (
                mock.patch.object(self.mod, "_run_cli_stage", return_value=plan_step),
                mock.patch.object(self.mod, "_find_command", return_value=None),
                mock.patch.object(self.mod, "preflight_step", return_value=self._passed_step("preflight")),
            ):
                steps, meta = self.mod.smoke_workflow(work)
            self.assertEqual(len(steps), 3)
            self.assertEqual(steps[0]["name"], "preflight")
            self.assertEqual(steps[1]["name"], "plan")
            self.assertEqual(steps[2]["name"], "media-tools-check")
            self.assertEqual(steps[2]["exit_code"], 127)
            self.assertEqual(steps[2]["status"], "failed")
            self.assertEqual(meta["missing_tools"], ["ffmpeg", "ffprobe"])

    def test_sanitize_redacts_secrets_and_home(self):
        raw = (
            f"api_key=supersecret123 Bearer abc.def.ghi "
            f"password: hunter2 home={Path.home()}"
        )
        cleaned = self.mod._sanitize(raw)
        self.assertNotIn("supersecret123", cleaned)
        self.assertNotIn("abc.def.ghi", cleaned)
        self.assertNotIn("hunter2", cleaned)
        self.assertIn("[redacted]", cleaned)
        self.assertIn("~", cleaned)

    def test_compare_baseline_flat_nested_and_missing(self):
        current = {
            "tier": "regression",
            "wall_s": 10.0,
            "smoke_wall_s": 8.0,
            "movie_sha256": "aaa",
        }
        ok_flat = self.mod._compare_baseline(
            current, {"tier": "regression", "wall_s": 9.0, "movie_sha256": "aaa"}
        )
        self.assertTrue(ok_flat["ok"])

        regressed = self.mod._compare_baseline(
            {"tier": "regression", "wall_s": 30.0, "movie_sha256": "bbb"},
            {"tier": "regression", "wall_s": 10.0, "movie_sha256": "aaa"},
        )
        self.assertFalse(regressed["ok"])
        kinds = {f["kind"] for f in regressed["findings"]}
        self.assertEqual(kinds, {"regression", "nondeterministic"})

        missing = self.mod._compare_baseline(current, {"tier": "regression", "unrelated": 1})
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["findings"][0]["kind"], "baseline-missing-fields")
        self.assertEqual(missing["status"], "unmeasured")

        nested = {
            "tier": "regression",
            "wall_s": 11.0,
            "metadata": {
                "smoke_wall_s": 8.5,
                "determinism": {"deterministic": True, "hashes": ["aaa", "aaa"]},
            },
        }
        ok_nested = self.mod._compare_baseline(current, nested)
        self.assertTrue(ok_nested["ok"])
        self.assertIn("movie_sha256", ok_nested["deltas"])
        self.assertIn("smoke_wall_s", ok_nested["deltas"])

    def test_compare_baseline_cross_tier_and_missing_tier_are_unmeasured(self):
        current = {
            "tier": "regression",
            "wall_s": 30.0,
            "smoke_wall_s": 20.0,
            "movie_sha256": "aaa",
        }
        for baseline in (
            {"tier": "smoke", "wall_s": 1.0, "metadata": {"wall_s": 1.0}},
            {"wall_s": 1.0, "smoke_wall_s": 1.0, "movie_sha256": "bbb"},
        ):
            with self.subTest(baseline=baseline):
                result = self.mod._compare_baseline(current, baseline)
                self.assertEqual(result["status"], "unmeasured")
                self.assertTrue(result["incompatible"])
                self.assertFalse(result["compatible"])
                self.assertIsNone(result["ok"])
                self.assertEqual(result["deltas"], {})
                self.assertEqual(result["findings"], [])
                self.assertEqual(result["warnings"][0]["kind"], "baseline-incompatible")

    def test_compare_baseline_same_tier_missing_fields_explicit_not_miscompared(self):
        current = {
            "tier": "regression",
            "wall_s": 10.0,
            "smoke_wall_s": 8.0,
            "movie_sha256": "aaa",
        }
        partial = self.mod._compare_baseline(
            current, {"tier": "regression", "wall_s": 9.0}
        )
        self.assertTrue(partial["compatible"])
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["status"], "measured")
        self.assertEqual(set(partial["deltas"]), {"wall_s"})
        self.assertEqual(
            set(partial["missing_fields"]), {"smoke_wall_s", "movie_sha256"}
        )
        warning_kinds = {w["kind"] for w in partial["warnings"]}
        self.assertEqual(warning_kinds, {"baseline-field-missing"})
        self.assertFalse(any(f["kind"] == "regression" for f in partial["findings"]))

    def test_regression_cross_tier_baseline_exits_zero_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "regression-cross-tier"
            baseline_path = root / "smoke-ci-report.json"
            baseline_path.write_text(
                json.dumps({
                    "tier": "smoke",
                    "wall_s": 0.001,
                    "metadata": {"wall_s": 0.001},
                }),
                encoding="utf-8",
            )
            smoke_side_effect, run_step_side_effect, preflight_side_effect = self._mock_regression_dependencies()
            with (
                mock.patch.object(
                    self.mod, "smoke_workflow", side_effect=smoke_side_effect
                ),
                mock.patch.object(self.mod, "run_step", side_effect=run_step_side_effect),
                mock.patch.object(self.mod, "preflight_step", side_effect=preflight_side_effect),
                mock.patch.object(
                    self.mod,
                    "_bench_availability",
                    return_value={"available": True, "module": "avs.bench", "status": "available"},
                ),
                mock.patch.object(self.mod, "_tool_versions", return_value={}),
            ):
                report = self.mod.execute_ci(
                    "regression", out, baseline_report=baseline_path
                )

            self.assertTrue(report["ok"])
            self.assertEqual(report["exit_code"], 0)
            baseline = report["metadata"]["baseline"]
            self.assertEqual(baseline["status"], "unmeasured")
            self.assertTrue(baseline["incompatible"])
            self.assertEqual(baseline["findings"], [])
            self.assertIn("baseline", report["unmeasured"])
            self.assertEqual(report["warnings"][0]["kind"], "baseline-incompatible")
            self.assertIn("## Warnings", (out / "ci_report.md").read_text(encoding="utf-8"))

    def test_regression_same_tier_baseline_passes_with_deltas(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "regression-same-tier"
            digest = self.mod.hashlib.sha256(b"deterministic-smoke-movie").hexdigest()
            baseline_path = root / "regression-ci-report.json"
            baseline_path.write_text(
                json.dumps({
                    "tier": "regression",
                    "wall_s": 100.0,
                    "metadata": {
                        "smoke_wall_s": 100.0,
                        "determinism": {
                            "deterministic": True,
                            "hashes": [digest, digest],
                        },
                    },
                }),
                encoding="utf-8",
            )
            smoke_side_effect, run_step_side_effect, preflight_side_effect = self._mock_regression_dependencies()
            with (
                mock.patch.object(
                    self.mod, "smoke_workflow", side_effect=smoke_side_effect
                ),
                mock.patch.object(self.mod, "run_step", side_effect=run_step_side_effect),
                mock.patch.object(self.mod, "preflight_step", side_effect=preflight_side_effect),
                mock.patch.object(
                    self.mod,
                    "_bench_availability",
                    return_value={"available": True, "module": "avs.bench", "status": "available"},
                ),
                mock.patch.object(self.mod, "_tool_versions", return_value={}),
            ):
                report = self.mod.execute_ci(
                    "regression", out, baseline_report=baseline_path
                )

            self.assertTrue(report["ok"])
            self.assertEqual(report["exit_code"], 0)
            baseline = report["metadata"]["baseline"]
            self.assertTrue(baseline["compatible"])
            self.assertEqual(baseline["status"], "measured")
            self.assertTrue(baseline["ok"])
            self.assertEqual(
                set(baseline["deltas"]), {"wall_s", "smoke_wall_s", "movie_sha256"}
            )
            self.assertTrue(baseline["deltas"]["movie_sha256"]["match"])
            self.assertEqual(report["warnings"], [])

    def test_run_step_missing_command_and_timeout(self):
        missing = self.mod.run_step("missing", ["__avs_no_such_binary_xyz__"])
        self.assertEqual(missing["exit_code"], 127)
        self.assertEqual(missing["status"], "failed")

        timed = self.mod.run_step(
            "timeout",
            [sys.executable, "-B", "-c", "import time; time.sleep(2)"],
            timeout=0.1,
        )
        self.assertEqual(timed["exit_code"], 124)
        self.assertEqual(timed["status"], "timed_out")

    def test_preflight_step_required_and_reports_deny_list_in_temp_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._make_git_fixture(root)
            injected = {
                "media/clip.mp4": b"\x00\x00\x00\x18ftypmp42",
                "subs/cues.srt": b"1\n00:00:00,000 --> 00:00:01,000\nhello\n",
                "fonts/display.ttf": b"\x00\x01\x00\x00",
                "weights/model.safetensors": b"\x00\x01\x02\x03",
            }
            for rel, data in injected.items():
                target = root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

            step = self.mod.preflight_step(root=root, timeout=30)
            self.assertEqual(step["name"], "preflight")
            self.assertTrue(step["required"])
            self.assertEqual(step["status"], "failed")
            self.assertEqual(step["exit_code"], 1)
            self.assertGreaterEqual(step["blocker_count"], len(injected))
            self.assertGreaterEqual(step["findings_count"], len(injected))
            self.assertEqual(step["preflight_status"], "failed")
            paths = {
                finding.get("path")
                for finding in step["findings"]
                if finding.get("severity") == "blocker"
            }
            self.assertTrue(set(injected) <= paths, paths)

            with mock.patch.object(self.mod, "_run_layer", return_value=([step], {"preflight": {
                "status": step["status"], "exit_code": step["exit_code"],
                "blocker_count": step["blocker_count"],
            }})):
                report = self.mod.execute_ci("fast", out)
            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)
            self.assertTrue(report["summary"]["preflight_required"])
            self.assertFalse(report["summary"]["preflight_passed"])
            saved = json.loads((out / "ci_report.json").read_text(encoding="utf-8"))
            md = (out / "ci_report.md").read_text(encoding="utf-8")
            self.assertEqual(saved["exit_code"], 1)
            self.assertIn("## Preflight", md)
            self.assertIn("| preflight | True | failed | 1 | failed |", md)
            self.assertIn("media/clip.mp4", md)
            self.assertIn("findings_count", json.dumps(saved))

    def test_preflight_step_redacts_synthetic_secret_in_reports(self):
        aws_token = "AK" + "IA" + "0123456789ABCDEF"
        gh_token = "gh" + "p_" + ("A1b2C3d4E5" * 3) + "XyZ9"
        generic_val = "Zx9Qv2Mn8Lp4Rt7Wc1Yb"
        config_text = "\n".join([
            f'AWS_ID = "{aws_token}"',
            f'GH_TOKEN = "{gh_token}"',
            f'api_key = "{generic_val}"',
        ]) + "\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._make_git_fixture(root)
            (root / "synthetic_config.py").write_text(config_text, encoding="utf-8")

            step = self.mod.preflight_step(root=root, timeout=30)
            self.assertEqual(step["status"], "failed")
            self.assertEqual(step["exit_code"], 1)
            self.assertEqual(step["blocker_count"], 3)
            rules = {finding.get("rule_id") for finding in step["findings"]}
            self.assertIn("secret.aws_access_key_id", rules)
            self.assertIn("secret.github_pat_classic", rules)
            self.assertIn("secret.generic_api_key_assignment", rules)
            serialized = json.dumps(step, ensure_ascii=False)
            for raw in (aws_token, gh_token, generic_val):
                self.assertNotIn(raw, serialized)
            self.assertIn("[REDACTED]", serialized)

            with mock.patch.object(
                self.mod, "_run_layer",
                return_value=([step], {"preflight": {"status": "failed", "blocker_count": 3}}),
            ):
                report = self.mod.execute_ci("smoke", out)
            md = (out / "ci_report.md").read_text(encoding="utf-8")
            saved_text = (out / "ci_report.json").read_text(encoding="utf-8")
            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)
            for raw in (aws_token, gh_token, generic_val):
                self.assertNotIn(raw, md)
                self.assertNotIn(raw, saved_text)
            self.assertIn("[REDACTED]", saved_text)
            self.assertIn("aws_access_key_id", md)
            self.assertIn("content redacted", md)

    def test_preflight_provenance_negative_manifest_fails_closed(self):
        cases = [
            ("missing_field", {"version": 1, "assets": [
                {"path": "asset.txt", "source": "local", "sha256": "0" * 64}
            ]}, "provenance_missing_field"),
            ("invalid_sha", {"version": 1, "assets": [
                {"path": "asset.txt", "source": "local", "license": "CC0", "sha256": "not-a-sha"}
            ]}, "provenance_invalid_sha256"),
            ("path_traversal", {"version": 1, "assets": [
                {"path": "../../outside.txt", "source": "local", "license": "CC0", "sha256": "0" * 64}
            ]}, "provenance_path_unsafe"),
            ("sha_mismatch", {"version": 1, "assets": [
                {"path": "asset.txt", "source": "local", "license": "CC0", "sha256": "0" * 64}
            ]}, "provenance_sha256_mismatch"),
        ]
        for name, manifest, expected_code in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "repo"
                out = Path(tmp) / f"out-{name}"
                root.mkdir()
                self._make_git_fixture(root)
                (root / "asset.txt").write_text("synthetic-license-safe-asset\n", encoding="utf-8")
                manifest_path = root / "provenance.json"
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False) + "\n", encoding="utf-8"
                )
                step = self.mod.preflight_step(manifest=manifest_path, root=root, timeout=30)
                self.assertEqual(step["status"], "failed")
                self.assertEqual(step["exit_code"], 1)
                self.assertTrue(step["required"])
                self.assertEqual(step["preflight_status"], "failed")
                codes = {finding.get("code") for finding in step["findings"]}
                self.assertIn(expected_code, codes, codes)
                self.assertGreaterEqual(step["blocker_count"], 1)
                self.assertEqual(step["provenance_manifest"], str(manifest_path.resolve()))
                with mock.patch.object(
                    self.mod, "_run_layer",
                    return_value=([step], {"preflight": {
                        "status": "failed", "blocker_count": step["blocker_count"],
                    }}),
                ):
                    report = self.mod.execute_ci("fast", out, provenance_manifest=manifest_path)
                self.assertFalse(report["ok"])
                self.assertEqual(report["exit_code"], 1)
                saved = json.loads((out / "ci_report.json").read_text(encoding="utf-8"))
                md = (out / "ci_report.md").read_text(encoding="utf-8")
                self.assertEqual(saved["summary"]["required_failed"], 1)
                self.assertIn("## Preflight", md)
                self.assertIn(expected_code, md)
                self.assertIn("| preflight | True | failed | 1 | failed |", md)

    def test_preflight_provenance_valid_manifest_reports_checked_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._make_git_fixture(root)
            asset = root / "asset.txt"
            asset.write_text("synthetic-license-safe-asset\n", encoding="utf-8")
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()
            manifest_path = root / "provenance.json"
            manifest_path.write_text(json.dumps({
                "version": 1,
                "assets": [{
                    "path": "asset.txt",
                    "source": "synthetic fixture",
                    "license": "CC0-1.0",
                    "sha256": digest,
                }],
            }) + "\n", encoding="utf-8")

            step = self.mod.preflight_step(manifest=manifest_path, root=root, timeout=30)
            self.assertEqual(step["status"], "passed", step)
            self.assertEqual(step["exit_code"], 0)
            self.assertEqual(step["preflight_status"], "ok")
            self.assertEqual(step["provenance_assets_checked"], 1)
            self.assertEqual(step["blocker_count"], 0)
            self.assertIn("provenance_manifest", {
                item.get("role") for item in step["inputs"]
            })
            with mock.patch.object(
                self.mod, "_run_layer",
                return_value=([step], {"preflight": {
                    "status": "passed", "provenance_assets_checked": 1,
                }}),
            ):
                report = self.mod.execute_ci("fast", out, provenance_manifest=manifest_path)
            self.assertTrue(report["ok"], report)
            md = (out / "ci_report.md").read_text(encoding="utf-8")
            self.assertIn("## Preflight", md)
            self.assertIn("| preflight | True | passed | 0 | ok | 0 | 0 | 0 | 1 |", md)

            invalid_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            invalid_manifest["assets"][0]["sha256"] = "0" * 64
            bad_manifest = Path(tmp) / "invalid-provenance.json"
            bad_manifest.write_text(
                json.dumps(invalid_manifest) + "\n", encoding="utf-8"
            )
            cli_out = Path(tmp) / "cli-out"
            proc = self._run_cli(
                "--tier",
                "smoke",
                "--out",
                str(cli_out),
                "--provenance-manifest",
                str(bad_manifest),
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            cli_report = json.loads((cli_out / "ci_report.json").read_text(encoding="utf-8"))
            cli_preflight = next(
                s for s in cli_report["steps"] if s["name"] == "preflight"
            )
            self.assertTrue(cli_preflight["required"])
            self.assertEqual(cli_preflight["status"], "failed")
            self.assertEqual(cli_preflight["exit_code"], 1)
            self.assertGreaterEqual(cli_preflight["blocker_count"], 1)
            self.assertEqual(cli_preflight["preflight_status"], "failed")
            self.assertTrue(
                {"provenance_path_missing", "provenance_sha256_mismatch"}
                & {f.get("code") for f in cli_preflight["findings"]}
            )

    def test_preflight_cannot_be_masked_by_optional_or_skipped_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "masked"
            fake_steps = [
                {
                    "name": "preflight",
                    "status": "skipped",
                    "exit_code": None,
                    "elapsed_s": 0.01,
                    "required": False,
                    "command": "python -B -m avs.preflight . --dry-run",
                    "preflight_failure_code": "preflight_command_not_found",
                },
                self._passed_step("fast-unit-tests"),
            ]
            with mock.patch.object(self.mod, "_run_layer", return_value=(fake_steps, {})):
                report = self.mod.execute_ci("fast", out)
            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)
            self.assertFalse(report["summary"]["preflight_required"])
            self.assertFalse(report["summary"]["preflight_passed"])
            saved = json.loads((out / "ci_report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["exit_code"], 1)
            self.assertFalse(saved["summary"]["preflight_required"])
            self.assertEqual(saved["steps"][0]["status"], "skipped")

    def test_preflight_missing_or_abnormal_exit_is_required_failure(self):
        cases = [
            ("missing_module", None, "preflight_unavailable"),
            (
                "invalid_json_zero_exit",
                [sys.executable, "-B", "-c", "print('not-json')"],
                "preflight_invalid_json",
            ),
            (
                "nonzero_no_receipt",
                [sys.executable, "-B", "-c", "raise SystemExit(3)"],
                "preflight_receipt_unavailable",
            ),
        ]
        for name, argv, expected_code in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / name
                if name == "missing_module":
                    argv = [
                        sys.executable,
                        "-B",
                        "-c",
                        "import runpy; runpy.run_module('no_such_avs_preflight_module', run_name='__main__')",
                    ]
                with mock.patch.object(self.mod, "_preflight_command", return_value=argv):
                    step = self.mod.preflight_step()
                self.assertTrue(step["required"])
                self.assertEqual(step["status"], "failed")
                self.assertNotEqual(step["exit_code"], 0)
                self.assertEqual(step["preflight_failure_code"], expected_code)
                self.assertIsNone(step["preflight_status"])
                self.assertIsNotNone(step["preflight_error"])
                with mock.patch.object(
                    self.mod, "_run_layer",
                    return_value=([step], {"preflight": {"status": "failed"}}),
                ):
                    report = self.mod.execute_ci("fast", out)
                self.assertFalse(report["ok"])
                self.assertEqual(report["exit_code"], 1)
                self.assertFalse(report["summary"]["preflight_passed"])
                md = (out / "ci_report.md").read_text(encoding="utf-8")
                self.assertIn("preflight", md)
                self.assertIn(step["preflight_failure_code"], (out / "ci_report.json").read_text(encoding="utf-8"))

    def test_preflight_execution_exception_and_timeout_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "exc"
            with mock.patch.object(
                self.mod.subprocess, "run", side_effect=OSError("simulated exec failure")
            ):
                step = self.mod.preflight_step()
            self.assertTrue(step["required"])
            self.assertEqual(step["status"], "failed")
            self.assertEqual(step["exit_code"], 126)
            self.assertEqual(step["preflight_failure_code"], "preflight_execution_error")
            self.assertIn("simulated exec failure", step["stderr_summary"])
            with mock.patch.object(
                self.mod, "_run_layer",
                return_value=([step], {"preflight": {"status": "failed"}}),
            ):
                report = self.mod.execute_ci("fast", out)
            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "timeout"
            with mock.patch.object(
                self.mod.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(["python", "-B"], 0.01),
            ):
                step = self.mod.preflight_step(timeout=0.01)
            self.assertEqual(step["status"], "timed_out")
            self.assertEqual(step["exit_code"], 124)
            self.assertEqual(step["preflight_failure_code"], "preflight_timeout")
            with mock.patch.object(
                self.mod, "_run_layer",
                return_value=([step], {"preflight": {"status": "timed_out"}}),
            ):
                report = self.mod.execute_ci("fast", out)
            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)

    def test_report_json_and_markdown_preflight_summary_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._make_git_fixture(root)
            (root / "bad.srt").write_text("1\nsubtitle\n", encoding="utf-8")
            step = self.mod.preflight_step(root=root, timeout=30)
            with mock.patch.object(
                self.mod, "_run_layer",
                return_value=([step], {"preflight": {
                    "status": step["status"], "exit_code": step["exit_code"],
                    "findings_count": step["findings_count"],
                    "blocker_count": step["blocker_count"],
                    "warning_count": step["warning_count"],
                }}),
            ):
                report = self.mod.execute_ci("fast", out)
            saved = json.loads((out / "ci_report.json").read_text(encoding="utf-8"))
            md = (out / "ci_report.md").read_text(encoding="utf-8")
            saved_step = next(s for s in saved["steps"] if s["name"] == "preflight")
            self.assertEqual(saved_step["findings_count"], report["steps"][0]["findings_count"])
            self.assertEqual(saved_step["blocker_count"], report["steps"][0]["blocker_count"])
            self.assertEqual(saved_step["warning_count"], report["steps"][0]["warning_count"])
            table_row = (
                f"| preflight | True | {saved_step['status']} | {saved_step['exit_code']} | "
                f"{saved_step['preflight_status']} | {saved_step['findings_count']} | "
                f"{saved_step['blocker_count']} | {saved_step['warning_count']} | "
                f"{saved_step['provenance_assets_checked']} | {saved_step['elapsed_s']} |"
            )
            self.assertIn(table_row, md)
            self.assertIn(f"- Required steps: `{saved['summary']['required_passed']}/"
                          f"{saved['summary']['required_total']}` passed", md)
            self.assertEqual(saved["summary"], report["summary"])
            self.assertFalse(report["ok"])
            self.assertEqual(report["exit_code"], 1)


if __name__ == "__main__":
    unittest.main()
