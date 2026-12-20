# Roadmap

This roadmap describes intended work, not a promise of dates or released
features. The v1 project contract and local verification path remain the
compatibility baseline; experimental commands and optional workflows may
change between releases.

## Near term

- Keep the v1 JSON project format, frame-indexed plan, FFmpeg render/verify
  path and documented limits predictable.
- Improve first-run experience on supported platforms, including clearer
  FFmpeg diagnostics and synthetic examples that require no private media.
- Tighten documentation drift checks and test coverage for public CLI and
  Python entry points without weakening existing assertions.
- Publish a clean, rights-reviewed snapshot only after privacy, dependency
  and independent release review are complete.

## Medium term

- Make production caches, recovery logs and technical review reports easier
  to inspect while preserving deterministic output and no-overwrite behavior.
- Improve local studio ergonomics and document the trusted single-user
  boundary; remote authentication is not assumed.
- Expand accessibility, captions and frame-timing checks for synthetic test
  fixtures, with platform gaps stated honestly.

## Not planned unless separately designed and approved

- Hosted rendering, remote account systems, cloud queues or automatic
  publishing.
- Bundling private footage, voices, music, model weights or credentials.
- Replacing the local verification contract with unverified heuristics or
  treating automated checks as final creative approval.

Proposals that affect public formats, dependencies, security boundaries or
release workflows should start as an issue and cite reproducible evidence.
