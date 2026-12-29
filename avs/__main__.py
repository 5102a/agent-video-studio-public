"""Plan, render or verify a local AVS project."""

import argparse
import json
import subprocess
import sys
import wave
from pathlib import Path

from . import build, direct, plan, produce, render, resolve_cast, review, status, verify
from .cli_receipts import (
    ReceiptTimer,
    ReceiptWriteError,
    add_catalog_assets,
    add_input,
    add_project_assets,
    build_receipt,
    catalog_asset_paths,
    preflight_target,
    project_asset_paths,
    write_receipt,
)


class _ArgumentParser(argparse.ArgumentParser):
    """Keep argparse behavior while allowing a failed receipt on bad arguments."""

    receipt_after_error = None
    receipt_exit_code = None

    def error(self, message):
        if self.receipt_after_error is not None:
            self.receipt_after_error(message)
        if self.receipt_exit_code is not None:
            self.print_usage(sys.stderr)
            self.exit(self.receipt_exit_code, f"{self.prog}: error: {message}\n")
        super().error(message)


def _option_metadata(parsers):
    """Map each command to the options argparse actually accepts for it."""
    metadata = {}
    for name, subparser in parsers.items():
        option_actions = {}
        for action in subparser._actions:
            if not action.option_strings:
                continue
            if isinstance(action, argparse._HelpAction):
                kind = "help"
            elif action.nargs == 0:
                kind = "flag"
            elif action.nargs in ("+", "*"):
                kind = "multi"
            else:
                kind = "value"
            for option in action.option_strings:
                option_actions[option] = kind
        metadata[name] = option_actions
    return metadata


def _command_option_spellings(option_metadata, command):
    if command is not None:
        return option_metadata.get(command, {})
    return {
        option: kind
        for options in option_metadata.values()
        for option, kind in options.items()
    }


