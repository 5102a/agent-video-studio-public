"""Tests for tools/harness_check.py using minimal temporary fixtures."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "tools" / "harness_check.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("harness_check", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build_fixture(root: Path) -> None:
    _write(
        root,
        "avs/project.py",
        "LONGFORM_MAX_SHOTS = 256\n"
        "LONGFORM_MAX_DURATION_MINUTES = 60\n"
        'def plan(project):\n'
        '    data = open(project, "rb").read(1024 * 1024 + 1)\n'
        '    _number(doc["version"], 1, 1, "version")\n'
        '    fps = _number(doc["fps"], 1, 120, "fps")\n'
        '    limit = fps * 60 * 30\n'
        '    if not 1 <= len(doc["shots"]) <= 128:\n'
        '        raise ValueError("expected 1..128 shots")\n',
    )
    _write(
        root,
        "avs/media.py",
        "def _run(tool, *args):\n    return subprocess.run([], timeout=300)\n",
    )
    _write(
        root,
        "avs/inspect_take.py",
        "LIMIT = 12000\n"
        "LONGFORM_LIMIT = 432000\n"
        "THRESHOLDS = {\n"
        '    "low_motion_mad": 0.5,\n'
        '    "flash_step_mad": 32,\n'
        '    "flash_return_mad": 8,\n'
        '    "loop_ssim_drop": 0.08,\n'
        '    "safe_margin": 0.05,\n'
        '    "min_text_seconds": 1,\n'
        '    "tolerance_lu": 1,\n'
        '    "max_dbtp": -1,\n'
        "}\n",
    )
    _write(
        root,
        "avs/remux.py",
        "LONGFORM_LIMIT = 432000\n"
        'def reuse(doc):\n    if doc["frames"] > 12000:\n        return False\n',
    )
    _write(root, "avs/sound.py", "MAX_SECONDS = 1800\nLONGFORM_MAX_SECONDS = 3600\n")
    _write(
        root,
        "avs/director.py",
        "def _brief(doc):\n    if not 1 <= len(beats) <= 128:\n        raise ValueError\n",
    )
    _write(
        root,
        "avs/__main__.py",
        "def main(commands):\n"
        '    commands.add_parser("plan")\n'
        '    for name in ("render", "verify"):\n'
        "        commands.add_parser(name)\n",
    )
    _write(
        root,
        "avs/art/catalog.json",
        json.dumps([
            {"id": "s1", "family": "type"},
            {"id": "s2", "family": "shape"},
            {"id": "demo", "family": "recipes"},
        ]),
    )
    _write(root, "avs/art/recipes.py", 'RECIPES = {"demo": object}\n')
    _write(
        root,
        "docs/project.md",
        "最大 1 MiB。\n"
        "版本 1，帧率为 1–120。\n"
        "按播放次序排列 1–128 镜，合计最长 30 分钟。\n"
        "子进程限时 300 秒。\n"
        "longform 扩展为 1–256 镜，最长 60 分钟。\n"
        "python -B -m avs plan project.json\n",
    )
    _write(
        root,
        "docs/inspect.md",
        "每条 FFmpeg 命令限 300 秒，最多 12000 帧，longform 至 432000 帧。\n"
        "低于 0.5 标记低运动，均至少 32，至多 8。\n"
        "低 0.08 以上提示复看。\n"
        "超过 −1 dBTP 提示，偏离目标超过 1 LU 提示。\n"
        "不足该轴 5% 标记 unsafe，少于 1 秒标记 short。\n",
    )
    _write(root, "docs/production.md", "全片不超过 12,000 帧；longform 提高至 432,000 帧。\n")
    _write(root, "docs/sound.md", "最长 1800 秒；longform 提高至 3600 秒。\n")
    _write(root, "docs/director.md", "beats 需按 24 fps 规划。\n")
    _write(root, "docs/creative-workflow.md", "支持 2 种风格与 1 个配方。\n")
    _write(root, "docs/motion-recipes.md", "## 1 个可运行示例\n")
    _write(
        root,
        ".agents/skills/avs-demo/SKILL.md",
        "---\n"
        "name: avs-demo\n"
        "description: Demo skill for tests.\n"
        "---\n"
        "Use `python -B -m avs plan project.json`.\n",
    )
    _write(root, "AGENTS.md", "Use avs-demo for checks.\n")
    _write(root, "README.md", "Historical fixture limits: 64 KiB and 720 frames.\n")


def _snapshot_tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*")}


class HarnessCheckTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load_module()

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

    def test_clean_fixture_exit_zero_and_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_fixture(root)
            proc = self._run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["schema_version"], "avs.harness_check.v1")
            self.assertTrue(report["ok"])
            self.assertEqual(report["findings"], [])
            for key in ("checks", "summary", "tool_versions", "root"):
                self.assertIn(key, report)
            self.assertEqual(report["summary"]["error_count"], 0)
            self.assertGreater(report["summary"]["checks"], 0)

    def test_detects_source_constant_drift_dynamically(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_fixture(root)
            project_py = root / "avs" / "project.py"
            text = project_py.read_text(encoding="utf-8")
            text = text.replace("<= 128", "<= 64")
            text = text.replace("fps * 60 * 30", "fps * 60 * 45")
            text = text.replace("1024 * 1024 + 1", "2 * 1024 * 1024 + 1")
            project_py.write_text(text, encoding="utf-8")

            proc = self._run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            self.assertFalse(report["ok"])
            by_check = {f["check"]: f for f in report["findings"]}
            self.assertIn("project.shot_limit", by_check)
            self.assertEqual(by_check["project.shot_limit"]["expected"], 64)
            self.assertEqual(by_check["project.shot_limit"]["actual"], 128)
            self.assertIn("project.duration_limit", by_check)
            self.assertEqual(by_check["project.duration_limit"]["expected"], 45)
            self.assertEqual(by_check["project.duration_limit"]["actual"], 30)
            self.assertIn("project.json_size", by_check)
            self.assertEqual(by_check["project.json_size"]["expected"], 2)
            self.assertEqual(by_check["project.json_size"]["actual"], 1)
            for finding in by_check.values():
                self.assertEqual(finding["file"], "docs/project.md")
                self.assertGreaterEqual(finding["line"], 1)
                self.assertEqual(finding["severity"], "error")

    def test_detects_doc_drift_with_file_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_fixture(root)
            inspect_md = root / "docs" / "inspect.md"
            inspect_md.write_text(
                inspect_md.read_text(encoding="utf-8").replace("12000 帧", "6000 帧"),
                encoding="utf-8",
            )
            project_md = root / "docs" / "project.md"
            project_md.write_text(
                project_md.read_text(encoding="utf-8").replace("300 秒", "60 秒"),
                encoding="utf-8",
            )
            proc = self._run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            checks = {f["check"]: f for f in report["findings"]}
            self.assertEqual(checks["inspect.limit"]["file"], "docs/inspect.md")
            self.assertEqual(checks["inspect.limit"]["line"], 1)
            self.assertEqual(checks["media.subprocess_timeout"]["file"], "docs/project.md")
            self.assertEqual(checks["media.subprocess_timeout"]["line"], 4)

    def test_detects_cli_skill_and_catalog_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_fixture(root)
            _write(
                root,
                ".agents/skills/avs-demo/SKILL.md",
                "---\n"
                "name: wrong-name\n"
                "description: Broken skill.\n"
                "---\n"
                "Use `python -B -m avs ghost project.json`.\n",
            )
            _write(root, "docs/creative-workflow.md", "支持 9 种风格与 4 个配方。\n")
            proc = self._run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            checks = {f["check"] for f in report["findings"]}
            self.assertIn("cli.commands", checks)
            self.assertIn("skills.metadata", checks)
            self.assertIn("art.catalog_declarations", checks)

    def test_missing_optional_files_and_bad_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_fixture(root)
            for optional in (
                "docs/director.md",
                "docs/creative-workflow.md",
                "docs/motion-recipes.md",
                "AGENTS.md",
                "README.md",
            ):
                (root / optional).unlink()
            proc = self._run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads(proc.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["summary"]["error_count"], 0)

            missing = root / "does-not-exist"
            bad = self._run_cli("--root", str(missing), "--json")
            self.assertEqual(bad.returncode, 2)
            bad_report = json.loads(bad.stdout)
            self.assertFalse(bad_report["ok"])
            self.assertEqual(bad_report["findings"][0]["check"], "root")

    def test_different_cwd_and_no_writes(self):
        with tempfile.TemporaryDirectory() as fix_tmp, tempfile.TemporaryDirectory() as cwd_tmp:
            root = Path(fix_tmp)
            other = Path(cwd_tmp)
            _build_fixture(root)
            before_root = _snapshot_tree(root)
            before_cwd = _snapshot_tree(other)
            proc = self._run_cli("--root", str(root), "--json", cwd=other)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(_snapshot_tree(root), before_root)
            self.assertEqual(_snapshot_tree(other), before_cwd)

    def test_detects_remux_constant_and_longform_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_fixture(root)
            _write(
                root,
                "avs/project.py",
                "MAX_PROJECT_BYTES = 1048576\n"
                "MAX_SHOTS = 128\n"
                "MAX_DURATION_MINUTES = 30\n"
                "LONGFORM_MAX_SHOTS = 256\n"
                "LONGFORM_MAX_DURATION_MINUTES = 60\n"
                'def plan(project):\n'
                '    _number(doc["version"], 1, 1, "version")\n'
                '    fps = _number(doc["fps"], 1, 120, "fps")\n',
            )
            _write(
                root,
                "avs/remux.py",
                "LIMIT = 9000\n"
                "LONGFORM_LIMIT = 400000\n"
                'def reuse(doc, *, longform=False):\n'
                '    if doc["frames"] > (LONGFORM_LIMIT if longform else LIMIT):\n'
                '        return False\n',
            )
            _write(
                root,
                "avs/inspect_take.py",
                "LIMIT = 12000\n"
                "LONGFORM_LIMIT = 400000\n"
                "THRESHOLDS = {\n"
                '    "low_motion_mad": 0.5, "flash_step_mad": 32, "flash_return_mad": 8,\n'
                '    "loop_ssim_drop": 0.08, "safe_margin": 0.05, "min_text_seconds": 1,\n'
                '    "tolerance_lu": 1, "max_dbtp": -1,\n'
                "}\n",
            )
            _write(
                root,
                "avs/sound.py",
                "MAX_SECONDS = 1800\nLONGFORM_MAX_SECONDS = 7200\n",
            )
            _write(
                root,
                "docs/project.md",
                "最大 1 MiB。\n"
                "版本 1，帧率为 1–120。\n"
                "按播放次序排列 1–128 镜，合计最长 30 分钟。\n"
                "longform 扩展为 1–192 镜，最长 45 分钟。\n"
                "子进程限时 300 秒。\n"
                "python -B -m avs plan project.json\n",
            )
            _write(
                root,
                "docs/inspect.md",
                "每条 FFmpeg 命令限 300 秒，最多 12000 帧，longform 至 432000 帧。\n"
                "低于 0.5 标记低运动，均至少 32，至多 8。\n"
                "低 0.08 以上提示复看。\n"
                "超过 −1 dBTP 提示，偏离目标超过 1 LU 提示。\n"
                "不足该轴 5% 标记 unsafe，少于 1 秒标记 short。\n",
            )
            _write(
                root,
                "docs/production.md",
                "全片不超过 12,000 帧；longform 提高至 432,000 帧。\n",
            )
            _write(
                root,
                "docs/sound.md",
                "最长 1800 秒；longform 提高至 3600 秒。\n",
            )
            proc = self._run_cli("--root", str(root), "--json")
            self.assertEqual(proc.returncode, 1)
            report = json.loads(proc.stdout)
            checks = {f["check"] for f in report["findings"]}
            self.assertTrue({
                "project.longform_shot_limit",
                "project.longform_duration_limit",
                "inspect.longform_limit",
                "remux.frame_limit",
                "remux.longform_frame_limit",
                "sound.longform_duration_limit",
            } <= checks, report["findings"])

    def test_longform_and_sound_checks_fail_closed_on_missing_declarations(self):
        cases = (
            ("remove inspect longform constant", "avs/inspect_take.py",
             lambda text: text.replace("LONGFORM_LIMIT = 432000\n", ""),
             "inspect.longform_limit"),
            ("remove inspect longform sentence", "docs/inspect.md",
             lambda text: text.replace("，longform 至 432000 帧", ""),
             "inspect.longform_limit"),
            ("remove sound longform constant", "avs/sound.py",
             lambda text: text.replace("LONGFORM_MAX_SECONDS = 3600\n", ""),
             "sound.longform_duration_limit"),
            ("remove sound longform sentence", "docs/sound.md",
             lambda text: text.replace("；longform 提高至 3600 秒", ""),
             "sound.longform_duration_limit"),
            ("remove sound default constant", "avs/sound.py",
             lambda text: text.replace("MAX_SECONDS = 1800\n", ""),
             "sound.duration_limit"),
            ("remove sound default sentence", "docs/sound.md",
             lambda text: text.replace("最长 1800 秒；", ""),
             "sound.duration_limit"),
            ("remove project longform shot constant", "avs/project.py",
             lambda text: text.replace("LONGFORM_MAX_SHOTS = 256\n", ""),
             "project.longform_shot_limit"),
            ("remove project longform duration constant", "avs/project.py",
             lambda text: text.replace("LONGFORM_MAX_DURATION_MINUTES = 60\n", ""),
             "project.longform_duration_limit"),
            ("remove project longform shot sentence", "docs/project.md",
             lambda text: text.replace("longform 扩展为 1–256 镜，最长 60 分钟。\n", ""),
             "project.longform_shot_limit"),
            ("remove project longform duration sentence", "docs/project.md",
             lambda text: text.replace("longform 扩展为 1–256 镜，最长 60 分钟。\n", ""),
             "project.longform_duration_limit"),
            ("remove remux longform constant", "avs/remux.py",
             lambda text: text.replace("LONGFORM_LIMIT = 432000\n", ""),
             "remux.longform_frame_limit"),
            ("remove remux longform sentence", "docs/production.md",
             lambda text: text.replace("；longform 提高至 432,000 帧", ""),
             "remux.longform_frame_limit"),
            ("remove remux default sentence", "docs/production.md",
             lambda text: text.replace("全片不超过 12,000 帧；", ""),
             "remux.frame_limit"),
        )
        for name, rel, mutate, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _build_fixture(root)
                target = root / rel
                updated = mutate(target.read_text(encoding="utf-8"))
                self.assertNotEqual(updated, target.read_text(encoding="utf-8"))
                target.write_text(updated, encoding="utf-8")
                report = self.mod.check_repository(root)
                self.assertFalse(report["ok"], name)
                self.assertIn(expected, {f["check"] for f in report["findings"]}, report)
                self.assertIsNotNone(report["checks"].get(expected), name)

        for rel, expected in (
            ("docs/production.md", "remux.frame_limit"),
            ("docs/sound.md", "sound.duration_limit"),
        ):
            with self.subTest(missing_doc=rel), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _build_fixture(root)
                (root / rel).unlink()
                report = self.mod.check_repository(root)
                self.assertFalse(report["ok"], rel)
                self.assertIn(expected, {f["check"] for f in report["findings"]}, report)

    def test_real_repo_is_zero_drift(self):
        report = self.mod.check_repository(REPO_ROOT)
        self.assertTrue(report["ok"], report["findings"])
        self.assertEqual(report["summary"]["error_count"], 0)


if __name__ == "__main__":
    unittest.main()
