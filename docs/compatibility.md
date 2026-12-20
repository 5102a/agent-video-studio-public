# Compatibility and deprecation policy

This document defines what AVS promises to keep compatible and how changes are
announced. Current version: `0.1.0.dev0` (pre-1.0 development; no tagged release,
see [CHANGELOG](../CHANGELOG.md)). Supported platforms and toolchains are listed
in [support matrix](support-matrix.md).

## Compatibility levels

| Surface | Level | Contract |
| --- | --- | --- |
| v1 project JSON (`version: 1`) | Stable | Accepted by every v1 implementation; documented limits and fail-closed validation follow [project contract](project.md). Unknown fields stay rejected. |
| `plan` / `render` / `verify` receipts and CLI behavior | Stable within v1 | Fields can be added only when existing consumers remain valid; existing documented fields, exit behavior and fail-closed checks are not silently removed or weakened. |
| Python helper modules and local workbench HTTP API | Evolving | Documented in [API index](api-index.md) and [studio guide](studio.md); usable, but may change before 1.0 with changelog notes. |
| Optional experimental modules and `.agents/skills` workflows | Experimental | Local-only helpers; no compatibility promise until a release note declares them stable. |

## Semantic versioning after 1.0

- During pre-1.0 development (`0.1.0.dev0`) incompatible changes can happen,
  but each one still needs a [CHANGELOG](../CHANGELOG.md) entry and updated
  tests and documentation.
- From `1.0.0`, releases follow Semantic Versioning: MAJOR for breaking
  contract changes, MINOR for backward-compatible features or deprecations,
  PATCH for backward-compatible fixes.
- A v1 project that passes validation must not become invalid in a MINOR or
  PATCH release. Changing a required v1 rule or a documented receipt field is
  a MAJOR change or a new project `version` (for example `version: 2`) that is
  opt-in and documented alongside the v1 contract.
- Security fixes that require tightening a validation rule are allowed in a
  PATCH release only when documented in `SECURITY.md`/the security advisory and
  the changelog; rejected input must never silently change output semantics.

## Deprecation policy

1. Announce the deprecation in [CHANGELOG](../CHANGELOG.md) and the relevant
   doc, naming the replacement path.
2. Keep the old behavior for at least one MINOR release cycle (or at least 90
   days before 1.0, whichever is longer).
3. Emit `DeprecationWarning` from Python APIs where practical, and print a
   short deprecation hint to stderr from CLI commands; never print secrets or
   local paths.
4. Remove the old path only after the announced window, in a release that
   calls out the removal in its changelog. Security-critical removals may be
   immediate and must say so explicitly in an advisory.

## Change checklist

- State the compatibility impact in the pull request (compatible, deprecated,
  breaking, security tightening).
- Update [docs/api-index.md](api-index.md), [docs/project.md](project.md) or
  the affected guide, plus tests; do not weaken an existing assertion without
  a minimal reproduction and maintainer decision.
- Run `python -X utf8 -B tools/harness_check.py --json` and the full test
  suite locally; record the exact commit and tool versions in the PR.
- See [governance](governance.md) for decision rules and [dependencies](dependencies.md)
  for lock and license update policy.
