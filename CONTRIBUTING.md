# Contributing

Thanks for helping improve Agent Video Studio. Keep contributions small,
reproducible and aligned with the repository's local-first scope. Search
existing issues and pull requests before starting; use an issue for a new
interface, renderer, dependency or behavior change.

## Development setup

Use Python 3.11+ and FFmpeg 6+ (including `ffprobe` and, where needed,
`libx264`, `AAC` and `mov_text`) from a trusted source. From the repository
root:

```sh
python -B -m unittest discover -s tests -v
python -B tools/harness_check.py --json
```

The first command runs the test suite and may encode/decode short synthetic
media. The second checks documentation and skill declarations against source
constants. Optional art and audio workflows may need the extras declared in
`pyproject.toml`; name any skipped platform-specific check in your pull
request.

## Making a change

1. Open a focused issue or describe the problem before changing public
   interfaces, dependencies, validation or CI behavior.
2. Branch from `main`, keep one intent per change, and preserve existing data
   and user files. Prefer the smallest readable implementation in the
   existing module.
3. Keep engineering, tests/CI and creative examples separate. A disputed test
   needs a minimal reproduction rather than a weakened assertion.
4. For motion or visual changes, render a fresh take and report
   representative frames, timing, loop continuity and the exact commands.
   Use synthetic inputs and a new output filename.
5. For file-writing, subprocess, permission or dependency changes, describe a
   failure case and rollback or recovery path. Review generated code before
   running it; AVS does not sandbox arbitrary Python or FFmpeg inputs.

## Scope and rights

- The open-source repository is the framework and code only. Do not commit
  personal footage, recorded or generated voices, music, artwork, credentials,
  private datasets, machine-specific paths, API keys or internal logs.
- Add only assets you have the right to redistribute. Record the source,
  license and any attribution needed for third-party material; keep
  third-party notice files intact.
- Do not include rendered outputs, caches, downloaded models or files that
  belong in `outputs/`, `inputs/` or `cache/`.
- Personal paths, private endpoints, account names and contact details are
  not acceptable in source, documentation, fixtures or issue templates.

## Review and decisions

The project maintainer reviews scope, rights, tests, documentation and
release decisions. Reviewers should flag skipped checks, removed assertions,
permission changes and unintended network access or external writes. Keep
work local unless the change explicitly proposes a documented, opt-in
workflow. See [docs/governance.md](docs/governance.md) for roles and
conflict resolution, [SECURITY.md](SECURITY.md) for private reports and
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for participation expectations.

## Licensing of contributions

- By submitting a contribution (a pull request, patch, commit or suggestion),
  you agree to license your contribution under the [MIT License](LICENSE).
  Only contribute work you wrote or that is compatible with MIT; do not add a
  separate CLA without maintainer approval.
- No Contributor License Agreement (CLA) is required. A Developer Certificate
  of Origin (DCO) `Signed-off-by:` trailer is optional and is not enforced by
  CI at this time.
- Existing notices are preserved: the project's historical MIT notice in
  [NOTICE.md](NOTICE.md), the [LICENSE](LICENSE), and third-party notices in
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Formal legal review and sign-off of this license posture are not claimed;
  see [docs/governance.md](docs/governance.md) for the recorded status and
  pending maintainer/legal decisions.
