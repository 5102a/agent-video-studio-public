"""Build an offline, sample-aligned speech track from a segmented script."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import wave
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from .cache import Cache, file_hash, new_project
from .media import _clock
from .project import _asset_path, _caption, _fields, _id, _number, _object
from .tools import launch

RATE = 48000
PER_MS = RATE // 1000
BRIDGE = Path(__file__).resolve().with_name("voice.ps1")


@dataclass(frozen=True)
class Provider:
    fingerprint: str
    synthesize: Callable[[str, str, int, Path], None]
    voice_fingerprint: Callable[[str], str] | None = None


def _winrt_voice():
    voice = os.environ.get("AVS_WINRT_VOICE_ID", "").strip()
    if not voice:
        raise ValueError("winrt requires AVS_WINRT_VOICE_ID in the local environment")
    return voice


def _winrt_voice_fingerprint(_voice):
    return hashlib.sha256(_winrt_voice().encode("utf-8")).hexdigest()


def _windows(provider, text, voice, rate, path):
    if os.name != "nt":
        raise ValueError(f"{provider} requires Windows and an installed voice")
    request = path.with_suffix(".json")
    data = {"provider": provider, "text": text, "voice": voice, "rate": rate}
    if provider == "winrt":
        data["voiceId"] = _winrt_voice()
    request.write_text(json.dumps(data), encoding="utf-8")
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    launch([exe, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
            "-File", BRIDGE, "-Request", request, "-OutputPath", path], timeout=45)


def _recording(script, name):
    _asset_path(name, "audio")
    path = (script.parent / name).resolve(strict=True)
    if not path.is_relative_to(script.parent) or not path.is_file():
        raise ValueError("recording must be inside the script directory")
    return path


def _parse(script, providers):
    with script.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("speech script exceeds 1 MiB")
    doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object)
    _fields(doc, {"version", "duration_ms", "roles", "segments"}, set(), "speech")
    _number(doc["version"], 1, 1, "version")
    duration = _number(doc["duration_ms"], 1, 1800000, "duration_ms")
    roles = doc["roles"]
    if not isinstance(roles, dict) or not 1 <= len(roles) <= 128:
        raise ValueError("expected 1..128 roles")
    for name, role in roles.items():
        _fields(role, {"provider"}, {"voice", "rate"}, _id(name))
        provider = _id(role["provider"])
        if provider == "recording":
            _fields(role, {"provider"}, set(), name)
        elif provider in providers:
            _caption(role.get("voice"), name)
            if provider == "winrt":
                _winrt_voice()
            _number(role.setdefault("rate", 0), -10, 10, "rate")
        else:
            raise ValueError(f"{name}: unknown speech provider {provider}")
    lines = doc["segments"]
    if not isinstance(lines, list) or not 1 <= len(lines) <= 1024:
        raise ValueError("expected 1..1024 segments")
    seen = set()
    previous = -1
    for line in lines:
        required = {"id", "role", "text", "start_ms"}
        _fields(line, required, {"end_ms", "path"}, "segment")
        key = _id(line["id"])
        if key in seen or _id(line["role"]) not in roles:
            raise ValueError(f"{key}: duplicate segment or unknown role")
        seen.add(key)
        _caption(line["text"], key)
        previous = _number(line["start_ms"], previous + 1, duration - 1, key)
        if roles[line["role"]]["provider"] == "recording":
            _recording(script, line.get("path"))
        elif "path" in line:
            raise ValueError(f"{key}: only recordings take a path")
    for i, line in enumerate(lines):
        limit = lines[i+1]["start_ms"] if i+1 < len(lines) else duration
        _number(line.setdefault("end_ms", limit), line["start_ms"] + 1, limit, line["id"])
    return doc, hashlib.sha256(raw).hexdigest()


def _read(path):
    if not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("expected a local WAV up to 64 MiB")
    with path.open("rb") as stream:
        header = stream.read(12)
        if int.from_bytes(header[4:8], "little") + 8 != path.stat().st_size:
            raise ValueError("invalid WAV length")
        stream.seek(0)
        with wave.open(stream, "rb") as sound:
            channels, width, rate, count = sound.getparams()[:4]
            if channels not in (1, 2) or width != 2 or not 8000 <= rate <= 96000:
                raise ValueError("expected mono/stereo PCM16 WAV at 8..96 kHz")
            if not 0 < count <= 120 * rate:
                raise ValueError("expected a nonempty WAV of at most 120 seconds")
            data = sound.readframes(count + 1)
            if len(data) != count * channels * width or not data.strip(b"\0"):
                raise ValueError("incomplete or silent speech")
    return data, channels, rate


def _write(path, data):
    with path.open("xb") as stream, wave.open(stream, "wb") as sound:
        sound.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        sound.writeframes(data)


def _recordings(script, doc):
    sources = {}
    for line in doc["segments"]:
        if "path" in line and line["path"] not in sources:
            path = _recording(script, line["path"])
            sources[line["path"]] = (path, file_hash(path))
    return sources


def _segment(script, recordings, line, role, providers, cache, ffmpeg):
    provider = role["provider"]
    voice_key = None
    if provider == "recording":
        recording, fingerprint = recordings[line["path"]]
        if _recording(script, line["path"]) != recording:
            raise ValueError("recording changed during production")
    else:
        adapter = providers[provider]
        fingerprint = adapter.fingerprint
        if adapter.voice_fingerprint is not None:
            voice_key = adapter.voice_fingerprint(role["voice"])
            if not isinstance(voice_key, str) or not voice_key.strip():
                raise ValueError(f"{line['id']}: invalid voice fingerprint")
    signature = {"speech": 1, "role": role, "text": line["text"],
                 "fingerprint": fingerprint, "ffmpeg": ffmpeg, "sample_rate": RATE}
    # Legacy custom keys with a colon might also describe an engine/voice pair.
    if voice_key is not None or (provider not in ("recording", "sapi", "winrt")
                                 and ":" in fingerprint):
        signature["voice_fingerprint"] = voice_key

    def produce(target):
        source = target.parent / "source.wav"
        if provider == "recording":
            source = recording
        else:
            providers[provider].synthesize(line["text"], role["voice"], role["rate"], source)
        data, channels, rate = _read(source)
        if provider == "recording" and file_hash(source) != fingerprint:
            raise ValueError("recording changed during production")
        if (channels, rate) != (1, RATE):
            raw = target.parent / "input.pcm"
            raw.write_bytes(data)
            converted = target.parent / "output.pcm"
            launch(["ffmpeg", "-v", "error", "-n", "-nostdin", "-xerror",
                    "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", raw,
                    "-ar", str(RATE), "-ac", "1", "-f", "s16le", converted], timeout=60)
            data = converted.read_bytes()
        _write(target, data)
        _read(target)

    artifact = cache.run(signature, ".wav", produce)
    pcm, channels, rate = _read(artifact.path)
    if (channels, rate) != (1, RATE) or file_hash(artifact.path) != artifact.digest:
        raise ValueError("invalid speech cache artifact")
    start = line["start_ms"] * PER_MS
    end = start + len(pcm) // 2
    if end > line["end_ms"] * PER_MS:
        raise ValueError(f"{line['id']}: speech needs {(end-start)/PER_MS:.3f} ms, "
                         f"only {line['end_ms']-line['start_ms']} ms available")
    receipt = dict(line, provider=provider, fingerprint=fingerprint, settings=role,
                   start_sample=start, end_sample=end, deadline_ms=line["end_ms"],
                   end_ms=(end + PER_MS - 1) // PER_MS, key=artifact.key,
                   state=artifact.state, sha256=artifact.digest)
    if voice_key is not None:
        receipt["fingerprint"] = f"{fingerprint}:{voice_key}"
        receipt["voice_fingerprint"] = voice_key
    return pcm, receipt


def narrate(script, output, cache, *, providers=None):
    """Return the same JSON-compatible receipt written beside the track."""
    return _narrate(script, output, cache, providers=providers)


def _narrate(script, output, cache, *, providers, expected_digest=None):
    registry = dict(providers or {})
    for name, provider in registry.items():
        if (_id(name) in ("recording", "sapi", "winrt") or not isinstance(provider, Provider)
                or not isinstance(provider.fingerprint, str) or not provider.fingerprint.strip()
                or (provider.voice_fingerprint is not None
                    and not callable(provider.voice_fingerprint))):
            raise ValueError(f"invalid or reserved provider: {name}")
    windows = sys.getwindowsversion() if os.name == "nt" else "unsupported"
    fingerprint = f"{windows}:{file_hash(BRIDGE)}"
    registry["sapi"] = Provider(fingerprint, partial(_windows, "sapi"))
    registry["winrt"] = Provider(fingerprint, partial(_windows, "winrt"),
                                 _winrt_voice_fingerprint)
    script = Path(script).resolve(strict=True)
    doc, digest = _parse(script, registry)
    if expected_digest is not None and digest != expected_digest:
        raise ValueError("script changed during voice selection")
    store = Cache(cache)
    samples = doc["duration_ms"] * PER_MS
    with new_project(output, cache) as stage:
        recordings = _recordings(script, doc)
        ffmpeg = launch(["ffmpeg", "-version"], timeout=15).splitlines()[0]
        track = stage / "narration.wav"
        subtitles = stage / "narration.srt"
        entries, cues = [], []
        cursor = 0
        with track.open("xb") as stream, wave.open(stream, "wb") as sound:
            sound.setparams((1, 2, RATE, samples, "NONE", "not compressed"))
            for i, line in enumerate(doc["segments"], 1):
                role = doc["roles"][line["role"]]
                pcm, entry = _segment(script, recordings, line, role, registry, store, ffmpeg)
                sound.writeframesraw(bytes((entry["start_sample"] - cursor) * 2))
                sound.writeframesraw(pcm)
                cursor = entry["end_sample"]
                entries.append(entry)
                start, end = _clock(entry["start_ms"], 1000), _clock(entry["end_ms"], 1000)
                cues.append(f"{i}\n{start} --> {end}\n{line['text']}\n\n")
            sound.writeframesraw(bytes((samples - cursor) * 2))
        subtitles.write_text("".join(cues), encoding="utf-8", newline="\n")
        receipt = {"version": 1, "script_sha256": digest, "duration_ms": doc["duration_ms"],
                       "sample_rate": RATE, "samples": samples, "segments": entries, "ffmpeg": ffmpeg,
                       "files": {p.name: file_hash(p) for p in (track, subtitles)}}
        (stage / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2)
                                            + "\n", encoding="utf-8")
        if _recordings(script, doc) != recordings:
            raise ValueError("recording changed during production")
        if file_hash(script) != digest or track.stat().st_size != 44 + samples * 2:
            raise ValueError("script changed or track length mismatch")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    try:
        print(json.dumps(narrate(**vars(parser.parse_args()))))
    except (OSError, ValueError, wave.Error, EOFError, RecursionError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"narrate: {exc}\n")


if __name__ == "__main__":
    main()
