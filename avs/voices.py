"""Use an audited local voice bank with the AVS speech timeline."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

from .cache import file_hash
from .director import _read
from .narrate import Provider, _narrate, _parse
from .narrate import _read as read_wave
from .project import _asset_path, _caption, _fields, _id, _number
from .tools import launch


def instruction(profile):
    """Turn a creator profile into a spoken-voice direction."""
    required = {"category", "name", "appearance_brief", "voice"}
    _fields(profile, required, {"description"}, "profile")
    if profile["category"] != "person":
        raise ValueError("expected a person profile")
    voice = profile["voice"]
    _fields(voice, {"timbre", "range", "style_tags"}, set(), "voice")
    tags = voice["style_tags"]
    if not isinstance(tags, list) or not 1 <= len(tags) <= 12:
        raise ValueError("expected 1..12 style tags")
    for text, size in [(profile["name"], 100), (profile["appearance_brief"], 200),
                       (voice["timbre"], 200), (voice["range"], 200),
                       *((tag, 40) for tag in tags)]:
        _caption(text, "voice profile")
        if len(text) > size:
            raise ValueError("voice field too long")
    if "description" in profile:
        _caption(profile["description"], "description")
    return (f"人物：{profile['appearance_brief']}。音色：{voice['timbre']}。"
            f"音域：{voice['range']}。声音风格：{'、'.join(tags)}。"
            "用自然、清晰的普通话说话，语气贴合人物。")


def reference(bank, row):
    """Resolve only the fixed, fingerprinted local WAV for this ID."""
    name = _id(row["id"]) + ".wav"
    _asset_path(name, "audio")
    root = Path(bank).resolve(strict=True)
    path = root / name
    if path.resolve(strict=True) != path or path.is_symlink() or not path.is_file():
        raise ValueError(f"{name}: expected an unredirected local reference")
    if path.stat().st_size > 8 * 1024 * 1024 or file_hash(path) != row["sha256"]:
        raise ValueError(f"{name}: reference digest or size mismatch")
    return path


def _actors(manifest, *, recorded):
    spec = _read(manifest)
    _fields(spec, {"version", "source", "actors"}, set(), "voice bank")
    _number(spec["version"], 1, 1, "version")
    actors = spec["actors"]
    if (spec["source"] != "qwen3-tts-voice-design" or not isinstance(actors, list)
            or not 1 <= len(actors) <= 128):
        raise ValueError("expected 1..128 VoiceDesign actors")
    fields = {"id", "profile", "scene", "note", "script", "seed"}
    if recorded:
        fields.add("sha256")
    result = {}
    used = set()
    for row in actors:
        _fields(row, fields, set(), "actor")
        key = _id(row["id"])
        _asset_path(key + ".wav", "audio")
        if key.lower() in used:
            raise ValueError(f"duplicate actor: {key}")
        used.add(key.lower())
        instruction(row["profile"])
        for name in ("scene", "note", "script"):
            _caption(row[name], name)
        _number(row["seed"], 0, 2**31 - 1, "seed")
        if recorded and (not isinstance(row["sha256"], str)
                         or not re.fullmatch("[0-9a-f]{64}", row["sha256"])):
            raise ValueError("invalid voice digest")
        result[key] = row
    return result


def load_bank(bank):
    """Check the complete cast without importing GPU libraries."""
    bank = Path(bank).resolve(strict=True)
    manifest = bank / "cast.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("expected a local cast.json")
    actors = _actors(manifest, recorded=True)
    for key, row in actors.items():
        data, channels, rate = read_wave(reference(bank, row))
        if channels != 1 or rate != 24000 or not 2 * rate <= len(data) // 2 <= 15 * rate:
            raise ValueError(f"{key}: use 2..15 seconds of mono 24 kHz PCM16")
    return actors


def record(script, output, cache, *, bank, engine, take=1):
    """Route cast IDs to a trusted, lazy renderer without exposing paths to scene data."""
    _number(take, 1, 2**31 - 1, "take")
    actors = load_bank(bank)
    script = Path(script).resolve(strict=True)
    doc, digest = _parse(script, {"cast", "winrt", "sapi"})
    selected = {r["voice"] for r in doc["roles"].values() if r["provider"] == "cast"}
    if not selected or not selected <= actors.keys():
        raise ValueError(f"choose one or more cast voices from {', '.join(actors)}")
    identity = f"{engine.fingerprint}:take-{take}"

    def identify(voice):
        if voice not in selected:
            raise ValueError("unexpected cast change")
        # A different actor joining a scene must not invalidate the returning speaker.
        key = json.dumps({voice: actors[voice]["sha256"]}, sort_keys=True).encode()
        return "refs-" + hashlib.sha256(key).hexdigest()

    def speak(text, voice, rate, dest):
        path = reference(bank, actors[voice])
        engine.write(text, path, rate, take, dest)
        reference(bank, actors[voice])

    return _narrate(script, output, cache, providers={"cast": Provider(identity, speak, identify)},
                    expected_digest=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("list", help="validate the bank and list actors")
    show.add_argument("bank", type=Path)
    design = commands.add_parser("design", help="create original reference voices from text")
    design.add_argument("brief", type=Path)
    design.add_argument("output", type=Path)
    design.add_argument("--model", required=True, type=Path)
    design.add_argument("--python", type=Path, default=Path(sys.executable))
    design.add_argument("--only", help="audition only this actor ID")
    speak = commands.add_parser("speak", help="record a new local narration take")
    speak.add_argument("script", type=Path)
    speak.add_argument("output", type=Path)
    for flag in ("bank", "cache", "comfy"):
        speak.add_argument("--" + flag, required=True, type=Path)
    speak.add_argument("--python", type=Path, default=Path(sys.executable))
    speak.add_argument("--take", type=int, default=1)
    args = parser.parse_args()
    try:
        if args.command == "list":
            actors = load_bank(args.bank)
            print(json.dumps([{"voice": key, "name": a["profile"]["name"], "scene": a["scene"],
                               "note": a["note"]} for key, a in actors.items()]))
            return
        if args.command == "design":
            if args.only is not None:
                _id(args.only)
            launch([args.python.resolve(strict=True), "-B", "-u", "-X", "utf8", "-m",
                    "avs._voice_design", args.model.resolve(strict=True),
                    args.brief.resolve(strict=True), args.output.absolute(), args.only or ""],
                   timeout=900)
            print(json.dumps(list(load_bank(args.output))))
            return
        _number(args.take, 1, 2**31 - 1, "take")
        # Only the operator selects the interpreter and installed engine. Model imports,
        # per-take RNG and offline policy stay in the bounded worker, including on Windows.
        launch([args.python.resolve(strict=True), "-B", "-u", "-X", "utf8", "-m",
                "avs._voice_engine", args.comfy.resolve(strict=True), args.bank.resolve(strict=True),
                args.script.resolve(strict=True), args.output.absolute(), args.cache.absolute(),
                str(args.take)], timeout=900)
        print(json.dumps(json.loads((args.output / "receipt.json").read_text("utf-8"))))
    except (ValueError, OSError, EOFError, wave.Error, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"voices: {exc}\n")


if __name__ == "__main__":
    main()
