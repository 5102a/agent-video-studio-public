#!/usr/bin/env python3
"""Dry-run or apply planned main-branch protection through the GitHub API.

Default mode is a network-free dry-run. Applying requires both --apply and
--yes and owner authorization; this remediation does NOT execute --apply.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

DEFAULT_REPO = "5102a/agent-video-studio"
DEFAULT_CHECKS = [
    "Check video / render (3.11)",
    "Check video / render (3.12)",
    "Security / secret-scan",
    "Security / dependency-audit",
    "Security / sbom",
]


def payload(checks: list[str], approvals: int, enforce_admins: bool) -> dict:
    return {
        "required_status_checks": {"strict": True, "contexts": checks},
        "enforce_admins": enforce_admins,
        "required_pull_request_reviews": {
            "dismiss_stale_reviews": True,
            "require_code_owner_reviews": False,
            "required_approving_review_count": approvals,
            "require_last_push_approval": False,
        },
        "restrictions": None,
        "required_linear_history": False,
        "allow_force_pushes": False,
        "allow_deletions": False,
        "block_creations": False,
        "required_conversation_resolution": True,
        "lock_branch": False,
        "allow_fork_syncing": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--branch", default="main")
    parser.add_argument("--required-checks", nargs="+", default=DEFAULT_CHECKS)
    parser.add_argument("--approvals", type=int, default=0)
    parser.add_argument("--enforce-admins", action="store_true")
    parser.add_argument("--apply", action="store_true",
                        help="perform the PUT via gh api (requires --yes)")
    parser.add_argument("--yes", action="store_true",
                        help="confirm explicit owner authorization for --apply")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        print(json.dumps({"ok": False, "error": "invalid --repo"}))
        return 2
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", args.branch):
        print(json.dumps({"ok": False, "error": "invalid --branch"}))
        return 2
    if not 0 <= args.approvals <= 10:
        print(json.dumps({"ok": False, "error": "approvals must be 0..10"}))
        return 2
    body = payload(args.required_checks, args.approvals, args.enforce_admins)
    endpoint = f"repos/{args.repo}/branches/{args.branch}/protection"
    plan = {
        "schema_version": "avs.branch_protection_plan.v1",
        "mode": "apply" if args.apply else "dry-run",
        "executed": False,
        "method": "PUT",
        "endpoint": endpoint,
        "payload": body,
        "guard": "Requires --apply --yes and owner authorization; enable and verify workflows first.",
    }
    if not args.apply:
        print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if not args.yes:
        print(json.dumps({"ok": False, "error": "--apply requires --yes and owner authorization"}))
        return 2
    command = ["gh", "api", "--method", "PUT", endpoint, "--input", "-"]
    try:
        result = subprocess.run(
            command,
            input=json.dumps(body),
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except FileNotFoundError:
        print(json.dumps({"ok": False, "error": "gh CLI not available"}))
        return 1
    except subprocess.TimeoutExpired:
        print(json.dumps({"ok": False, "error": "gh api timed out"}))
        return 1
    plan["executed"] = True
    plan["returncode"] = result.returncode
    plan["stdout_tail"] = result.stdout[-2000:]
    plan["stderr_tail"] = result.stderr[-2000:]
    plan["ok"] = result.returncode == 0
    print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
