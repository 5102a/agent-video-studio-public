# Security hardening and risk record

This file records repository-implemented security controls, scan evidence and
explicitly accepted or pending risks. It is updated with evidence, not
aspirations. Related documents: [SECURITY.md](../SECURITY.md),
[dependencies](dependencies.md), [release plan](release.md),
[branch protection plan](branch-protection.md) and
[publication checklist](publication-checklist.md).

## Controls implemented in the repository

| Control | Implementation | Evidence / status |
| --- | --- | --- |
| Secret scanning | `.github/workflows/security.yml` exports the committed tree with `git archive HEAD` and runs gitleaks 8.30.1 with `.gitleaks.toml` path allowlist limited to the hash-only allowlist file (SHA-256 pinned download), trufflehog 3.100.2 (SHA-256 pinned download) and detect-secrets 1.5.0 with a reviewed allowlist for known test-fixture false positives; the generated SBOM and hash-only allowlist file are excluded from detect-secrets input | Workflow definition committed; local scanner runs recorded in external evidence; GitHub Actions execution NOT-VERIFIED |
| Dependency vulnerability audit | `pip-audit` job against `requirements-lock.txt` | Local run 2026-12-20: initial Pillow 12.3.0 pin flagged 42 advisories, updated to 13.0.0, re-run exit 0; see [dependencies](dependencies.md) |
| SBOM | CycloneDX 1.5 JSON generated and verified by `tools/generate_sbom.py`; SBOM job in `security.yml` | `sbom/avs-sbom.cdx.json` checked by script; details in [dependencies](dependencies.md) |
| Least privilege and pinned Actions | Workflows set `permissions: contents: read`; actions pinned to full commit SHAs; checkout uses `persist-credentials: false`; `release.yml` only adds `id-token`/`attestations` write for manual provenance | Reviewed statically; `sha_pinning_required` platform setting pending |
| Dependency updates | `.github/dependabot.yml` for pip and github-actions on a weekly schedule | File committed; platform activation pending |
| Ownership | `.github/CODEOWNERS` lists `@5102a` for all paths and security/CI paths | File committed; branch protection/CODEOWNERS enforcement platform-pending |
| Credential hygiene | `.gitignore` covers `.env`, keys/certificates, model weights, SQLite/DB files; [SECURITY.md](../SECURITY.md) defines rotation policy | Committed; no repository-declared secrets as of 2026-12-20 |
| Release asset guard | `tools/release_manifest.py` rejects non-allowlisted files and forbidden extensions; verifies SHA256SUMS | Script self-tested with synthetic allow/deny cases; evidence external |

## Known findings and judgment record (2026-12-20)

| Item | Finding | Judgment / action | Owner / state |
| --- | --- | --- | --- |
| E2/E4F5 candidate scans | Historical scans of the frozen candidate reported 0 blocker findings; detect-secrets produced false positives from synthetic hashes/keyword fixtures | Review-only false positives are tracked by hashed-secret allowlist in `security/detect-secrets-allowlist.json`; do not add real credentials. Re-scan of the remediation candidate is recorded in the repository-external evidence for this run | Maintainer `5102a`; recorded evidence |
| Dependency audit | Pillow 12.3.0 had 42 advisories (fixed in 13.0.0) | Upgraded pin to Pillow 13.0.0; re-audit clean on 2026-12-20 | Remediated in lock/SBOM |
| detect-secrets / trufflehog / gitleaks on repo | Test fixtures intentionally contain fake tokens/hashes and privacy-detector regexes mention `acp` as a generic private-content term | Scanner findings must be zero blockers; false positives allowlisted with reason or excluded by tool config, never by committing a real secret. Local scan results are in external evidence | Review each new alert before allowlisting |
| FFmpeg license/build | Local FFmpeg 9.0 GPL build configured with `--enable-gpl --enable-version3`; not bundled | Not a code vulnerability. Distribution must not ship this GPL binary under MIT; user installs trusted FFmpeg. License/legal sign-off PENDING-USER | Maintainer/legal |
| Dependency license obligations | Wheels ship third-party notices (OpenBLAS, GCC runtime exception, OpenCV third-party licenses) | Preserve wheel notices and third-party texts on redistribution; formal legal sign-off not claimed, PENDING-USER | Maintainer/legal |
| Historical git history | Pre-freeze development history is not intended for direct public publication | Publish only the reviewed clean candidate tree; history rewrite/publication decision requires separate authorization and evidence (E2/E3 plan), not executed here | PENDING-USER / platform pending |
| Platform security controls | GitHub private Free repository: branch protection/rulesets, PVR enabling, secret scanning push protection, CodeQL, packages policy and Actions SHA-pinning enforcement could not be verified/applied | Listed as platform-pending; owner must enable and read back after authorization/publication. Do not claim active | platform-pending |
| Single maintainer | Primary and backup security maintainer are the same identifier `5102a` | Continuity risk documented; granting a second maintainer is PENDING-USER | PENDING-USER |

`detect-secrets` raw scanner output and the reviewed gate are distinct
counts. The raw candidate scan can report 24 results (4 SBOM hashes, 12
results from the hash-only allowlist file itself, and 8 allowlisted
test-fixture hits); the explicit `tools/check_detect_secrets.py` gate excludes
the generated SBOM and hash-only allowlist from input and reports
`allowed_findings: 8`, `unauthorized_findings: []`, exit 0. The raw
`result_count` is not an unresolved-finding count.

## Reporting and response

Vulnerability reports follow [SECURITY.md](../SECURITY.md). Triage privately
via GitHub Security Advisories; confirm platform PVR availability before
relying on it (currently platform-pending on the private repository). Keep
credentials out of issues, logs and commits; rotate immediately if exposure
is suspected per the policy in `SECURITY.md`.

## Residual risks and limitations

- Local workflows are defined but have not run on GitHub Actions from this
  remediation; workflow YAML is not a substitute for observed CI execution.
  Local equivalents were executed and recorded in the external evidence
  directory.
- `pip-audit` and scanner results are point-in-time; re-run before release.
- The local workbench has no remote authentication; never expose it beyond
  loopback.
- Python 3.11 extras (`dusk`) and other platforms are NOT-VERIFIED; see
  [support matrix](support-matrix.md).
