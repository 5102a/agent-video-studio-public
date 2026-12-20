# Security

Security reports are handled for the current `main` branch. There are no
supported release branches yet. Do not disclose exploitable details,
credentials, personal media or private logs in public issues.

## Reporting a vulnerability

Use this repository's GitHub Security Advisories private vulnerability
reporting form (Security → Report a vulnerability). Include the affected
revision, operating system, Python and FFmpeg versions, impact and a minimal
synthetic reproduction. If private reporting is unavailable, open a minimal
GitHub Issue asking for a private contact channel without disclosing the
vulnerability details.

## Security maintainers

- Primary security maintainer: repository owner `5102a`.
- Backup security maintainer: repository owner `5102a` (continuity role).
  Until a second maintainer is granted repository access, the same maintainer
  identifier covers primary and backup duties. This single-maintainer
  continuity risk is tracked as PENDING-USER.
- No personal contact details are published. Use GitHub Security Advisories,
  or the minimal issue fallback described above, for reports.

## Credentials and token rotation

- The current framework needs no repository secrets or long-lived deploy
  tokens. Never commit credentials, tokens, `.env` files, private keys or
  certificates; `.gitignore` covers common key, certificate, database and
  model-weight extensions.
- If a release or automation secret becomes necessary, prefer GitHub Actions
  OIDC / short-lived tokens or a fine-grained GitHub App token with the
  minimum repository permission. Store it only in GitHub Actions
  environments/secrets for a protected job, never in source, logs, examples
  or issue reports. Access stays limited to maintainer `5102a` while the
  repository has one owner.
- Rotate every active credential at least every 90 days, immediately after a
  suspected exposure, on maintainer/account changes, or after a security
  advisory. Revoke the old credential before enabling the replacement where
  possible, and record the rotation date and owner in a private maintainer
  log outside this public repository.
- Repository-managed secret inventory: no secrets are declared in repository
  files as of 2026-12-20. Platform-side secret names and protection settings
  are captured only by the read-only publication snapshot after owner
  authorization; see [docs/publication-checklist.md](docs/publication-checklist.md).
  Do not fabricate platform state while it is unverified.

## Known vulnerability and risk record

Secret-scan findings, dependency audit results, false-positive judgments,
platform-pending controls and license risk entries are recorded in
[docs/security-hardening.md](docs/security-hardening.md). Platform-only
controls (for example private vulnerability reporting, secret push
protection, branch protection or rulesets on a private Free repository) are
listed there as platform-pending and are not claimed as active until the
owner applies and reads them back.

## Scope and safe use

AVS is local tooling, not a sandbox. Generated Python runs with your local
permissions. Review generated source before execution, use trusted
FFmpeg/ffprobe installations and work in a directory without secrets. Do not
process untrusted media with write access to sensitive files.

The local studio service is intended for a trusted single user and local
access only. It has no remote authentication or multi-tenant isolation; do
not expose it to an untrusted network.
