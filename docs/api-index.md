# API index

Quick index of public entry points, configuration formats and extension
points. Stability labels are defined in [compatibility](compatibility.md).

## Python package exports

`import avs` exposes `avs.__all__`:

| Export | Summary | Details |
| --- | --- | --- |
| `avs.plan(project: Path, *, longform=False) -> dict` | Validate and compile a v1 project JSON into a frame-accurate plan | [project contract](project.md) |
| `avs.render(project: Path, output: Path, *, timeout=..., longform=False) -> dict` | Render a new output file and decode-check it; never overwrites | [production](production.md) |
| `avs.verify(project: Path, output: Path, *, longform=False) -> dict` | Validate plan, hashes, timing and tracks of an existing output | [production](production.md) |
| `avs.build(project, output, ...)` | Build with the local content cache and resume receipts | [production](production.md) |
| `avs.status(project, ...)` | Report cache/status without rendering | [production](production.md) |
| `avs.review(project, output, ...)` | Technical review report for a rendered take | [production](production.md) |
| `avs.produce(...)` | Higher-level local production pipeline | [production](production.md) |
| `avs.direct(...)` | Director planning helper | [director](director.md) |
| `avs.resolve_cast(...)` | Resolve cast references for 3D/scene workflows | [cast](cast.md) |
| `avs.StudioClient(port=17946, *, timeout=15)` | Python client for the loopback studio service | [studio](studio.md) |

Exact parameter lists for evolving helpers live in their module docstrings and
the linked guides; inspect signatures with `python -B -c "import avs, inspect; ..."`
before relying on them.

## Command line and module entry points

- Console script: `avs` (`avs.__main__:main`) and `python -B -m avs --help`.
- Top-level subcommands: `register`, `stop`, `serve`, `mcp`, `direct`,
  `produce`, `plan`, `render`, `verify`, `build`, `status`, `review`, `cast`,
  `inspect_take`, `chapters`, `gallery`, `editorial`.
- Module entry points with a `__main__` guard: `avs.__main__`,
  `avs._voice_design`, `avs._voice_engine`, `avs.agent_bench`, `avs.bench`,
  `avs.blind_review`, `avs.budget`, `avs.chapters`, `avs.editorial`,
  `avs.eval_auto`, `avs.eval_schema`, `avs.gallery`, `avs.inspect_take`,
  `avs.master`, `avs.motion_review`, `avs.narrate`, `avs.preflight`,
  `avs.quality_bench`, `avs.reference`, `avs.rhythm`, `avs.sound`,
  `avs.stage`, `avs.study`, `avs.talk`, `avs.voices`. Modules prefixed with
  `_` are internal helpers; use the top-level CLI for supported operations.
- CLI subcommand usage and limits are documented in the guides linked from
  [README](../README.md); invalid or unknown commands fail before side effects.

## Local workbench HTTP API

The service binds `127.0.0.1` only and rejects non-local `Host`/`Origin` and
cross-site requests. `POST` requires `X-AVS-Client: studio`, a JSON content
type, a single `Content-Length` up to 4096 bytes and an exact body shape.
No remote auth or multi-tenant isolation exists; see [studio](studio.md).

| Method | Path | Behavior |
| --- | --- | --- |
| GET/HEAD | `/`, `/app.js`, `/studio.css`, `/edit.html`, `/edit.js`, `/edit.css` | Bundled static workbench files with `no-store` and CSP headers |
| GET/HEAD | `/api/projects` | Project catalog with `ETag` / `304` revision polling |
| GET/HEAD | `/api/jobs` | Job list with `ETag` / `304` revision polling |
| GET/HEAD | `/api/jobs/<job-id>` | One job record |
| GET/HEAD | `/api/edit/<project>` | Editor state for a workspace project |
| POST | `/api/jobs` | Submit `{project, action, request_id}`; returns `202` |
| POST | `/api/jobs/<32 lowercase hex>/cancel` | Cancel with body `{}` |
| POST | `/api/edit/<project>` | Apply an editor operation and return `202` |
| GET/HEAD | Registered workspace media paths and `/exports/<job-id>/...mp4` | Local media streaming with single-range support |

`StudioClient` mirrors the job endpoints: `projects()`, `jobs()`, `job(id)`,
`submit(project, action, request_id)`, `cancel(id)` and `wait(id, timeout=300)`.
The MCP bridge is started with the `mcp` subcommand.

## Configuration and data formats

| Format | Version | Reference |
| --- | --- | --- |
| AVS project JSON | `version: 1` | [project](project.md) |
| Speech/narration script JSON | `version: 1` | [narrate](narrate.md) |
| Voice cast assets | `version: 1` | [cast](cast.md) |
| Talk/classroom pages | Documented per module | [talk](talk.md) |
| Chapters and editorial data | Documented per module | [chapters](chapters.md), [editorial](editorial.md) |
| Studio/workspace catalog | Local runtime data | [studio](studio.md) |

## Extension points

- **Narration providers:** `Provider(fingerprint, synthesize, voice_fingerprint=None)`
  passed as `providers={...}` to `narrate`; see [narrate](narrate.md). Built-in
  `winrt` requires local `AVS_WINRT_VOICE_ID` injection and never stores a
  platform-specific voice identifier in the repository.
- **Art catalog and recipes:** `avs.art` catalog, gallery and motion recipes;
  see [creative workflow](creative-workflow.md) and [motion recipes](motion-recipes.md).
- **Reference/sound/talk helpers:** [reference](reference.md), [sound](sound.md),
  [voices](voices.md) and [talk](talk.md).
- **Agent skills:** repository-local workflows under `.agents/skills`.

## Change process

Additions and deprecations follow [compatibility](compatibility.md) and
[governance](governance.md); update this index whenever a public route,
export, command or format changes.
