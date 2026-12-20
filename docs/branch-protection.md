# Branch protection and repository settings plan

Current state (2026-12-20): repository `5102a/agent-video-studio` is private
on GitHub Free plan. Earlier read-only API probes returned `403`/not available
for protected-branch/ruleset features, and no platform setting has been
changed in this remediation. **Owner authorization is required before any
platform change or going public.** This document is the plan; the script
below is not executed here.

## Target settings for `main`

| Setting | Target | Notes |
| --- | --- | --- |
| Require pull request before merging | On | Single maintainer may merge own PR; required approvals set to `0` while only one maintainer exists |
| Required status checks | On, strict (branch must be up to date) | Candidates after workflows are verified: `Check video / render (3.11)`, `Check video / render (3.12)`, `Security / secret-scan`, `Security / dependency-audit`, `Security / sbom` |
| Dismiss stale reviews | On | Re-review after new commits |
| Require conversation resolution | On | No unresolved review threads |
| Force pushes / deletions | Off | Protect history |
| Admin enforcement | Off initially | Avoid self-lockout before workflows are verified; turn on after readback if team/automation allows |
| CODEOWNERS | `.github/CODEOWNERS` with `* @5102a` | Enforcement requires platform plan/settings support |
| Actions permissions | Allow select actions; require SHA pinning (`sha_pinning_required`); default workflow token read-only | Platform-side setting, pending |
| Security features | Private vulnerability reporting, secret scanning, push protection, CodeQL where available | Platform-side, pending; see [publication checklist](publication-checklist.md) |
| Environments / secrets | Protected `release` environment for release workflow; no repository secrets currently required | Platform-side, pending |

Status names are the workflow job/matrix names defined by `.github/workflows/check.yml`
and `.github/workflows/security.yml`; confirm the exact names in a real run
before requiring them. If a required check never runs (for example Actions
disabled or workflow not on default branch), merges can be blocked — staged
rollout below prevents that.

## Staged rollout (after owner authorization)

1. Ensure the workflows are enabled on the default branch and run green on a
   throwaway PR; record the check names and run URLs.
2. Apply branch protection with either the GitHub UI or:

   ```sh
   python -X utf8 -B tools/apply_branch_protection.py --repo 5102a/agent-video-studio --branch main
   # The first command is a dry-run (no network). After review and explicit approval:
   # python -X utf8 -B tools/apply_branch_protection.py --repo 5102a/agent-video-studio --branch main --apply --yes
   ```

3. Read back settings with read-only API calls (or `tools/github_publication_snapshot.py --execute`)
   and save the JSON outside the repository. Confirm required checks, approval
   count, no force pushes/deletions and Actions SHA-pinning policy.
4. Only after readback, record the effective settings and date in the
   external evidence/report. Do not claim platform enforcement from this
   repository file alone.

## Platform-pending items (private Free repository)

- Classic branch protection / rulesets API (returned `403`/unavailable in
  earlier probes); may require making the repository public, a plan change or
  owner UI action.
- Private vulnerability reporting (PVR) enable/readback.
- Secret scanning and push protection, CodeQL (availability depends on repo
  visibility/plan).
- GitHub Actions `sha_pinning_required` repository/org setting and package
  visibility/permissions.
- Required reviewer on protected environments (needs a second reviewer or
  owner policy).
- A second maintainer/backup reviewer (continuity gap, PENDING-USER).

These are tracked as **platform-pending** in the remediation report; they are
not blockers to the repository-file remediation but must be applied and read
back by the owner before/at publication. See
[publication checklist](publication-checklist.md) for the read-only snapshot
and rollback plan, and [security hardening](security-hardening.md) for the
risk record.
