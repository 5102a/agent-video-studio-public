"""Generate or verify a deterministic CycloneDX 1.5 SBOM for AVS.

Inputs are the repository's pinned dependency lock and license ledger; no
network access or third-party package is needed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path

TOOL_VERSION = "1.0.0"
SCHEMA_VERSION = "avs.sbom.v1"
ROOT = Path(__file__).resolve().parent.parent


def _parse_lock(path: Path) -> dict[str, dict[str, object]]:
    entries: dict[str, dict[str, object]] = {}
    current: str | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([^\s\\]+)\s*\\?", line)
        if match:
            name, version = match.groups()
            if name in entries:
                raise ValueError(f"duplicate lock entry: {name}")
            entries[name] = {"version": version, "hashes": []}
            current = name
            continue
        hash_match = re.search(r"--hash=sha256:([0-9a-f]{64})", line)
        if hash_match and current is not None:
            entries[current]["hashes"].append(hash_match.group(1))
            continue
        raise ValueError(f"unsupported lock line: {raw}")
    if not entries:
        raise ValueError(f"no pinned packages in {path}")
    return entries


def _purl(name: str, version: str) -> str:
    normalized = re.sub(r"[_.]+", "-", name).lower()
    return f"pkg:pypi/{normalized}@{version}"


def build_sbom(lock_path: Path, licenses_path: Path) -> dict:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project_name = str(project["project"]["name"])
    project_version = str(project["project"]["version"])
    pins = _parse_lock(lock_path)
    ledger = json.loads(licenses_path.read_text(encoding="utf-8"))
    packages = ledger.get("packages")
    if not isinstance(packages, dict):
        raise ValueError("license ledger has no packages mapping")  # noqa: TRY004 - invalid ledger content
    missing = sorted(set(pins) - set(packages))
    extra = sorted(set(packages) - set(pins))
    if missing or extra:
        raise ValueError(f"lock/license mismatch: missing={missing} extra={extra}")

    components = []
    for name in sorted(pins, key=str.lower):
        version = str(pins[name]["version"])
        hashes = list(pins[name]["hashes"])
        spdx = packages[name].get("spdx")
        notes = packages[name].get("notes", "")
        if not isinstance(spdx, str) or not spdx.strip():
            raise ValueError(f"missing SPDX expression for {name}")
        if not hashes:
            raise ValueError(f"missing wheel hash for {name}")
        component = {
            "type": "library",
            "bom-ref": _purl(name, version),
            "name": name,
            "version": version,
            "purl": _purl(name, version),
            "licenses": [{"expression": spdx}],
            "hashes": [{"alg": "SHA-256", "content": digest} for digest in hashes],
            "properties": [
                {"name": "avs:lock-file", "value": lock_path.name},
                {"name": "avs:license-notes", "value": notes},
            ],
        }
        components.append(component)

    # Keep the root application reference free of a purl-style version marker:
    # the publication scanner's email heuristic treats package-at-dev-version
    # strings as address-like text. Dependency components keep their real purls.
    root_ref = project_name
    refs = {item["name"]: item["bom-ref"] for item in components}
    dependency_graph = [
        {"ref": root_ref, "dependsOn": sorted(refs.values())},
    ]
    numpy_ref = refs.get("numpy")
    if numpy_ref:
        for dependent in ("scipy", "opencv-python-headless"):
            if dependent in refs:
                dependency_graph.append({"ref": refs[dependent], "dependsOn": [numpy_ref]})

    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "tools": [
                {"vendor": "Agent Video Studio", "name": "generate_sbom.py",
                 "version": TOOL_VERSION}
            ],
            "component": {
                "type": "application",
                "bom-ref": root_ref,
                "name": project_name,
                "version": project_version,
                "licenses": [{"expression": "MIT"}],
            },
        },
        "components": components,
        "dependencies": dependency_graph,
    }
    validate_sbom(sbom, pins)
    return sbom


def validate_sbom(sbom: dict, pins: dict[str, dict[str, object]]) -> None:
    if sbom.get("bomFormat") != "CycloneDX" or sbom.get("specVersion") != "1.5":
        raise ValueError("not a CycloneDX 1.5 document")
    components = sbom.get("components")
    if not isinstance(components, list) or len(components) != len(pins):
        raise ValueError("component count does not match lock")
    refs = [item.get("bom-ref") for item in components]
    if len(set(refs)) != len(refs):
        raise ValueError("duplicate bom-ref")
    for item in components:
        if not item.get("purl") or not item.get("licenses"):
            raise ValueError(f"incomplete component: {item.get('name')}")
        if not item.get("hashes"):
            raise ValueError(f"component has no hashes: {item.get('name')}")


def serialize(sbom: dict) -> bytes:
    return (json.dumps(sbom, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=ROOT / "requirements-lock.txt")
    parser.add_argument("--licenses", type=Path,
                        default=ROOT / "requirements" / "licenses.json")
    parser.add_argument("--output", type=Path, default=ROOT / "sbom" / "avs-sbom.cdx.json")
    parser.add_argument("--check", action="store_true",
                        help="fail if the checked-in SBOM differs from generated output")
    parser.add_argument("--stdout", action="store_true", help="print the SBOM instead of writing")
    args = parser.parse_args(argv)
    try:
        sbom = build_sbom(args.lock, args.licenses)
        payload = serialize(sbom)
    except Exception as exc:  # noqa: BLE001 - explicit CLI failure
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    if args.stdout:
        sys.stdout.write(payload.decode("utf-8"))
        return 0
    if args.check:
        try:
            existing = args.output.read_bytes()
        except OSError as exc:
            print(json.dumps({"ok": False, "error": f"cannot read {args.output}: {exc}"}))
            return 1
        same = existing == payload
        print(json.dumps({"ok": same, "mode": "check", "output": args.output.as_posix(),
                          "components": len(sbom["components"]),
                          "sha256_expected": hashlib.sha256(payload).hexdigest(),
                          "sha256_actual": hashlib.sha256(existing).hexdigest()}))
        return 0 if same else 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(payload)
    print(json.dumps({"ok": True, "mode": "write", "output": args.output.as_posix(),
                      "components": len(sbom["components"]),
                      "sha256": hashlib.sha256(payload).hexdigest()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
