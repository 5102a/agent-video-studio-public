# Public publication snapshot, readback and rollback runbook

Status (2026-12-20): repository remains private. **No visibility change,
publication, tag, push, release upload or platform mutation was executed in
this remediation.** This runbook is prepared for the owner to execute after
explicit authorization and legal/platform sign-off. Related docs:
[branch protection](branch-protection.md), [release](release.md),
[security hardening](security-hardening.md), [governance](governance.md).

## 1. Pre-publication read-only snapshot

Use [tools/github_publication_snapshot.py](../tools/github_publication_snapshot.py)
to capture the exact settings before any change. The script is read-only
(GET requests via `gh api`) and never changes visibility or settings.

```sh
# Offline plan only (default, no network):
python -X utf8 -B tools/github_publication_snapshot.py --repo 5102a/agent-video-studio

# Read-only snapshot after authorization, writing outside the repository:
python -X utf8 -B tools/github_publication_snapshot.py --repo 5102a/agent-video-studio --execute --out "<outside-repo>/publication/pre-snapshot.json"
```

Snapshot fields to verify and record:

- Repository: `visibility`, `private`, `default_branch`, `permissions`,
  `allow_auto_merge`, `delete_branch_on_merge`, `security_and_analysis`
  (PVR, secret scanning, push protection if exposed).
- Branches and rules: `/branches/main`, `/branches/main/protection`,
  `/rulesets` (note 403/404 as platform-pending, never invent state).
- Actions: `/actions/permissions`, `/actions/permissions/workflow`
  (default token permissions, selected-actions allowlist,
  `sha_pinning_required` where returned).
- Secrets and environments: `/actions/secrets` (names/status only; the API
  does not reveal values), `/environments` (protection reviewers, secrets).
- Collaborators and access: `/collaborators` (permissions), outside
  collaborators list.
- Releases/tags/artifacts: `/releases`, `/tags`; confirm no unintended tags,
  releases, packages or artifacts. GitHub Packages visibility/permissions may
  require owner UI inspection (REST API is account/org scoped); record it as
  a manual check rather than guessing.
- Repository files at the reviewed commit: hash of the clean candidate
  (`manifest.json`, tree SHA-256) and scan summary from the remediation
  evidence; confirm 0 blockers/secret findings.

Store snapshots outside the repo with `generated_at_utc`, commit SHA, tool
version and SHA-256 of the snapshot file. Do not print or paste otherwise
hidden values; secret values are not available via these endpoints anyway.

## 2. Publication sequence (maintainer-authorized, after sign-off)

Preconditions: branch protection/Actions/PVR/secret-scanning plan reviewed;
clean candidate verified; legal/FFmpeg sign-off recorded; backup reviewer or
explicit single-maintainer risk acceptance recorded; rollback owner available.

1. Capture pre-snapshot and record SHA-256.
2. Publish the reviewed clean candidate (not the historical development
   history); see the E2/E3 publication plan and maintainer sign-off.
3. Immediately apply/readback platform settings per
   [branch protection plan](branch-protection.md): Actions least privilege +
   SHA pinning, protected `release` environment, PVR, secret scanning/push
   protection/CodeQL where available, required checks after they are green.
4. Run the post-publication readback windows and record JSON outside the repo.

## 3. Post-publication readback time windows

| Window | Read-only checks |
| --- | --- |
| T+0 to T+15 min | Re-run snapshot (`--execute --out post-0.json`); verify visibility public, default branch, workflow triggers/runs, alerts, PVR/secret scanning status, no unexpected forks/issues/PRs/releases |
| T+1 h | Repeat snapshot; inspect Actions runs/logs for failures or abuse, secret scanning alerts, dependency graph/Dependabot, issues/PR queue |
| T+24 h | Repeat snapshot; review security advisories/alerts, usage/billing alerts, branch protection readback, package/release list, and decide keep-public vs rollback |

Compare snapshots by diffing JSON outside the repo; record findings and
deviations. Readback is read-only except if rollback is triggered.

## 4. Rollback plan and rehearsal

Trigger rollback or freeze immediately if: a credential/private datum is
exposed, unexpected history/content is published, abusive Actions/PR/issue
traffic appears, a license/rights complaint is raised, or a critical
platform misconfiguration is found.

1. **Stop exposure (owner authorization):** set repository back to private
   using the GitHub UI or owner-authenticated API
   (`gh api --method PATCH repos/5102a/agent-video-studio -f private=true`),
   then read back `visibility=private` with the snapshot script.
2. Disable Actions if abuse is suspected (`gh api --method PUT
   repos/5102a/agent-video-studio/actions/permissions -f enabled=false`) and
   disable any release workflow; remove unexpected releases/tags/packages
   only after preserving evidence.
3. Rotate/revoke any credential that may have been exposed (follow
   [SECURITY.md](../SECURITY.md)); revoke first, then replace.
4. Preserve external evidence: snapshots, timestamps, workflow logs,
   alert IDs, operator decisions. Open a private security advisory/incident
   record; do not paste secrets.
5. Restore only after root cause is fixed, clean snapshot rescanned, and
   owner signs off; repeat pre-publication checks before another attempt.

Rehearsal requirement before first publication: confirm the owner account can
perform the visibility PATCH and has a tested restore path in a staging
repository (or documented owner-only procedure if staging is unavailable),
record the rehearsal result, and keep the rollback command/owner on call.
This rehearsal is **PENDING-USER / not executed** in this remediation.
