#!/usr/bin/env python3
"""Read-only snapshot of GitHub repository settings before/after publication.

Default mode is an offline dry-run listing the GET endpoints. --execute calls
`gh api` with GET only and writes the snapshot JSON outside the repository.
This tool never changes visibility, protections, secrets or workflows.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

TOOL_VERSION = "1.0.0"
MANUAL_CHECKS = [
    "GitHub Packages visibility and permissions (account/org scoped; inspect owner UI)",
    "Private vulnerability reporting status and contact policy",
    "Secret scanning / push protection / CodeQL availability on the current plan",
    "Actions sha_pinning_required repository/org policy",
    "Release environment reviewers and deployment branches",
]


def endpoints(repo: str, owner: str) -> list[tuple[str, str]]:
    return [
        ("repository", f"repos/{repo}"),
        ("branch_main", f"repos/{repo}/branches/main"),
        ("branch_protection", f"repos/{repo}/branches/main/protection"),
        ("rulesets", f"repos/{repo}/rulesets"),
        ("actions_permissions", f"repos/{repo}/actions/permissions"),
        ("actions_workflow_permissions", f"repos/{repo}/actions/permissions/workflow"),
        ("actions_secrets", f"repos/{repo}/actions/secrets"),
        ("environments", f"repos/{repo}/environments"),
        ("collaborators", f"repos/{repo}/collaborators"),
        ("releases", f"repos/{repo}/releases"),
        ("tags", f"repos/{repo}/tags"),
        ("owner_packages", f"users/{owner}/packages?package_type=container"),
    ]


def snapshot(repo: str, execute: bool, timeout: int) -> dict:
    owner = repo.split("/", 1)[0]
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    data: dict[str, object] = {
        "schema_version": "avs.publication_snapshot.v1",
        "tool": {"name": "github_publication_snapshot.py", "version": TOOL_VERSION},
        "mode": "execute" if execute else "dry-run",
        "executed_network_requests": False,
        "generated_at_utc": now,
        "repo": repo,
        "manual_checks": MANUAL_CHECKS,
        "settings": {},
    }
    settings: dict[str, object] = {}
    for label, path in endpoints(repo, owner):
        if not execute:
            settings[label] = {"method": "GET", "endpoint": path, "status": "planned"}
            continue
        try:
            result = subprocess.run(
                ["gh", "api", path],
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if result.returncode == 0:
                try:
                    parsed = json.loads(result.stdout)
                except json.JSONDecodeError:
                    parsed = None
                settings[label] = {"method": "GET", "endpoint": path, "status": 200,
                                   "data": parsed}
            else:
                settings[label] = {
                    "method": "GET", "endpoint": path,
                    "status": "error", "returncode": result.returncode,
                    "error": (result.stderr or result.stdout).strip()[:500],
                }
        except FileNotFoundError:
            settings[label] = {"method": "GET", "endpoint": path, "status": "error",
                               "error": "gh CLI not available"}
        except subprocess.TimeoutExpired:
            settings[label] = {"method": "GET", "endpoint": path, "status": "error",
                               "error": "request timed out"}
    data["settings"] = settings
    data["executed_network_requests"] = bool(execute)
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="5102a/agent-video-studio")
    parser.add_argument("--execute", action="store_true",
                        help="perform read-only GET requests with gh api")
    parser.add_argument("--out", type=Path, default=None,
                        help="write snapshot JSON to a path outside the repository")
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args(argv)
    if "/" not in args.repo or args.repo.count("/") != 1:
        print(json.dumps({"ok": False, "error": "invalid --repo"}))
        return 2
    if args.out is not None and args.execute:
        resolved = args.out.resolve()
        cwd = Path.cwd().resolve()
        if resolved.is_relative_to(cwd):
            print(json.dumps({"ok": False,
                              "error": "--out must be outside the current repository"}))
            return 2
    result = snapshot(args.repo, args.execute, args.timeout)
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(json.dumps({"ok": True, "mode": result["mode"], "out": args.out.as_posix(),
                          "executed_network_requests": result["executed_network_requests"]}))
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
