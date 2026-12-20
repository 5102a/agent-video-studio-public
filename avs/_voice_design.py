"""Offline text-to-voice auditions. Only the launcher selects a local model."""

import json
import os
import random
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

from ._voice_engine import _offline
from .cache import file_hash
from .director import _read
from .voices import _actors, instruction, load_bank

SETTINGS = {"max_new_tokens": 282, "temperature": .84, "subtalker_temperature": .82,
            "top_p": .95, "subtalker_top_p": .98, "top_k": 50}


def _qwen(model, actors, stage):
    """Use text descriptions only. No speaker, reference audio or remote model IDs."""
    files = ("model.safetensors", "config.json", "vocab.json", "tokenizer_config.json",
             "merges.txt", "generation_config.json", "preprocessor_config.json",
             "speech_tokenizer/config.json", "speech_tokenizer/model.safetensors",
             "speech_tokenizer/preprocessor_config.json")
    if _read(model / "config.json").get("tts_model_type") != "voice_design":
        raise ValueError("choose a local Qwen3-TTS VoiceDesign model")
    hashes = {key: file_hash(model / key) for key in files}

    import numpy as np
    import soundfile
    import torch
    from qwen_tts import Qwen3TTSModel

    if not torch.cuda.is_available():
        raise ValueError("VoiceDesign requires a local CUDA environment")
    torch.set_num_threads(2)
    engine = Qwen3TTSModel.from_pretrained(str(model), device_map="cuda:0", dtype=torch.bfloat16,
                                          attn_implementation="sdpa", local_files_only=True,
                                          use_safetensors=True)
    for row in actors:
        seed = row["seed"]
        random.seed(seed)
        torch.manual_seed(seed)
        np.random.seed(seed)
        with torch.inference_mode():
            waves, rate = engine.generate_voice_design(text=row["script"], language="Chinese",
                                                        instruct=instruction(row["profile"]),
                                                        **SETTINGS)
        samples = np.asarray(waves[0], dtype="float32")
        if (rate != 24000 or samples.ndim != 1 or not samples.size or not np.isfinite(samples).all()
                or np.max(np.abs(samples)) >= 1):
            raise ValueError(f"{row['id']}: invalid or overloaded voice take")
        soundfile.write(stage / (row["id"] + ".wav"), samples, rate, subtype="PCM_16")
    return {"model_files": hashes, "language": "Chinese", "settings": SETTINGS,
            "dtype": "bfloat16", "attention": "sdpa",
            "packages": {n: version(n) for n in ("qwen-tts", "torch", "transformers")}}


def design(model, brief, output, only=None, *, generate=_qwen):
    """Publish a new bank only after checking every rendered reference."""
    if os.path.lexists(output):
        raise FileExistsError("choose a fresh voice directory")
    rows = _actors(brief, recorded=False)
    if only is not None and only not in rows:
        raise ValueError(f"unknown actor: {only}")
    actors = [rows[only]] if only else list(rows.values())
    output = Path(output).absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "bank"
        stage.mkdir()
        provenance = generate(model, actors, stage)
        manifest = {"version": 1, "source": "qwen3-tts-voice-design", "actors": []}
        provenance["directions"] = {}
        for row in actors:
            key = row["id"]
            provenance["directions"][key] = instruction(row["profile"])
            digest = file_hash(stage / (key + ".wav"))
            manifest["actors"].append(dict(row, sha256=digest))
        for filename, doc in (("cast.json", manifest), ("design.json", provenance)):
            with (stage / filename).open("x", encoding="utf-8", newline="\n") as out:
                json.dump(doc, out, ensure_ascii=False, indent=2)
                out.write("\n")
        load_bank(stage)
        if os.path.lexists(output):
            raise FileExistsError(output)
        stage.rename(output)


if __name__ == "__main__":
    _offline()
    model, script, output, only = sys.argv[1:]
    design(Path(model), Path(script), Path(output), only or None)
