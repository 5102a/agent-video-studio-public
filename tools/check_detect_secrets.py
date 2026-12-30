#!/usr/bin/env python3
"""Fail-closed gate over detect-secrets JSON using a reviewed allowlist.

The allowlist stores only detect-secrets' SHA-1 hashed_secret values (never
plaintext secrets) plus a short reason. Any finding not explicitly allowlisted
fails with exit code 1.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def evaluate(scan: dict, allowlist: dict) -> dict:
    results = scan.get("results")
    if not isinstance(results, dict):
        raise TypeError("scan JSON has no results object")
    entries = allowlist.get("entries")
    if not isinstance(entries, list):
        raise TypeError("allowlist JSON has no entries list")
    allowed = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("hashed_secret"), str):
            raise TypeError("allowlist entry missing hashed_secret")
        if not entry.get("reason"):
            raise ValueError("allowlist entry missing reason")
        allowed.add(entry["hashed_secret"].lower())
    unknown = []
    allowed_hits = 0
    for path, items in sorted(results.items()):
        if not isinstance(items, list):
            raise TypeError(f"results for {path} are not a list")
        for item in items:
            hashed = str(item.get("hashed_secret", "")).lower()
            if hashed and hashed in allowed:
                allowed_hits += 1
                continue
            unknown.append({
                "path": path,
                "type": item.get("type"),
                "line_number": item.get("line_number"),
                "hashed_secret": hashed,
            })
    return {
        "ok": not unknown,
        "result_files": len(results),
        "allowed_findings": allowed_hits,
        "unauthorized_findings": unknown,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scan_json", type=Path)
    parser.add_argument("allowlist_json", type=Path)
    args = parser.parse_args(argv)
    try:
        scan = json.loads(args.scan_json.read_text(encoding="utf-8"))
        allowlist = json.loads(args.allowlist_json.read_text(encoding="utf-8"))
        report = evaluate(scan, allowlist)
    except Exception as exc:  # noqa: BLE001 - explicit CLI failure
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
