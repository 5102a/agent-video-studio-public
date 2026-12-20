"""Private, bounded IndexTTS 2.5 worker. Use python -m avs.voices to launch."""

import hashlib
import importlib.metadata
import os
import random
import subprocess
import sys
import wave
from pathlib import Path

from .cache import file_hash
from .voices import record


def _offline():
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", MODELSCOPE_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", DO_NOT_TRACK="1", TOKENIZERS_PARALLELISM="false",
                      PYTHONIOENCODING="utf-8", OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="1")

    def local_only(event, args):
        if event == "socket.connect":
            raise RuntimeError("offline voice worker cannot connect to a service")

    sys.addaudithook(local_only)
    if os.name == "nt":
        # This isolated process also hosts dependencies with their own startup probes.
        class HiddenProcess(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
                super().__init__(*args, **kwargs)

        subprocess.Popen = HiddenProcess


class IndexVoice:
    """ComfyUI-Index-TTS installation, imported once on the first cache miss."""

    def __init__(self, comfy):
        self.code = comfy / "custom_nodes/ComfyUI-Index-TTS"
        self.models = comfy / "models"
        self.model = None

    @property
    def fingerprint(self):
        # Bind the cache to the actual local files, not a directory or model label.
        model = self.models / "IndexTTS-2.5"
        required = [
            "config.yaml", "feat1.pt", "feat2.pt", "codec.pth", "gpt.pth", "s2mel.pth",
            "multilingual_zh_ja_yue_char_del.tiktoken", "wav2vec2bert_stats.pt",
            "campplus_cn_common.bin", "w2v-bert-2.0/config.json",
            "w2v-bert-2.0/preprocessor_config.json", "w2v-bert-2.0/model.safetensors",
            "bigvgan/config.json", "bigvgan/bigvgan_generator.pt",
        ]
        if (model / "glossary.yaml").exists():
            required.append("glossary.yaml")
        digest = hashlib.sha256(Path(__file__).read_bytes())
        for name in required:
            digest.update((name + ":" + file_hash(model / name)).encode())
        loader = self.code / "indextts2_5"
        if not (loader / "model_loader.py").is_file():
            raise ValueError("expected a reviewed ComfyUI-Index-TTS installation with indextts2_5")
        for path in sorted(loader.rglob("*.py")):
            digest.update((path.relative_to(loader).as_posix() + ":" + file_hash(path)).encode())
        for name in ("torch", "transformers", "numpy", "torchaudio", "librosa"):
            digest.update(f"{name}={importlib.metadata.version(name)}".encode())
        return "index-tts-2.5:" + digest.hexdigest()

    def write(self, text, path, rate, take, dest):
        import numpy as np
        import torch

        if self.model is None:
            if not torch.cuda.is_available():
                raise ValueError("IndexTTS 2.5 needs the local CUDA environment")
            sys.path.insert(0, str(self.code))
            from indextts2_5 import IndexTTS25Loader

            torch.set_num_threads(2)
            loader = IndexTTS25Loader(models_root=str(self.models), device="cuda:0", dtype="bf16")
            self.model = loader.get_tts(use_qwen_emo=False)

        # Each line owns its sampling seed. Reordering or hitting a previous cache
        # entry cannot consume the next line's random numbers.
        seed = int.from_bytes(hashlib.sha256(f"{take}:{text}".encode()).digest()[:4], "big")
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)
        with torch.inference_mode():
            hz, pcm = self.model.infer(
                spk_audio_prompt=str(path), text=text, lang="ZH", output_path=None,
                do_sample=True, top_p=.87, top_k=35, temperature=.80, num_beams=3,
                length_penalty=0., repetition_penalty=10., max_mel_tokens=1500,
                interval_silence=160, text_normalization=True, duration_factor=2 ** (-rate / 10),
            )
        if pcm.dtype != np.int16 or pcm.ndim != 2 or pcm.shape[1] != 1 or hz != 22050:
            raise ValueError("expected native mono 22.05 kHz PCM16 from IndexTTS 2.5")
        with dest.open("xb") as stream, wave.open(stream, "wb") as out:
            out.setparams((1, 2, hz, len(pcm), "NONE", "not compressed"))
            out.writeframes(pcm.astype("<i2", copy=False).tobytes())


if __name__ == "__main__":
    _offline()
    comfy, bank, script, output, cache, take = sys.argv[1:]
    record(script, output, cache, bank=bank, engine=IndexVoice(Path(comfy)), take=int(take))
