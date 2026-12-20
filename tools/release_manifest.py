#!/usr/bin/env python3
"""Validate release asset scope and write/verify SHA256SUMS and a manifest.

This tool never tags, signs, uploads or publishes anything. It rejects files
outside the documented release allowlist so media, weights, binaries, private
content or credentials cannot enter a release directory unnoticed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

TOOL_VERSION = "1.0.0"
ALLOWED_NAMES = {
    "LICENSE",
    "NOTICE.md",
    "THIRD_PARTY_NOTICES.md",
    "avs-sbom.cdx.json",
}
DIST_NAME = re.compile(
    r"^agent_video_studio-[A-Za-z0-9.+_-]+(?:\.tar\.gz|\.whl)$"
)
ATTESTATION_NAME = re.compile(r"^[A-Za-z0-9.+_-]+\.intoto\.jsonl$")
GENERATED_NAMES = {"SHA256SUMS", "release-manifest.json"}
FORBIDDEN_SUFFIXES = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".msi", ".dmg", ".appimage",
    ".mp4", ".mov", ".mkv", ".webm", ".wav", ".mp3", ".flac", ".aac", ".ogg",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ttf", ".otf", ".woff", ".woff2",
    ".onnx", ".pt", ".pth", ".gguf", ".safetensors", ".ckpt", ".sqlite", ".db",
    ".pem", ".key", ".p12", ".pfx", ".env",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_name(name: str) -> str | None:
    if name in GENERATED_NAMES:
        return None
    if Path(name).name != name or name.startswith("."):
        return "path separators or hidden names are not allowed"
    suffix = Path(name).suffix.lower()
    if suffix in FORBIDDEN_SUFFIXES:
        return f"forbidden extension {suffix}"
    if name in ALLOWED_NAMES or DIST_NAME.fullmatch(name) or ATTESTATION_NAME.fullmatch(name):
        return None
    return "not in the release asset allowlist"


def _collect(asset_dir: Path) -> tuple[list[Path], list[dict[str, str]]]:
    if not asset_dir.is_dir():
        raise ValueError(f"asset directory does not exist: {asset_dir}")
    assets: list[Path] = []
    rejected: list[dict[str, str]] = []
    for path in sorted(asset_dir.iterdir(), key=lambda p: p.name):
        if not path.is_file():
            rejected.append({"name": path.name, "reason": "not a regular file"})
            continue
        if path.name in GENERATED_NAMES:
            continue
        problem = _check_name(path.name)
        if problem:
            rejected.append({"name": path.name, "reason": problem})
        else:
            assets.append(path)
    if not assets:
        raise ValueError("no release assets found")
    if rejected:
        detail = "; ".join(f"{item['name']} ({item['reason']})" for item in rejected)
        raise ValueError(f"release scope rejected: {detail}")
    return assets, rejected


def make_manifest(asset_dir: Path, out_dir: Path | None) -> dict:
    assets, _ = _collect(asset_dir)
    target = out_dir or asset_dir
    target.mkdir(parents=True, exist_ok=True)
    rows = []
    lines = []
    for path in assets:
        digest = _sha256(path)
        rows.append({"name": path.name, "size": path.stat().st_size, "sha256": digest})
        lines.append(f"{digest}  {path.name}")
    sums = target / "SHA256SUMS"
    manifest_path = target / "release-manifest.json"
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    manifest = {
        "schema_version": "avs.release_manifest.v1",
        "tool": {"name": "release_manifest.py", "version": TOOL_VERSION},
        "asset_directory": asset_dir.name,
        "scope": "allowlisted release assets only; no binaries, media, fonts, weights, credentials or private data",
        "files": rows,
        "checksums_file": "SHA256SUMS",
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)
                             + "\n", encoding="utf-8", newline="\n")
    return manifest


def verify(asset_dir: Path, sums_path: Path) -> dict:
    assets, _ = _collect(asset_dir)
    expected_names = {path.name for path in assets}
    listed: list[str] = []
    checks: list[dict[str, object]] = []
    for raw in sums_path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", raw)
        if not match:
            raise ValueError(f"malformed SHA256SUMS line: {raw}")
        digest, name = match.groups()
        listed.append(name)
        problem = _check_name(name)
        if problem:
            raise ValueError(f"checksum entry outside release scope: {name} ({problem})")
        path = asset_dir / name
        ok = path.is_file() and _sha256(path) == digest
        checks.append({"name": name, "ok": ok, "sha256": digest})
    if len(listed) != len(set(listed)):
        raise ValueError("duplicate SHA256SUMS entries")
    if set(listed) != expected_names:
        raise ValueError("SHA256SUMS entries do not match the asset directory")
    if not all(item["ok"] for item in checks):
        raise ValueError("checksum mismatch")
    return {"ok": True, "verified": len(checks), "files": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("manifest", help="validate assets and write SHA256SUMS + manifest")
    build.add_argument("asset_dir", type=Path)
    build.add_argument("--out-dir", type=Path, default=None)
    build.add_argument("--json", action="store_true")
    check = sub.add_parser("verify", help="verify an asset directory against SHA256SUMS")
    check.add_argument("asset_dir", type=Path)
    check.add_argument("--sums", type=Path, default=None)
    check.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            result = make_manifest(args.asset_dir, args.out_dir)
            summary = {"ok": True, "mode": "manifest", "files": len(result["files"]),
                       "sums": ((args.out_dir or args.asset_dir) / "SHA256SUMS").as_posix()}
        else:
            sums = args.sums or (args.asset_dir / "SHA256SUMS")
            summary = verify(args.asset_dir, sums)
            summary["mode"] = "verify"
    except Exception as exc:  # noqa: BLE001 - explicit CLI failure
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
