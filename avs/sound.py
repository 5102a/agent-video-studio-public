"""Mix a local score or recorded stems into a new AVS soundtrack."""

import argparse
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import wave
from array import array
from pathlib import Path

from . import budget
from .media import _hashes, _run
from .project import _asset_path, _fields, _longform, _number, _object

RATE = 48000
RAW = ("-f", "f32le", "-ar", str(RATE), "-ac", "2")
KINDS = ("kick", "snare", "hat", "click", "note", "pluck", "ambient", "bass", "keys", "bell", "pad")
MAX_SECONDS = 1800
LONGFORM_MAX_SECONDS = 3600


def _real(value, lo, hi, name):
    if type(value) not in (float, int) or not lo <= value <= hi:
        raise ValueError(f"{name} must be in {lo}..{hi}")
    return float(value)


def _samples(seconds, limit=MAX_SECONDS):
    if type(limit) not in (int, float) or not 0 < limit <= LONGFORM_MAX_SECONDS:
        raise ValueError("invalid sample limit")
    return round(RATE * _real(seconds, 0, limit, "seconds"))


def _gain(obj):
    return 10 ** (_real(obj.get("gain_db", 0), -96, 24, "gain_db") / 20)


def _synth(kind, count, note, rng):
    """A sine sweep, noise percussion and additive instruments with short de-click ramps."""
    freq = 440 * 2 ** ((note - 69) / 12)
    last = 0
    for i in range(count):
        t = i / RATE
        phase = math.tau * freq * t
        if kind == "kick":
            x = math.sin(math.tau * (49*t + 4*(1-math.exp(-38*t)))) * math.exp(-12*t)
        elif kind in ("hat", "snare", "ambient"):
            noise = rng.uniform(-1, 1)
            if kind == "hat":
                x = (noise - last) * 0.5 * math.exp(-48*t)
                last = noise
            elif kind == "snare":
                x = (0.68*noise + 0.32*math.sin(1194*t)) * math.exp(-18*t)
            else:
                last = 0.97*last + 0.03*noise
                x = last * (1 + 0.4*math.sin(2*t))
        elif kind == "click":
            x = math.sin(math.tau * 1600 * t) * math.exp(-200*t)
        elif kind == "bass":
            x = math.tanh(1.4 * math.sin(phase) + .25 * math.sin(phase*2)) * math.exp(-2*t)
        elif kind == "keys":
            x = sum(math.sin(phase * h) * math.exp(-1.2 * h * t) / h**1.7
                    for h in (1, 2, 3, 4)) * .62
        elif kind == "bell":
            x = math.sin(phase + 2.5 * math.exp(-8*t) * math.sin(phase*2.7)) * math.exp(-4*t)
        elif kind == "pad":
            x = .28 * sum(math.sin(phase * h) for h in (.997, 1, 1.003)) * min(1, t * 5)
        elif kind == "pluck":
            x = (0.65*math.sin(phase) + 0.25*math.sin(2*phase)*math.exp(-4*t)
                 + 0.10*math.sin(3*phase)*math.exp(-12*t)) * math.exp(-5*t)
        else:
            x = (0.78*math.sin(phase) + 0.22*math.sin(phase*2.002)) * math.exp(-0.7*t)
        attack = 24 if kind in ("click", "hat", "kick", "snare") else 240
        yield x * min(1, i/attack, (count-1-i)/960)


def _score(events, path, available, bpm, rng, voice, *, limit=MAX_SECONDS):
    if not isinstance(events, list) or not 1 <= len(events) <= 4096:
        raise ValueError("expected 1..4096 events")
    beat_limit = max(9000, math.ceil(limit * bpm / 60))
    # Write only one second of overlapping events at a time.
    pending = []
    for event in events:
        _fields(event, {"kind", "duration"}, {"start", "beat", "note", "gain_db"}, "event")
        if "start" in event and "beat" in event:
            raise ValueError("use start or beat")
        start = (_samples(_real(event["beat"], 0, beat_limit, "beat") * 60 / bpm,
                          limit=limit)
                 if "beat" in event else _samples(event.get("start", 0), limit=limit))
        count = _samples(event["duration"], limit=limit)
        kind = event["kind"]
        if kind not in KINDS or count < 3 or start >= available:
            raise ValueError("invalid event kind or timing")
        if voice and start + count > available:
            raise ValueError("voice exceeds mix duration")
        note = _number(event.get("note", 60), 0, 120, "note")
        source = _synth(kind, count, note, random.Random(rng.getrandbits(64)))
        pending.append((start, start + count, _gain(event), source))
    size = min(available, max(end for _, end, _, _ in pending))
    zeros = bytes(RATE * 8)
    with path.open("xb") as out:
        for pos in range(0, size, RATE):
            length = min(RATE, size - pos)
            active = [item for item in pending if item[0] < pos + length and item[1] > pos]
            if not active:
                out.write(zeros if length == RATE else zeros[:length * 8])
                continue
            buf = array("f", [0]) * (length * 2)
            for start, end, gain, source in active:
                for i in range(max(0, start-pos), min(length, end-pos)):
                    buf[2*i] = buf[2*i+1] = buf[2*i] + gain * next(source)
            if sys.byteorder != "little":
                buf.byteswap()
            buf.tofile(out)
    return size


