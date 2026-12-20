# Governance

Agent Video Studio is a small, maintainer-led open-source project. This file
describes the current decision paths in plain terms; it does not claim a
committee or a formal foundation.

## Roles and responsibilities

| Area | Current responsibility | Decision maker |
| --- | --- | --- |
| Repository scope and releases | Keep the public scope to framework and code; approve release tags and visibility changes | Repository maintainer |
| Licensing and third-party material | Preserve MIT, historical notice and third-party notices; accept rights-cleared contributions | Repository maintainer |
| Inbound contribution licensing | MIT inbound license; no CLA; optional DCO sign-off; record pending legal review | Repository maintainer |
| Architecture and public contracts | Review changes to the v1 project, CLI, local API and documented limits | Repository maintainer with reviewers |
| Security reports | Triage privately through GitHub Security Advisories and coordinate remediation | Repository maintainer |
| Conduct and moderation | Remove harmful content or restrict participation when needed | Repository maintainer |
| Routine changes | Issue triage, documentation, tests and focused fixes | Maintainer or delegated contributor |

Repository maintainers are recorded through repository permissions and commit
history. No personal contact details are required in these files. There is no
separate moderation team or guaranteed review rotation.

## How decisions are made

- Small fixes and documentation corrections can proceed through a focused
  pull request with reproducible checks.
- Changes to public formats, command behavior, dependencies, security posture
  or release workflows need an issue first, a clear rationale, tests and
  review of affected users and rollback.
- Disagreements are resolved by evidence from source, tests, real receipts
  and the documented compatibility contract. If evidence is incomplete, the
  change stays unmerged until the missing check is supplied.
- A documented exception is allowed only when the maintainer records the
  risk, scope and follow-up. It must not silently weaken a test or expand the
  public data boundary.

## License posture and legal sign-off

- The project license is MIT, copyright holder `5102a`. The historical MIT
  notice in [NOTICE.md](../NOTICE.md) and the third-party notices in
  [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) and
  [third_party/garden-skills/NOTICE.md](../third_party/garden-skills/NOTICE.md)
  are retained. See [CONTRIBUTING.md](../CONTRIBUTING.md) for inbound rules.
- Contributions are accepted under MIT without a CLA ("by submitting a
  contribution you agree to license it under the MIT License"). DCO
  `Signed-off-by:` is optional and not enforced by CI.
- Legal review and sign-off of this posture have **not** been performed by a
  qualified legal advisor. The repository maintainer records this as a
  pending pre-publication action (PENDING-USER); nothing in this repository
  claims legal approval. Any exception to the dependency or FFmpeg license
  assumptions must be approved in writing by the maintainer/legal reviewer
  and recorded in [docs/dependencies.md](dependencies.md) before publication.

## Open-source boundary

The public repository covers framework code, assets and documentation that
are explicitly part of the public distribution. Personal footage, voices,
music, generated media, credentials, private datasets and non-public project
records are not published. A release decision requires a clean-snapshot
review, full-history and artifact checks, and independent approval as
described in this governance document.

## Continuity and changes

The maintainer may slow or pause maintenance; status and support limits are
recorded in [SUPPORT.md](../SUPPORT.md) and
[CHANGELOG.md](../CHANGELOG.md). If a new maintainer takes over, update this
file and repository permissions before making that claim public. No guarantee
of response time or commercial support is implied.
