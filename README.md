# Agent Video Studio

[简体中文](README.zh-CN.md)

**Agent Video Studio (AVS)** is a local, code-driven video editing and assembly
toolkit for software agents and developers. Keep shots editable as data or
source, assemble approved local media on a frame-indexed timeline, and verify
the resulting MP4 without a hosted account, model key or network service.

The project is licensed under the [MIT License](LICENSE). It contains the
framework and code; personal footage, recorded voices, generated media and
private datasets are not part of the open-source distribution. See
[NOTICE.md](NOTICE.md) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
for retained notices and external-tool information.

[v1 project contract](docs/project.md) · [Architecture](docs/architecture.md) ·
[Roadmap](docs/roadmap.md) · [Production and recovery](docs/production.md) ·
[Studio workbench](docs/studio.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md) · [Governance](docs/governance.md) ·
[Compatibility](docs/compatibility.md) · [Support matrix](docs/support-matrix.md) ·
[API index](docs/api-index.md) · [Dependencies](docs/dependencies.md) ·
[Releases](docs/release.md) · [Security hardening](docs/security-hardening.md)

## What is in the repository

AVS is organized around a small, reproducible core and optional local
workflows:

- **Core v1 timeline:** JSON projects compiled into frame ranges, local
  FFmpeg/ffprobe rendering, decoding checks, captions, optional audio and
  deterministic receipts. The core uses only the Python standard library.
- **Production helpers:** optional local build/cache/review commands,
  inspection reports, director planning and scene/audio workflows live in
  documented modules. They are included for experimentation and power users;
  treat non-v1 interfaces as evolving until a release notes otherwise.
- **Local workbench and integrations:** a local-only studio service, a Python
  client and an MCP bridge share one workspace queue. These are for a trusted
  local user and do not provide remote authentication.
- **Editorial assets:** motion recipes, illustration helpers and reference
  notes are examples of what can be built. They do not bundle private
  footage, voices, music, models or final films.

The [Chinese README](README.zh-CN.md) mirrors this structure so both entry
points describe the same scope and limits.

## Quick start: assemble a synthetic project

From the repository root, install Python 3.11+ and trusted FFmpeg 6+ with
`libx264`, `AAC`, `mov_text` and `ffprobe` on `PATH`. Core planning and
rendering need no Python packages, GPU, account or API key. Use a writable
local filesystem with hard-link support and a fresh output name.

```sh
python -B -m avs plan examples/cuts.json
python -B -m avs render examples/cuts.json portrait.mp4
python -B -m avs verify examples/cuts.json portrait.mp4
```

`examples/cuts.json` is a 360 × 640, 24 fps, 48-frame synthetic color-cut
project. A successful render writes a JSON receipt and a new MP4; `verify`
decodes it and checks the plan summary, timing, tracks and source hashes.
Do not reuse an existing output name. Delete generated files when they are no
longer needed.

To inspect the same project locally and use the workbench:

```sh
python -B -m avs status examples/cuts.json --cache cache/demo
python -B -m avs build examples/cuts.json take-01.mp4 --cache cache/demo --jobs 2
python -B -m avs review examples/cuts.json take-01.mp4
```

The [production guide](docs/production.md) explains cache keys, recovery and
technical review. The [studio guide](docs/studio.md) covers the local service,
SDK and MCP bridge. `python -B -m avs --help` lists the implemented commands.

## Render the original Eclipse scene

The first standalone example, **Eclipse**, is a four-second loop of a dark
moon passing across a glowing sun with a mint trail. Everything is drawn in
Python and FFmpeg encodes the frames locally. This example needs no model,
hosted service or prompt interpreter.

```sh
python demo.py eclipse.mp4
```

A successful run reports 96 frames at 24 fps and writes a silent 640 × 360
H.264 MP4. The renderer stages temporary RGB data beside the output and
refuses to overwrite an existing file. See [scene.py](scene.py) for the
native drawing source and compare new frames with the first take.

## Safe agent workflow

> In `scene.py`, change the mint trail to a pair of satellites half an orbit
> apart. Keep the eclipse and four-second loop. Render `satellites.mp4`, check
> the first and last frames for continuity, and show the source diff.

Review generated Python before running it: it executes with your local
permissions and is not sandboxed. Use synthetic inputs, keep edits in source,
and record the frame range, timing and review evidence for animation changes.
The [creative workflow](docs/creative-workflow.md) and [project skills](.agents/skills)
provide optional agent-facing guidance.

## Verify the repository

```sh
python -B -m unittest discover -s tests -v
python -B tools/harness_check.py --json
python demo.py examples/palette.json cuts.mp4
```

Tests encode and decode real video. The optional [palette fixture](examples/palette.json)
checks exact cut positions with three solid colors over 72 frames. This
historical starter fixture is intentionally smaller than v1: its plans are
limited to 64 KiB, 720 frames and 30 seconds. The AVS v1 project contract in
[docs/project.md](docs/project.md) permits up to 1 MiB, 128 shots, 30 minutes
and a 300-second subprocess limit; do not confuse the two interfaces. The
[inspection guide](docs/inspect.md) documents its own optional 12,000-frame
and 300-second limits.

If FFmpeg is missing, check `ffmpeg -version` and `ffprobe -version` in the
same environment. If local output fails, check free space, hard-link support
and whether the output name already exists.

## Scope, rights and support

This is an open-source framework. Do not submit personal footage, private
recordings, credentials, machine-specific paths or unlicensed third-party
assets. Generated or downloaded media stays local and outside version
control. FFmpeg is a separate tool; verify the rights and licenses of every
asset and tool you distribute.

Use this repository's GitHub Issues page for reproducible bugs and focused
proposals, [SECURITY.md](SECURITY.md) for private vulnerability reporting,
and [docs/governance.md](docs/governance.md) for decision and maintainer
roles. See [SUPPORT.md](SUPPORT.md) for the support scope and
[CHANGELOG.md](CHANGELOG.md) for notable repository changes.

[Contributing](CONTRIBUTING.md) · [Code of Conduct](CODE_OF_CONDUCT.md) ·
[License](LICENSE) · [Notices](NOTICE.md)