def _local(root, name):
    if not isinstance(name, str) or Path(name).suffix.lower() not in (".wav", ".flac", ".mp3"):
        raise ValueError("expected a WAV, FLAC or MP3 file")
    _asset_path(name.rsplit(".", 1)[0] + ".wav", "audio")
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("expected a regular file inside the manifest directory")
    return path


def _decode(source, target, available, voice):
    # Decode one extra sample so even a tiny voice overrun is detectable.
    _run("ffmpeg", "-nostdin", "-n", "-xerror", "-protocol_whitelist", "file",
         "-f", source.suffix[1:].lower(), "-i", source, "-map", "0:a:0",
         "-af", f"aresample={RATE},atrim=end_sample={available+1}", *RAW, target)
    size = target.stat().st_size // 8
    if not size:
        raise ValueError("empty audio track")
    if voice and size > available:
        raise ValueError("voice exceeds mix duration")
    return min(size, available)


def _bus(labels, name):
    return "".join(labels) + f"amix=inputs={len(labels)}:normalize=0[{name}]"


def _render(doc, paths, folder, total, lufs, peak, *, limit=MAX_SECONDS):
    rng = random.Random(_number(doc.get("seed", 0), 0, 2**32-1, "seed"))
    bpm = _real(doc.get("bpm", 120), 20, 300, "bpm")
    duck = _real(doc.get("duck_db", -10), -48, 0, "duck_db")
    inputs, filters = [], []
    buses = {"music": [], "voice": [], "sfx": []}
    for index, track in enumerate(doc["tracks"]):
        role = track["role"]
        start = _samples(track.get("start", 0), limit=limit)
        if role not in tuple(buses) or start >= total:
            raise ValueError("invalid track role or start")
        raw = folder / f"{index}.raw"
        if "events" in track:
            size = _score(track["events"], raw, total-start, bpm, rng, role == "voice",
                          limit=limit)
        else:
            size = _decode(paths[index], raw, total-start, role == "voice")
        inputs.extend([*RAW, "-i", raw])
        chain = [f"atrim=end_sample={size}", f"volume={_gain(track)}"]
        for key, kind in (("fade_in", "in"), ("fade_out", "out")):
            length = _samples(track.get(key, 0), limit=limit)
            if length > size:
                raise ValueError(f"{key} exceeds track length")
            if length:
                offset = 0 if kind == "in" else size-length
                chain.append(f"afade=t={kind}:ss={offset}:ns={length}")
        room = _real(track.get("room", 0), 0, 1, "room")
        if room:
            # Fixed short reflections stay inside the requested program duration.
            chain.append(f"aecho=1:0.85:23|41|67|101:{.28*room}|{.18*room}|{.12*room}|{.07*room}")
        chain.extend([f"adelay={start}S:all=1", f"apad=whole_len={total}"])
        filters.append(f"[{index}:a]" + ",".join(chain) + f"[t{index}]")
        buses[role].append(f"[t{index}]")
    labels = []
    for role, tracks in buses.items():
        if tracks:
            filters.append(_bus(tracks, role))
            labels.append(f"[{role}]")
    if duck and buses["music"] and buses["voice"]:
        filters.append("[voice]asplit[v][key]")
        filters.append("[music][key]sidechaincompress=threshold=0.01:ratio=12:"
                       f"attack=8:release=260:mix={1-10**(duck/20)}[bed]")
        labels = ["[bed]", "[v]"] + (["[sfx]"] if buses["sfx"] else [])
    filters.append(_bus(labels, "sum"))
    # loudnorm can negotiate 192 kHz upstream through the sidechain graph.
    # Keep all offsets and sample-count trims on the original 48 kHz clock.
    filters.append(f"[sum]aformat=sample_rates={RATE},atrim=end_sample={total}[out]")
    mixed = folder / "mixed.raw"
    _run("ffmpeg", "-nostdin", "-n", "-xerror", *inputs, "-filter_complex",
         ";".join(filters), "-map", "[out]", *RAW, mixed)
    if mixed.stat().st_size != total * 8:
        raise ValueError("unexpected length before mastering")
    if lufs is not None:
        master = folder / "master.raw"
        _run("ffmpeg", "-nostdin", "-n", "-xerror", *RAW, "-i", mixed, "-af",
             f"loudnorm=I={lufs}:TP={max(-9, peak)}:LRA=11,aresample={RATE}",
             *RAW, master)
        if abs(master.stat().st_size - total * 8) > 8:
            raise ValueError("unexpected length after mastering")
        with master.open("r+b") as stream:
            stream.truncate(total * 8)
        return master
    return mixed


