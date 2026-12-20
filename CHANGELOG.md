# Changelog

Notable repository-level changes are recorded here. The project has not
published a stable tagged release yet; interfaces outside the documented v1
project contract may still change.

## Unreleased

- Made the public CI workflows portable on Linux: refreshed
  `requirements-lock.txt` with official PyPI SHA-256 hashes for CPython
  3.11/3.12 win_amd64 and manylinux x86_64 wheels plus source distributions,
  fixed POSIX symlink/absolute-path/argparse-alias and Windows-only WinRT test
  assumptions, and hardened the TruffleHog download with bounded retries and
  fail-closed checksum/size verification.
- Added reproducible dependency pins (`requirements-lock.txt`), a CycloneDX
  1.5 SBOM with generator/check script, license ledger, FFmpeg assumptions and
  vulnerability-audit records; upgraded the audited Pillow pin to 13.0.0.
- Added security and CI workflows: test matrix on PR/push, SHA-pinned
  actions, secret scanning (gitleaks/trufflehog/detect-secrets with reviewed
  allowlist), dependency audit, SBOM job, Dependabot, CODEOWNERS, manual
  release-artifact/provenance workflow and release asset scope guard.
- Made the Windows WinRT narration voice configurable through the local
  `AVS_WINRT_VOICE_ID` environment variable instead of a hard-coded
  platform-specific voice identifier; replaced vendor-specific font fallbacks
  with system/open font stacks (with a documented third-party font-name edit).
- Added compatibility/deprecation policy, support matrix, API index,
  release/security/publication runbooks, branch-protection plan and
  read-only/dry-run helper scripts; no platform settings were changed.
- Closed contribution licensing wording: MIT inbound without CLA (optional
  DCO), preserved historical/third-party notices, and recorded pending legal
  review explicitly.
- Clarified the open-source boundary: framework and code are MIT-licensed;
  personal media, generated takes, voices, private datasets and credentials
  stay outside the public repository.
- Kept the historical MIT notice and the upstream MIT notice for the pinned
  Garden Skills reference archive.
- Added public governance, support, roadmap, architecture and contribution
  guidance, with a bilingual README entry and aligned package metadata.
- Added neutral issue and pull-request templates that require synthetic
  inputs, reproducibility evidence and rights checks.

## Earlier development

The repository previously contained local prototyping for the v1 frame
timeline, FFmpeg media verification, production caches, planning/inspection
helpers and a local-only workbench. Those earlier milestones are not a claim
of published releases or stable APIs.
