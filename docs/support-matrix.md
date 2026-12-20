# Support matrix

Recorded 2026-12-20. "Verified" means tested in this repository's remediation
run; "configured" means defined in CI files but not executed on this host;
"NOT-VERIFIED" means no evidence yet. See [engineering](engineering.md) for the
acceptance process and [dependencies](dependencies.md) for exact pin versions.

## Platform matrix

| Component | Declared support | Verified locally (2026-12-20) | Status / notes |
| --- | --- | --- | --- |
| Python | 3.11+ (`requires-python >= 3.11`) | CPython 3.12.10 on Windows x64 | 3.11 CI job configured with `.[art]` only; 3.13 declared but not in CI — NOT-VERIFIED |
| `dusk` extra | scipy/opencv stack | Python 3.12.10 + pinned lock | Locked scipy 1.18.1 requires Python >= 3.12; on 3.11 `dusk` resolves a different scipy and is NOT-VERIFIED |
| Windows | 10/11 x64 desktop | Windows 10.0.26300 x64 | Verified via full local suite and smoke commands |
| Ubuntu 24.04 | Linux CI runner | — | Configured in workflows; not executed locally — NOT-VERIFIED |
| macOS | Not declared | — | NOT-VERIFIED / unsupported |
| FFmpeg / ffprobe | 6+ with `libx264`, `AAC`, `mov_text` | 9.0-full_build-www.gyan.dev (gcc 16.1.0, GPL build) | 6.x version and other builds NOT-VERIFIED; CI installs Ubuntu `ffmpeg` package |
| CPython core | Standard library only | Verified | No third-party runtime dependency for v1 planning/rendering/verification |
| `art` extra | Pillow 13.0.0, numpy 2.4.6 | Verified under lock | Hashed lock covers CPython 3.11/3.12 win_amd64 and manylinux x86_64 wheels plus sdists; other platforms use constraints |
| `dusk` extra | Pillow, numpy, scipy 1.18.1, opencv-python-headless 5.0.0.93 | Verified under lock | See bundled third-party notices in wheel metadata and [dependencies](dependencies.md) |
| GPU / hosted services | Not required | Verified | Core, tests and rendering use local CPU tools only |
| Local workbench | Loopback, single trusted user | Verified by tests | No remote authentication or multi-tenant isolation |

## Optional dependency behavior

Tests that need optional drawing packages are skipped with an explicit reason
when those packages are absent (`tests/test_dusk.py`, `tests/test_gallery.py`).
A skipped test is not a pass claim for that extra. Install the documented
extras to verify them:

```sh
python -m pip install --require-hashes -r requirements-lock.txt
```

The hash-locked file covers CPython 3.11/3.12 on win_amd64 and manylinux x86_64
where wheels are published, plus source distributions; use
`requirements-constraints.txt` for other platforms or Python versions and
record any difference in the pull request.

## Limits and unsupported use

- No paid support, response-time guarantee, hosted service or remote rendering.
- No sandbox: AVS runs local FFmpeg and generated Python with your permissions.
- Not for untrusted network exposure of the studio service or untrusted media
  with write access to sensitive files.
- FFmpeg binaries, fonts, media, voice models and private footage are not
  bundled; review their licenses and provenance yourself.

Support channels are in [SUPPORT.md](../SUPPORT.md). Release and platform
pending items are listed in [release](release.md) and
[publication checklist](publication-checklist.md).