def _peak(read, code):
    peak = 0
    while data := read(512 * 1024):
        values = array(code, data)
        if sys.byteorder != "little":
            values.byteswap()
        peak = max(peak, max(values), -min(values))
    return peak


def mix(manifest: Path, output: Path, *, longform=False) -> dict:
    """Mix one validated score and publish only after checking the PCM output.

    The composite disk/memory start gate always runs before temporary files or
    FFmpeg work; a shortfall or an unsafe (symlink/junction/reparse) output path
    raises BudgetError. Audio-only mixes pass their real duration with a minimal
    one-frame video envelope.
    """
    longform = _longform(longform)
    limit = LONGFORM_MAX_SECONDS if longform else MAX_SECONDS
    manifest, output = Path(manifest).resolve(strict=True), Path(output)
    if output.suffix.lower() != ".wav" or os.path.lexists(output):
        raise ValueError("choose a fresh .wav output")
    with manifest.open("rb") as stream:
        data = stream.read(1024*1024 + 1)
    if len(data) > 1024*1024:
        raise ValueError("manifest exceeds 1 MiB")
    doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_object)
    _fields(doc, {"version", "duration", "tracks"},
            {"bpm", "seed", "duck_db", "peak_db", "lufs"}, "score")
    _number(doc["version"], 1, 1, "version")
    total = _samples(doc["duration"], limit=limit)
    tracks = doc["tracks"]
    if not total or not isinstance(tracks, list) or not 1 <= len(tracks) <= 32:
        raise ValueError("expected positive duration and 1..32 tracks")
    peak = _real(doc.get("peak_db", -1), -24, 0, "peak_db")
    lufs = _real(doc["lufs"], -50, -5, "lufs") if "lufs" in doc else None
    paths = {}
    for index, track in enumerate(tracks):
        _fields(track, {"role"}, {"path", "events", "start", "gain_db", "fade_in", "fade_out", "room"},
                f"track {index}")
        if ("path" in track) == ("events" in track):
            raise ValueError("provide either path or events")
        if "path" in track:
            paths[index] = _local(manifest.parent, track["path"])
    budget.require_start_budget(
        budget.existing_budget_anchor(output),
        width=2, height=2, fps=1, frames=1,
        audio_seconds=doc["duration"], jobs=1, cache_enabled=False,
        stage="sound mix",
    )
    hashes = _hashes(paths)
    temporary_float_bytes = (len(tracks) + 1 + (1 if lufs is not None else 0)) * total * 8
    with tempfile.TemporaryDirectory(dir=output.parent.resolve()) as directory:
        folder = Path(directory)
        mixed = _render(doc, paths, folder, total, lufs, peak, limit=limit)
        if mixed.stat().st_size != total * 8:
            raise ValueError("unexpected mix length")
        with mixed.open("rb") as stream:
            level = _peak(stream.read, "f")
        # Leave a quantization step of headroom. Never boost unless LUFS was requested.
        ceiling = (math.floor(32768 * 10 ** (peak / 20)) - 1) / 32768
        gain = min(1, ceiling / level) if level else 1
        take = folder / "mix.wav"
        _run("ffmpeg", "-nostdin", "-n", "-xerror", *RAW, "-i", mixed,
             "-af", f"volume={gain}", "-c:a", "pcm_s16le", take)
        with wave.open(str(take), "rb") as sound:
            if sound.getparams()[:4] != (2, 2, RATE, total):
                raise ValueError("unexpected PCM format or length")
            level = _peak(sound.readframes, "h") / 32768
        if level > 10 ** (peak / 20):
            raise ValueError("mix exceeds peak ceiling")
        if _hashes(paths) != hashes or manifest.read_bytes() != data:
            raise ValueError("source changed during mix")
        os.link(take, output)
    receipt = {"output": str(output), "duration": total / RATE, "sample_rate": RATE,
               "channels": 2, "frames": total, "tracks": len(tracks), "lufs": lufs,
               "peak_db": round(20*math.log10(level), 4) if level else None}
    if longform:
        receipt.update(longform=True, temporary_float_bytes_upper_bound=temporary_float_bytes)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--longform", action="store_true",
                        help="allow duration up to 3600 seconds and report temp-space budget")
    args = parser.parse_args()
    try:
        result = mix(args.manifest, args.output, longform=args.longform)
        if args.longform:
            gib = result["temporary_float_bytes_upper_bound"] / (1024 ** 3)
            print(f"mix: longform temporary float files may need about {gib:.2f} GiB; "
                  "leave sufficient free space in the output directory.", file=sys.stderr)
        print(json.dumps(result))
    except (ValueError, OSError, subprocess.TimeoutExpired, wave.Error, EOFError) as exc:
        parser.exit(1, f"mix: {exc}\n")
