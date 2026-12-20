"""Unit tests for the read-only `avs.preflight` module and CLI."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from avs import preflight, receipt


def _git_init(repo: Path) -> None:
    git_bin = shutil.which("git")
    if not git_bin:
        raise unittest.SkipTest("git not available on PATH")
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(
        [git_bin, "init", "-q"],
        cwd=str(repo),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=30,
        creationflags=creationflags,
    )


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    snap: dict[str, tuple[str, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            st = os.lstat(path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snap[rel] = (digest, st.st_size)
    return snap


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PreflightTests(unittest.TestCase):
    def test_clean_git_repo_and_ignored_outputs_not_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git_init(root)
            (root / ".gitignore").write_text("/outputs/\n", encoding="utf-8")
            (root / "notes.md").write_text("# Clean repo\n", encoding="utf-8")
            out_dir = root / "outputs"
            out_dir.mkdir()
            (out_dir / "ignored_render.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (out_dir / "ignored_audio.mp3").write_bytes(b"ID3\x00fake")

            doc = preflight.run_preflight(root)
            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["command"], "avs.preflight")
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["exit_code"], 0)
            self.assertEqual(doc["findings"], [])
            self.assertIn("disk_free_bytes", doc["metrics"])
            self.assertNotIn(str(root), receipt.dumps_receipt(doc))

    def test_unignored_media_and_sensitive_files_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git_init(root)
            (root / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (root / "track.mp3").write_bytes(b"ID3\x00fake")
            (root / ".env.local").write_text("MODE=dev\n", encoding="utf-8")
            (root / "weights.safetensors").write_bytes(b"\x00\x01\x02")
            (root / "subs.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
            (root / "font.ttf").write_bytes(b"\x00\x01\x00\x00")

            doc = preflight.run_preflight(root)
            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["exit_code"], 1)
            flagged = {f.get("path") for f in doc["findings"] if f.get("severity") == "blocker"}
            self.assertTrue(
                {
                    "cover.png",
                    "track.mp3",
                    ".env.local",
                    "weights.safetensors",
                    "subs.srt",
                    "font.ttf",
                }
                <= flagged,
                flagged,
            )

    def test_explicit_paths_catches_ignored_media_and_rejects_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git_init(root)
            (root / ".gitignore").write_text("/outputs/\n", encoding="utf-8")
            out_dir = root / "outputs"
            out_dir.mkdir()
            (out_dir / "candidate.png").write_bytes(b"\x89PNG\r\n\x1a\n")

            doc = preflight.run_preflight(
                root,
                paths=["outputs/candidate.png", "../outside.txt", "/abs/path.txt", "a\\b.txt"],
                strict_git=True,
            )
            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["exit_code"], 1)
            codes = {f["code"] for f in doc["findings"]}
            self.assertIn("forbidden_suffix", codes)
            self.assertIn("path_unsafe", codes)

    def test_secret_scan_detects_synthetic_tokens_without_leaking_value(self) -> None:
        aws_token = "AK" + "IA" + "0123456789ABCDEF"
        gh_token = "gh" + "p_" + ("A1b2C3d4E5" * 3) + "XyZ9"
        pem_header = "-----" + "BEGIN " + "RSA PRIVATE KEY-----"
        generic_val = "Zx9Qv2Mn8Lp4Rt7Wc1Yb"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.py").write_text(
                "\n".join(
                    [
                        "CLEAN = True",
                        f'AWS_ID = "{aws_token}"',
                        f'GH_TOKEN = "{gh_token}"',
                        f'KEY_HDR = "{pem_header}"',
                        f'api_key = "{generic_val}"',
                        'api_key = "your_placeholder_example_key_here"',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            doc = preflight.run_preflight(root, paths=["config.py"], strict_git=False)
            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["exit_code"], 1)

            raw_json = receipt.dumps_receipt(doc)
            for secret in (aws_token, gh_token, pem_header, generic_val):
                self.assertNotIn(secret, raw_json)

            rules = {(f.get("rule_id"), f.get("line")) for f in doc["findings"]}
            self.assertIn(("secret.aws_access_key_id", 2), rules)
            self.assertIn(("secret.github_pat_classic", 3), rules)
            self.assertIn(("secret.pem_private_key", 4), rules)
            self.assertIn(("secret.generic_api_key_assignment", 5), rules)
            self.assertFalse(any(line == 6 for _, line in rules))

    def test_provenance_manifest_valid_and_negative_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"synthetic asset bytes"
            asset = root / "assets" / "note.txt"
            asset.parent.mkdir(parents=True)
            asset.write_bytes(data)

            good_manifest = root / "provenance.json"
            good_manifest.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "assets": [
                            {
                                "path": "assets/note.txt",
                                "source": "synthetic-unit-test",
                                "license": "CC0-1.0",
                                "sha256": _sha256(data),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            ok_doc = preflight.run_preflight(
                root, paths=["assets/note.txt"], strict_git=False, provenance_manifest=good_manifest
            )
            self.assertTrue(receipt.validate_receipt(ok_doc)["ok"])
            self.assertEqual(ok_doc["status"], "ok")
            self.assertEqual(ok_doc["metrics"]["provenance_assets_checked"], 1)

            # Negative cases: missing field, traversal, bad hash, missing file
            bad_manifest = root / "bad_provenance.json"
            bad_manifest.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "assets": [
                            {
                                "path": "assets/note.txt",
                                "source": "",
                                "license": "CC0-1.0",
                                "sha256": _sha256(data),
                            },
                            {
                                "path": "../escape.txt",
                                "source": "x",
                                "license": "CC0-1.0",
                                "sha256": _sha256(data),
                            },
                            {
                                "path": "assets/note.txt",
                                "source": "x",
                                "license": "CC0-1.0",
                                "sha256": "0" * 64,
                            },
                            {
                                "path": "assets/missing.txt",
                                "source": "x",
                                "license": "CC0-1.0",
                                "sha256": _sha256(data),
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            bad_doc = preflight.run_preflight(
                root, paths=["assets/note.txt"], strict_git=False, provenance_manifest=bad_manifest
            )
            self.assertEqual(bad_doc["status"], "failed")
            codes = {f["code"] for f in bad_doc["findings"]}
            self.assertIn("provenance_missing_field", codes)
            self.assertIn("provenance_path_unsafe", codes)
            self.assertIn("provenance_sha256_mismatch", codes)
            self.assertIn("provenance_path_missing", codes)

    def test_symlink_or_reparse_rejected_in_explicit_paths_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "real.txt"
            target.write_text("hello\n", encoding="utf-8")
            manifest = root / "prov.json"
            manifest.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "assets": [
                            {
                                "path": "real.txt",
                                "source": "synthetic",
                                "license": "CC0-1.0",
                                "sha256": _sha256(target.read_bytes()),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch("avs.preflight._is_link_or_reparse", return_value=True):
                doc_paths = preflight.run_preflight(root, paths=["real.txt"], strict_git=False)
                self.assertEqual(doc_paths["status"], "failed")
                self.assertIn("path_reparse_rejected", {f["code"] for f in doc_paths["findings"]})

                doc_prov = preflight.run_preflight(
                    root, paths=[], strict_git=False, provenance_manifest=manifest
                )
                self.assertEqual(doc_prov["status"], "failed")
                self.assertIn(
                    "provenance_unsafe_path", {f["code"] for f in doc_prov["findings"]}
                )

    def test_disk_budget_insufficient_and_invalid_budget_params(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_usage = shutil._ntuple_diskusage(total=1000, used=900, free=100)
            with mock.patch("avs.preflight.shutil.disk_usage", return_value=fake_usage):
                doc_low = preflight.run_preflight(
                    root, paths=[], strict_git=False, budget_bytes=200
                )
                self.assertTrue(receipt.validate_receipt(doc_low)["ok"])
                self.assertEqual(doc_low["status"], "failed")
                self.assertEqual(doc_low["exit_code"], 1)
                self.assertIn(
                    "disk_budget_insufficient", {f["code"] for f in doc_low["findings"]}
                )

                doc_ok = preflight.run_preflight(
                    root, paths=[], strict_git=False, budget_bytes=100
                )
                self.assertEqual(doc_ok["status"], "ok")

            for bad_budget in (0, -5, True, False, 1.5, "100"):
                doc_bad = preflight.run_preflight(
                    root, paths=[], strict_git=False, budget_bytes=bad_budget  # type: ignore[arg-type]
                )
                self.assertTrue(receipt.validate_receipt(doc_bad)["ok"])
                self.assertEqual(doc_bad["status"], "failed")
                self.assertEqual(doc_bad["error"]["code"], "invalid_budget_bytes")

    def test_strict_git_behavior_on_non_git_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hello.txt").write_text("hi\n", encoding="utf-8")

            strict_doc = preflight.run_preflight(root, strict_git=True)
            self.assertTrue(receipt.validate_receipt(strict_doc)["ok"])
            self.assertEqual(strict_doc["status"], "failed")
            self.assertIn("git_unavailable", {f["code"] for f in strict_doc["findings"]})

            relaxed_with_paths = preflight.run_preflight(
                root, paths=["hello.txt"], strict_git=False
            )
            self.assertEqual(relaxed_with_paths["status"], "ok")

            relaxed_no_paths = preflight.run_preflight(root, strict_git=False)
            self.assertTrue(receipt.validate_receipt(relaxed_no_paths)["ok"])
            self.assertEqual(relaxed_no_paths["status"], "abstain")
            self.assertEqual(relaxed_no_paths["exit_code"], 2)
            self.assertTrue(relaxed_no_paths["warnings"])
            self.assertEqual(
                relaxed_no_paths["metrics"]["warning_count"], len(relaxed_no_paths["warnings"])
            )
            self.assertIn(
                "git_view_skipped", {f["code"] for f in relaxed_no_paths["findings"]}
            )

            # A valid Git repo with --no-strict-git still succeeds when clean.
            git_repo = root / "repo"
            git_repo.mkdir()
            _git_init(git_repo)
            (git_repo / "ok.txt").write_text("clean\n", encoding="utf-8")
            relaxed_git = preflight.run_preflight(git_repo, strict_git=False)
            self.assertTrue(receipt.validate_receipt(relaxed_git)["ok"])
            self.assertEqual(relaxed_git["status"], "ok")
            self.assertEqual(relaxed_git["exit_code"], 0)

    def test_cli_non_git_no_strict_git_fails_closed(self) -> None:
        aws_token = "AK" + "IA" + "0123456789ABCDEF"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            (root / "config.py").write_text(f'AWS_ID = "{aws_token}"\n', encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "avs.preflight",
                    str(root),
                    "--no-strict-git",
                    "--dry-run",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.assertEqual(proc.returncode, 2)
            parsed = receipt.loads_strict_json(proc.stdout)
            self.assertTrue(receipt.validate_receipt(parsed)["ok"])
            self.assertEqual(parsed["status"], "abstain")
            self.assertEqual(parsed["exit_code"], 2)
            self.assertIn("git_view_skipped", {f["code"] for f in parsed["findings"]})
            self.assertNotIn(aws_token, receipt.dumps_receipt(parsed))

    def test_cli_exit_codes_and_dry_run_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ok.txt").write_text("clean\n", encoding="utf-8")
            before = _snapshot_tree(root)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = preflight.main([str(root), "--no-strict-git", "--dry-run", "--json"])
            self.assertEqual(rc, 2)
            parsed_abstain = receipt.loads_strict_json(buf.getvalue())
            self.assertEqual(parsed_abstain["status"], "abstain")
            after = _snapshot_tree(root)
            self.assertEqual(before, after)

            proc_fail = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "avs.preflight",
                    str(root),
                    "--strict-git",
                    "--dry-run",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.assertEqual(proc_fail.returncode, 1)
            parsed = receipt.loads_strict_json(proc_fail.stdout)
            self.assertTrue(receipt.validate_receipt(parsed)["ok"])
            self.assertEqual(parsed["status"], "failed")
            self.assertEqual(_snapshot_tree(root), before)

            proc_bad_budget = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "avs.preflight",
                    str(root),
                    "--no-strict-git",
                    "--budget-bytes",
                    "-10",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.assertEqual(proc_bad_budget.returncode, 1)
            parsed_bad = receipt.loads_strict_json(proc_bad_budget.stdout)
            self.assertEqual(parsed_bad["error"]["code"], "invalid_budget_bytes")

    def test_git_view_rejects_parent_junction_and_escape(self) -> None:
        aws_token = "AK" + "IA" + "0123456789ABCDEF"
        git_bin = shutil.which("git")
        if not git_bin:
            raise unittest.SkipTest("git not available on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text(f'AWS_ID = "{aws_token}"\n', encoding="utf-8")

            repo = base / "repo"
            repo.mkdir()
            _git_init(repo)
            sub = repo / "sub"
            sub.mkdir()
            (sub / "secret.txt").write_text("clean tracked text\n", encoding="utf-8")
            subprocess.run(
                [git_bin, "add", "sub/secret.txt"],
                cwd=str(repo),
                env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            shutil.rmtree(sub)

            linked = False
            if os.name == "nt":
                import _winapi

                try:
                    _winapi.CreateJunction(str(outside), str(sub))
                    linked = True
                except OSError:
                    linked = False
            else:
                try:
                    os.symlink(outside, sub, target_is_directory=True)
                    linked = True
                except OSError:
                    linked = False

            if not linked:
                self.skipTest("Unable to create directory junction or symlink")

            try:
                doc = preflight.run_preflight(repo, strict_git=True)
            finally:
                if os.name == "nt" and sub.exists():
                    os.rmdir(sub)

            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["status"], "failed")
            self.assertEqual(doc["exit_code"], 1)
            codes = {f["code"] for f in doc["findings"]}
            self.assertIn("path_reparse_rejected", codes)
            self.assertNotIn("secret_detected", codes)
            self.assertNotIn(aws_token, receipt.dumps_receipt(doc))

    def test_git_view_rejects_resolved_path_outside_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside.txt"
            outside.write_text("outside data\n", encoding="utf-8")
            repo = base / "repo"
            repo.mkdir()
            _git_init(repo)
            (repo / "sub").mkdir()
            (repo / "sub" / "tracked.txt").write_text("clean\n", encoding="utf-8")
            orig_resolve = Path.resolve

            def fake_resolve(self_path: Path, strict: bool = False) -> Path:
                if self_path.name == "tracked.txt":
                    return outside
                return orig_resolve(self_path, strict=strict)

            with (
                mock.patch("avs.preflight._is_link_or_reparse", return_value=False),
                mock.patch.object(Path, "resolve", fake_resolve),
            ):
                doc = preflight.run_preflight(repo, strict_git=True)

            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["status"], "failed")
            self.assertIn("path_escape", {f["code"] for f in doc["findings"]})

    def test_unsafe_paths_in_manifest_and_git_candidates_produce_valid_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git_init(root)

            doc_dotdot = preflight.run_preflight(
                root, paths=[], strict_git=False, provenance_manifest=".."
            )
            self.assertTrue(receipt.validate_receipt(doc_dotdot)["ok"])
            self.assertEqual(doc_dotdot["status"], "failed")
            self.assertTrue(all(f.get("path") != ".." for f in doc_dotdot["findings"]))

            with mock.patch(
                "avs.preflight._list_git_candidates",
                return_value=(["bad:file.mp4", "bad:dir/.env"], [], None),
            ):
                doc_bad = preflight.run_preflight(root, strict_git=True)
            self.assertTrue(receipt.validate_receipt(doc_bad)["ok"])
            self.assertEqual(doc_bad["status"], "failed")
            codes = {f["code"] for f in doc_bad["findings"]}
            self.assertIn("path_unsafe", codes)
            self.assertIn("forbidden_suffix", codes)
            self.assertIn("forbidden_filename", codes)
            for finding in doc_bad["findings"]:
                if "path" in finding:
                    self.assertTrue(receipt.is_safe_relative_path(finding["path"], allow_dot=True))

    def test_provenance_manifest_single_bounded_read_and_non_regular(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            big_manifest = root / "big.json"
            big_manifest.write_text('{"version": 1, "assets": [], "pad": "' + "x" * 128 + '"}', encoding="utf-8")
            with (
                mock.patch.object(preflight, "MAX_MANIFEST_BYTES", 64),
                mock.patch("avs.preflight._sha256_file") as sha_mock,
            ):
                doc = preflight.run_preflight(
                    root, paths=[], strict_git=False, provenance_manifest=big_manifest
                )
            sha_mock.assert_not_called()
            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["status"], "failed")
            self.assertIn("provenance_invalid", {f["code"] for f in doc["findings"]})

            sub_dir = root / "manifest_dir"
            sub_dir.mkdir()
            doc_dir = preflight.run_preflight(
                root, paths=[], strict_git=False, provenance_manifest=sub_dir
            )
            self.assertTrue(receipt.validate_receipt(doc_dir)["ok"])
            self.assertEqual(doc_dir["status"], "failed")
            self.assertIn("provenance_invalid", {f["code"] for f in doc_dir["findings"]})

    def test_oversized_file_warning_recorded_in_findings_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "large.txt").write_text("a" * 64, encoding="utf-8")
            with mock.patch.object(preflight, "MAX_SCAN_BYTES", 16):
                doc = preflight.run_preflight(root, paths=["large.txt"], strict_git=False)
            self.assertTrue(receipt.validate_receipt(doc)["ok"])
            self.assertEqual(doc["status"], "ok")
            self.assertEqual(doc["metrics"]["files_skipped_large"], 1)
            self.assertEqual(len(doc["warnings"]), 1)
            self.assertEqual(doc["metrics"]["warning_count"], 1)
            self.assertTrue(
                any(
                    f["code"] == "secret_scan_skipped_large"
                    and f["severity"] == "warning"
                    and f.get("path") == "large.txt"
                    for f in doc["findings"]
                )
            )

    def test_parse_budget_arg_rejects_non_ascii_digits(self) -> None:
        self.assertEqual(preflight._parse_budget_arg("123"), 123)
        for bad in ("١٢٣", "１２３", "१२३", "²", "-1", "0", "12a", ""):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad!r}"):
                preflight._parse_budget_arg(bad)


if __name__ == "__main__":
    unittest.main()