def _match_long_option(name, option_actions):
    """Match an argparse long-option spelling, including unique abbreviations."""
    if name in option_actions:
        return name
    if not name.startswith("--") or name.startswith("---"):
        return None
    matches = [
        option for option in option_actions
        if option.startswith("--") and option.startswith(name)
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _receipt_option_match(name, command, option_metadata):
    """Return the receipt option spelling when it is unambiguous for command."""
    options = _command_option_spellings(option_metadata, command)
    matched = _match_long_option(name, options)
    return matched if matched == "--receipt-file" else None


def _is_receipt_option(name, command, option_metadata):
    return _receipt_option_match(name, command, option_metadata) is not None


def _extract_receipt_path(argv, option_metadata=None):
    """Find a receipt path even when argparse rejects the rest of the command."""
    receipt = None
    command = _recognized_command(argv)
    for index, value in enumerate(argv):
        name, separator, inline = value.partition("=")
        if option_metadata is None:
            is_receipt = name == "--receipt-file"
        else:
            is_receipt = _is_receipt_option(name, command, option_metadata)
        if not is_receipt:
            continue
        if separator:
            receipt = inline or None
        elif index + 1 < len(argv) and (
            not argv[index + 1].startswith("-") or argv[index + 1] == "-"
        ):
            receipt = argv[index + 1]
        else:
            receipt = None
    return receipt


def _recognized_command(argv):
    """Return a command only when its token is at a real subcommand boundary."""
    if not argv:
        return None
    if argv[0] in _COMMAND_POSITIONALS:
        return argv[0]
    if argv[0] == "--" and len(argv) > 1 and argv[1] in _COMMAND_POSITIONALS:
        return argv[1]
    return None


_COMMAND_POSITIONALS = {
    "register": ("workspace", "project"),
    "stop": ("workspace",),
    "serve": ("workspace",),
    "mcp": (),
    "direct": ("brief", "catalog"),
    "produce": ("brief", "catalog", "output"),
    "plan": ("project",),
    "render": ("project", "output"),
    "verify": ("project", "output"),
    "review": ("project", "output"),
    "build": ("project", "output"),
    "status": ("project",),
    "cast": ("project", "manifest"),
    "inspect_take": ("project", "movie", "output"),
    "chapters": ("manifest", "output"),
    "gallery": ("output",),
    "editorial": ("brief", "catalog", "output"),
    "music-analyze": (),
    "hybrid-render": (),
    "mv-eval": (),
}
_COMMAND_PATH_OPTIONS = {
    "--preview": "preview",
    "--voice": "voice",
    "--music": "music",
    "--sfx": "sfx",
    "--decisions": "decisions",
    "--critique": "critique",
    "--cache": "cache",
}
_OWNED_OUTPUT_ARTIFACTS = {
    "inspect_take": ("feed.jpg", "report.json", "critique.template.json"),
    "chapters": ("video.mp4", "report.json", "chapters.json"),
    "gallery": ("index.html", "catalog.json", "project.json", "reel.mp4", "compare.jpg"),
    "produce": ("storyboard.json", "report.json", "editorial.json"),
    "editorial": ("storyboard.json", "report.json", "editorial.json"),
}


def _scan_argument_paths(argv, option_metadata):
    """Collect candidate paths from raw argv without trusting argparse recovery.

    Unknown options may be followed by an independent value. That value must not
    be treated as a positional argument, so known value-taking options consume
    their value and every other non-option token is conservatively protected.
    Only a command token at a real subcommand boundary selects command-specific
    protection; every other token is treated as a potential path.
    """
    command = _recognized_command(argv)
    path_tokens = []
    cache_tokens = []
    cache_missing = False
    after_double_dash = False
    index = 0
    while index < len(argv):
        token = argv[index]
        if not after_double_dash:
            if token == "--":
                if index == 0 and command is not None and len(argv) > 1 and argv[1] == command:
                    # A leading `--` ends only top-level option parsing; the
                    # subcommand parser still accepts its own options.
                    index = 2
                    continue
                after_double_dash = True
                index += 1
                continue
            name, separator, inline = token.partition("=")
            if not token.startswith("-"):
                if token == command and index == (1 if argv and argv[0] == "--" else 0):
                    index += 1
                    continue
                path_tokens.append(token)
                index += 1
                continue
            if name == "-h":
                index += 1
                continue
            if _is_receipt_option(name, command, option_metadata):
                index += 1
                if not separator and index < len(argv) and (
                    not argv[index].startswith("-") or argv[index] == "-"
                ):
                    index += 1
                continue
            option_actions = _command_option_spellings(option_metadata, command)
            matched = _match_long_option(name, option_actions)
            if (
                matched is None
                and name.startswith("--")
                and len(name) >= 3
                and "--cache".startswith(name)
            ):
                matched = "--cache"
            kind = option_actions.get(matched) if matched is not None else None
            if kind == "help":
                index += 1
                continue
            if matched in _COMMAND_PATH_OPTIONS:
                if separator:
                    if inline:
                        path_tokens.append(inline)
                        if matched == "--cache":
                            cache_tokens.append(inline)
                    elif matched == "--cache":
                        cache_missing = True
                    index += 1
                elif (
                    index + 1 < len(argv)
                    and (not argv[index + 1].startswith("-") or argv[index + 1] == "-")
                ):
                    path_tokens.append(argv[index + 1])
                    if matched == "--cache":
                        cache_tokens.append(argv[index + 1])
                    index += 2
                else:
                    if matched == "--cache":
                        cache_missing = True
                    index += 1
                continue
            if kind == "flag":
                index += 1
                continue
            if kind == "value":
                index += 1
                if not separator and index < len(argv) and (
                    not argv[index].startswith("-") or argv[index] == "-"
                ):
                    index += 1
                continue
            if kind == "multi":
                if separator and inline:
                    path_tokens.append(inline)
                index += 1
                continue
            # Unknown option (or an option not valid for this command). Its
            # inline and following values remain potential path targets.
            if separator:
                if inline:
                    path_tokens.append(inline)
            elif index + 1 < len(argv) and not argv[index + 1].startswith("-"):
                path_tokens.append(argv[index + 1])
                index += 1
            index += 1
            continue
        if token != command:
            path_tokens.append(token)
        index += 1
    # `--cache` missing its value before an unknown option can still be followed
    # by the intended cache directory. Protect every later visible non-option
    # token as a cache candidate; extra owned paths only make the check stricter.
    if cache_missing:
        cache_tokens.extend(
            token for token in path_tokens
            if token and token != "--" and not token.startswith("-")
        )
    return command, path_tokens, cache_tokens


def _argument_protection(argv, option_metadata):
    """Conservative protection set for argparse failures on raw argv."""
    command, path_tokens, cache_tokens = _scan_argument_paths(argv, option_metadata)
    protected = []
    owned = []
    seen = set()

    def add(items, path, label, *, is_owned=False):
        if path is None:
            return
        variants = [Path(path)]
        raw = str(path)
        trimmed = raw.rstrip(" .")
        if trimmed and trimmed != raw:
            variants.append(Path(trimmed))
        for variant in variants:
            key = (str(variant), is_owned)
            if key in seen:
                continue
            seen.add(key)
            items.append((label, variant))

    def protect(path, label):
        add(protected, path, label, is_owned=False)

    def own(path, label):
        add(protected, path, label, is_owned=False)
        add(owned, path, label, is_owned=True)

    for index, raw in enumerate(path_tokens):
        if not raw:
            continue
        candidate = Path(raw)
        protect(candidate, f"argument:{index}")
        # Windows strips trailing dots/spaces when resolving a path, so protect
        # both the literal token and its normalized spelling.
        trimmed = raw.rstrip(" .")
        if trimmed and trimmed != raw:
            normalized = Path(trimmed)
            protect(normalized, f"argument:{index}")
        else:
            normalized = candidate
        # A JSON project or catalog declares assets that must never be replaced.
        try:
            is_json = normalized.is_file() and normalized.suffix.lower() in (
                ".json", ".avs", ".avsproj",
            )
        except OSError:
            is_json = False
        if is_json:
            for asset in project_asset_paths(normalized):
                protect(asset, "project asset")
            for asset in catalog_asset_paths(normalized):
                protect(asset, "catalog asset")
            if command in (None, "chapters"):
                for path, label in _chapter_manifest_paths(normalized):
                    protect(path, label)
        if command is None or command == "inspect_take":
            try:
                protect(candidate.with_suffix(".text.json"), "project text sidecar")
                if normalized != candidate:
                    protect(normalized.with_suffix(".text.json"), "project text sidecar")
            except ValueError:
                pass
        if command in (None, "render", "build"):
            try:
                protect(candidate.with_suffix(".srt"), "output subtitle")
                if normalized != candidate:
                    protect(normalized.with_suffix(".srt"), "output subtitle")
            except ValueError:
                pass
        if command in _OWNED_OUTPUT_ARTIFACTS or command is None:
            own(candidate, "output")
            if normalized != candidate:
                own(normalized, "output")
            artifact_commands = (
                _OWNED_OUTPUT_ARTIFACTS
                if command is None
                else {command: _OWNED_OUTPUT_ARTIFACTS[command]}
            )
            for artifacts in artifact_commands.values():
                for name in artifacts:
                    protect(candidate / name, "output artifact")
                    if normalized != candidate:
                        protect(normalized / name, "output artifact")
        if command in (None, "register", "stop", "serve") and not is_json:
            own(candidate, "workspace")
            if normalized != candidate:
                own(normalized, "workspace")

    for raw in cache_tokens:
        literal = Path(raw)
        own(literal, "cache")
        trimmed = raw.rstrip(" .")
        if trimmed and trimmed != raw:
            own(Path(trimmed), "cache")
    return protected, owned


def _chapter_manifest_paths(manifest):
    """Best-effort source paths referenced by a chapters manifest."""
    try:
        manifest_path = Path(manifest).expanduser().resolve(strict=True)
        doc = json.loads(manifest_path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return []
    if not isinstance(doc, dict):
        return []
    base = manifest_path.parent
    paths = []

    def add_local(raw, label):
        if not isinstance(raw, str) or not raw:
            return
        rel = Path(raw)
        if rel.is_absolute() or ".." in rel.parts:
            return
        candidate = (base / rel).resolve(strict=False)
        if candidate.is_relative_to(base):
            paths.append((candidate, label))

    chapters = doc.get("chapters", [])
    if isinstance(chapters, list):
        for item in chapters:
            if not isinstance(item, dict):
                continue
            raw_project = item.get("project")
            if not isinstance(raw_project, str) or not raw_project:
                continue
            rel = Path(raw_project)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            project = (base / rel).resolve(strict=False)
            if not project.is_relative_to(base):
                continue
            paths.append((project, "chapter project"))
            for asset in project_asset_paths(project):
                paths.append((asset, "chapter asset"))
    add_local(doc.get("audio"), "chapter audio")
    return paths


def _command_protection(args):
    """Collect input/output paths and owned output trees for receipt preflight."""
    protected = []
    owned = []

    def protect(path, label=None):
        if path is not None:
            protected.append((label, Path(path)) if label else Path(path))

    def own(path, label=None):
        if path is not None:
            target = Path(path)
            protect(target, label)
            owned.append((label, target) if label else target)

    for field, label in (
        ("project", "project"),
        ("manifest", "manifest"),
        ("brief", "brief"),
        ("catalog", "catalog"),
        ("movie", "movie"),
        ("decisions", "decisions"),
        ("critique", "critique"),
        ("preview", "preview"),
        ("voice", "voice"),
        ("music", "music"),
        ("sfx", "sfx"),
    ):
        protect(getattr(args, field, None), label)

    project = getattr(args, "project", None)
    if project is not None:
        for path in project_asset_paths(project):
            protect(path, "project asset")
        if args.command == "inspect_take":
            protect(project.with_suffix(".text.json"), "project text sidecar")

    catalog = getattr(args, "catalog", None)
    if catalog is not None:
        for path in catalog_asset_paths(catalog):
            protect(path, "catalog asset")

    manifest = getattr(args, "manifest", None)
    if manifest is not None and args.command == "chapters":
        for path, label in _chapter_manifest_paths(manifest):
            protect(path, label)

    output = getattr(args, "output", None)
    if output is not None:
        if args.command in ("render", "verify", "review", "build"):
            protect(output, "output")
            if args.command in ("render", "build"):
                # A caption-bearing render/build writes <movie>.srt beside the take.
                protect(Path(output).with_suffix(".srt"), "output subtitle")
        else:
            own(output, "output")
            if args.command == "inspect_take":
                for name in ("feed.jpg", "report.json", "critique.template.json"):
                    protect(Path(output) / name, "inspect artifact")
            elif args.command == "chapters":
                for name in ("video.mp4", "report.json", "chapters.json"):
                    protect(Path(output) / name, "chapter artifact")
            elif args.command == "gallery":
                for name in ("index.html", "catalog.json", "project.json", "reel.mp4",
                             "compare.jpg"):
                    protect(Path(output) / name, "gallery artifact")
            elif args.command in ("produce", "editorial"):
                for name in ("storyboard.json", "report.json", "editorial.json"):
                    protect(Path(output) / name, f"{args.command} artifact")

    workspace = getattr(args, "workspace", None)
    if workspace is not None:
        if args.command in ("stop", "serve"):
            state = Path(workspace) / ".avs-studio"
            protect(state, "studio state")
            owned.append(("studio state", state))
            if args.command == "serve":
                protect(Path(workspace) / "studio.json", "studio catalog")
                protect(Path(workspace) / ".register.lock", "studio lock")
        else:
            own(workspace, "workspace")

    cache = getattr(args, "cache", None)
    if cache is not None:
        own(cache, "cache")
        if args.command == "chapters":
            for path in Path(cache).glob(".avs-chapter-*"):
                owned.append(("chapter cache", path))
    return protected, owned


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    timer = ReceiptTimer()
    parser = _ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("register")
    add.add_argument("workspace", type=Path)
    add.add_argument("project", type=Path)
    add.add_argument("--id", required=True)
    add.add_argument("--title", required=True)
    add.add_argument("--category", default="视频")
    add.add_argument("--preview", type=Path)
    add.add_argument("--poster-frame", type=int, help="zero-based cover frame from the preview")
    for role in ("voice", "music", "sfx"):
        add.add_argument("--" + role, type=Path)
    add.add_argument("--receipt-file", type=Path)
    commands.add_parser("stop").add_argument("workspace", type=Path)
    for name in ("serve", "mcp"):
        command = commands.add_parser(name)
        if name == "serve":
            command.add_argument("workspace", type=Path)
        command.add_argument("--port", type=int, default=17946)
    for name in ("direct", "produce"):
        command = commands.add_parser(name)
        command.add_argument("brief", type=Path)
        command.add_argument("catalog", type=Path)
        command.add_argument("--decisions", type=Path)
        command.add_argument("--receipt-file", type=Path)
        if name == "produce":
            command.add_argument("output", type=Path)
            command.add_argument("--cache", type=Path, required=True)
            command.add_argument("--jobs", type=int, default=1)
            command.add_argument("--critique", type=Path)
            command.add_argument("--repairs", type=int, default=1)
    for name in ("plan", "render", "verify", "build", "status", "review", "cast"):
        command = commands.add_parser(name)
        command.add_argument("project", type=Path)
        command.add_argument("--receipt-file", type=Path)
        if name in ("build", "status"):
            command.add_argument("--cache", type=Path, required=True)
        if name == "build":
            command.add_argument("--jobs", type=int, default=1)
        if name == "cast":
            command.add_argument("manifest", type=Path)
        elif name not in ("plan", "status"):
            command.add_argument("output", type=Path)
    inspect = commands.add_parser("inspect_take")
    inspect.add_argument("project", type=Path)
    inspect.add_argument("movie", type=Path)
    inspect.add_argument("output", type=Path)
    inspect.add_argument("--loop", action="store_true")
    inspect.add_argument("--lufs", type=float)
    inspect.add_argument("--receipt-file", type=Path)
    chapters = commands.add_parser("chapters")
    chapters.add_argument("manifest", type=Path)
    chapters.add_argument("output", type=Path)
    chapters.add_argument("--cache", type=Path, required=True)
    chapters.add_argument("--jobs", type=int, default=1)
    chapters.add_argument("--receipt-file", type=Path)
    gallery = commands.add_parser("gallery")
    gallery.add_argument("output", type=Path)
    gallery.add_argument("--only", nargs="+")
    gallery.add_argument("--frames", type=int, default=48)
    gallery.add_argument("--jobs", type=int, default=2)
    gallery.add_argument("--receipt-file", type=Path)
    editorial = commands.add_parser("editorial")
    editorial.add_argument("brief", type=Path)
    editorial.add_argument("catalog", type=Path)
    editorial.add_argument("output", type=Path)
    editorial.add_argument("--cache", type=Path, required=True)
    editorial.add_argument("--decisions", type=Path)
    editorial.add_argument("--critique", type=Path)
    editorial.add_argument("--jobs", type=int, default=1)
    editorial.add_argument("--repairs", type=int, default=1)
    editorial.add_argument("--loop", action="store_true")
    editorial.add_argument("--lufs", type=float)
    editorial.add_argument("--receipt-file", type=Path)
    music_analyze_p = commands.add_parser("music-analyze")
    music_analyze_p.add_argument("--workspace", type=Path, required=True)
    music_analyze_p.add_argument("--audio", required=True)
    music_analyze_p.add_argument("--lyrics")
    music_analyze_p.add_argument("--fps", type=int, default=24)
    music_analyze_p.add_argument("--bpm-hint", type=float)
    music_analyze_p.add_argument("--normalized-out")
    music_analyze_p.add_argument("--out", required=True)
    music_analyze_p.receipt_exit_code = 1
    hybrid_render_p = commands.add_parser("hybrid-render")
    hybrid_render_p.add_argument("--workspace", type=Path, required=True)
    hybrid_render_p.add_argument("--job", required=True)
    hybrid_render_p.add_argument("--receipt", required=True)
    hybrid_render_p.receipt_exit_code = 1
    mv_eval_p = commands.add_parser("mv-eval", allow_abbrev=False)
    for flag in ("workspace", "bundle", "video", "out"):
        mv_eval_p.add_argument("--" + flag, required=True)
    mv_eval_p.receipt_exit_code = 1
    if _recognized_command(argv) in ("music-analyze", "hybrid-render", "mv-eval"):
        parser.receipt_exit_code = 1
    option_metadata = _option_metadata(commands.choices)
    raw_receipt = (None if _recognized_command(argv) == "mv-eval"
                   else _extract_receipt_path(argv, option_metadata))

    receipt_arg = raw_receipt
    if receipt_arg is not None:
        def write_argument_failure(message):
            command = _recognized_command(argv) or "cli"
            target = Path(receipt_arg)
            protected, owned = _argument_protection(argv, option_metadata)
            try:
                target = preflight_target(
                    target,
                    protected_paths=protected,
                    owned_directories=owned,
                )
                if not target.parent.is_dir():
                    return
                doc, _ = build_receipt(
                    command=command,
                    timer=timer,
                    error=ValueError(message),
                )
                write_receipt(
                    target,
                    doc,
                    protected_paths=protected,
                    owned_directories=owned,
                )
            except ReceiptWriteError as exc:
                print(f"receipt error: {exc}", file=sys.stderr)
            except (OSError, ValueError):
                pass
        parser.receipt_after_error = write_argument_failure
        parser.receipt_exit_code = 1
        for subparser in commands.choices.values():
            subparser.receipt_after_error = write_argument_failure
            subparser.receipt_exit_code = 1

    args = parser.parse_args(argv)
    if args.command == "mv-eval":
        from .mv_eval import evaluate
        try:
            record, code = evaluate(args.workspace, args.bundle, args.video, args.out)
        except (OSError, ValueError, ArithmeticError, RecursionError, subprocess.SubprocessError,
                EOFError, KeyError, IndexError, TypeError) as exc:
            parser.exit(1, f"mv-eval failed: {exc}\n")
        print(json.dumps({"record_id": record["record_id"], "exit_code": code,
                          "result": record["l0"]["result"], "out": args.out}))
        if code:
            parser.exit(code)
        return
    receipt_file = getattr(args, "receipt_file", None)
    protected_paths, owned_directories = _command_protection(args)
    if receipt_file is not None:
        try:
            preflight_target(
                receipt_file,
                protected_paths=protected_paths,
                owned_directories=owned_directories,
            )
        except ReceiptWriteError as exc:
            parser.exit(1, f"{args.command} failed: {exc}\n")

    inputs = []
    if hasattr(args, "project") and args.project is not None:
        add_input(inputs, args.project, "project")
        add_project_assets(inputs, args.project)
    if hasattr(args, "manifest") and args.manifest is not None:
        add_input(inputs, args.manifest, "manifest")
    if hasattr(args, "brief") and args.brief is not None:
        add_input(inputs, args.brief, "brief")
    if hasattr(args, "catalog") and args.catalog is not None:
        add_input(inputs, args.catalog, "catalog")
        add_catalog_assets(inputs, args.catalog)
    if hasattr(args, "movie") and args.movie is not None:
        add_input(inputs, args.movie, "movie")
    if hasattr(args, "decisions") and args.decisions is not None:
        add_input(inputs, args.decisions, "decisions")
    if hasattr(args, "critique") and args.critique is not None:
        add_input(inputs, args.critique, "critique")
    if hasattr(args, "preview") and args.preview is not None:
        add_input(inputs, args.preview, "preview")
    for role in ("voice", "music", "sfx"):
        if getattr(args, role, None) is not None:
            add_input(inputs, getattr(args, role), role)

    output_dir = getattr(args, "output", None)
    output_file = None
    cache_dir = getattr(args, "cache", None)
    if output_dir is not None and args.command in ("render", "verify", "review"):
        output_file = output_dir
        output_dir = None

    try:
        if args.command == "stop":
            from .studio import stop
            stop(args.workspace)
            if receipt_file is not None:
                doc, code = build_receipt(
                    command=args.command,
                    timer=timer,
                    result={"stopped": True},
                    inputs=inputs,
                    report=receipt_file,
                )
                write_receipt(
                    receipt_file,
                    doc,
                    protected_paths=protected_paths,
                    owned_directories=owned_directories,
                )
                if code:
                    parser.exit(code)
            return
        if args.command in ("serve", "mcp"):
            if not 1 <= args.port <= 65535:
                parser.error("port must be 1..65535")
            if args.command == "serve":
                from .studio import serve
                serve(args.workspace, args.port)
            else:
                from .client import StudioClient
                from .mcp import serve
                serve(StudioClient(port=args.port))
            return
        if args.command == "register":
            from .register import register
            tracks = {k: getattr(args, k) for k in ("voice", "music", "sfx") if getattr(args, k)}
            result = register(args.workspace, args.project, key=args.id, title=args.title,
                              category=args.category, preview=args.preview, tracks=tracks,
                              poster_frame=args.poster_frame)
        elif args.command == "direct":
            result = direct(args.brief, args.catalog, decisions=args.decisions)
        elif args.command == "produce":
            result = produce(args.brief, args.catalog, args.output, cache=args.cache,
                             decisions=args.decisions, jobs=args.jobs, repairs=args.repairs,
                             critique=args.critique)
        elif args.command == "plan":
            result = plan(args.project)
        elif args.command == "cast":
            result = resolve_cast(args.manifest, args.project)
        elif args.command == "status":
            result = status(args.project, cache=args.cache)
        elif args.command == "build":
            result = build(args.project, args.output, cache=args.cache, jobs=args.jobs)
        elif args.command == "inspect_take":
            from .inspect_take import inspect_take
            result = inspect_take(args.project, args.movie, args.output,
                                  loop=args.loop, lufs=args.lufs)
        elif args.command == "chapters":
            from .chapters import assemble
            result = assemble(args.manifest, args.output, cache=args.cache, jobs=args.jobs)
        elif args.command == "gallery":
            from .gallery import gallery as build_gallery
            result = build_gallery(args.output, args.only, frames=args.frames, jobs=args.jobs)
        elif args.command == "editorial":
            from .editorial import editorial as run_editorial
            result = run_editorial(args.brief, args.catalog, args.output, cache=args.cache,
                                   decisions=args.decisions, critique=args.critique,
                                   jobs=args.jobs, repairs=args.repairs,
                                   loop=args.loop, lufs=args.lufs)
        elif args.command == "music-analyze":
            from .music_analyze import analyze_music
            result = analyze_music(
                args.workspace,
                args.audio,
                args.out,
                lyrics_relpath=args.lyrics,
                normalized_relpath=args.normalized_out,
                fps=args.fps,
                bpm_hint=args.bpm_hint,
            )
        elif args.command == "hybrid-render":
            from .hybrid_render import hybrid_render
            result = hybrid_render(args.workspace, args.job, args.receipt)
            print(json.dumps(result, ensure_ascii=False))
            code = int(result["exit_code"])
            if code:
                parser.exit(code)
            return
        else:
            action = {"render": render, "verify": verify, "review": review}[args.command]
            result = action(args.project, args.output)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError,
            wave.Error, EOFError, ZeroDivisionError, KeyError, IndexError) as exc:
        if receipt_file is not None:
            try:
                doc, code = build_receipt(
                    command=args.command,
                    timer=timer,
                    inputs=inputs,
                    output_dir=output_dir,
                    output_file=output_file,
                    cache_dir=cache_dir,
                    report=receipt_file,
                    error=exc,
                )
                write_receipt(
                    receipt_file,
                    doc,
                    protected_paths=protected_paths,
                    owned_directories=owned_directories,
                )
            except (OSError, ValueError) as receipt_exc:
                parser.exit(1, f"{args.command} failed: {exc}; receipt failed: {receipt_exc}\n")
            parser.exit(code, f"{args.command} failed: {exc}\n")
        parser.exit(1, f"{args.command} failed: {exc}\n")
    if receipt_file is not None:
        try:
            doc, code = build_receipt(
                command=args.command,
                timer=timer,
                result=result,
                inputs=inputs,
                output_dir=output_dir,
                output_file=output_file,
                cache_dir=cache_dir,
                report=receipt_file,
            )
            write_receipt(
                receipt_file,
                doc,
                protected_paths=protected_paths,
                owned_directories=owned_directories,
            )
        except (OSError, ValueError) as exc:
            parser.exit(1, f"{args.command} failed: receipt could not be written: {exc}\n")
        print(json.dumps(result))
        if code:
            parser.exit(code)
        return
    print(json.dumps(result))
    if args.command in ("produce", "editorial") and result["state"] == "needs_review":
        parser.exit(2)


if __name__ == "__main__":
    main()
