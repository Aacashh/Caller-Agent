"""Local SraVaani 1.5. Rolling whole-turn inference, no temporary caller files."""
import asyncio
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

from app.adapters.stt.audio_convert import Pcm16MonoResampler, pcm_duration_ms
from app.adapters.stt.local_whisper import RollingPCMAdapter
from app.adapters.stt.locale_hint import transcript_locale
from app.adapters.stt.saaras_v4 import STTAdapterError

REPO = "ARTPARK-IISc/SraVaani-1.5"
REVISION = "5b421b22c0476987a216619b3705981d294826ad"
FILES = ("config.json", "configuration_sravaani.py", "language_restriction.py",
         "model-asr.fp16.ts", "model_meta.json", "modeling_sravaani.py",
         "preproc.pt", "processing_sravaani.py", "tokenizer.model")
_lock = Lock()


def blocker(directory):
    if not directory or not all((Path(directory) / f).is_file() for f in FILES):
        return "Accept the IISc model terms, sign in to Hugging Face and run python setup_sravaani.py in backend."
    if any(find_spec(name) is None for name in ("torch", "transformers", "sentencepiece", "numpy")):
        return "Install torch, transformers, sentencepiece and numpy on the backend."
    return None


@lru_cache(maxsize=1)
def _load(directory):
    import torch
    from transformers import AutoModel

    options = dict(trust_remote_code=True, local_files_only=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModel.from_pretrained(directory, **options).to(device).eval()
    # The IISc wrapper defers TorchScript loading until the first generate().
    # Exercise the complete path before the caller starts speaking.
    # TorchScript specializes subsequent calls. Warm both short previews
    # and a full turn before marking the recognizer ready.
    with torch.inference_mode():
        for samples in (10240, 32000, 128000):
            model.transcribe([torch.zeros(samples)], languages=["hi", "en"])
    return model, device


def _languages(hint):
    hint = (hint or "").lower().replace("_", "-")
    if hint in {"en-hi", "hi-en", "hinglish", "en+hi", "hx", "codemix"}:
        return ["hi", "en"]
    if hint in {"hi-in", "hi", "hi-latn"}:
        return ["hi"]  # IISc preserves Latin code-switches for Hindi.
    if hint in {"en-in", "en"}:
        return ["en"]
    return None


def _decode_pcm(directory, pcm, rate, language):
    import numpy as np
    import torch

    raw = Pcm16MonoResampler(rate, 16000).convert(pcm)
    wav = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
    if not wav.any():
        return ""
    with _lock, torch.inference_mode():
        model, _ = _load(directory)
        return model.transcribe([wav], languages=_languages(language))[0].strip()


class SraVaaniAdapter(RollingPCMAdapter):
    provider_id = "local-sravaani-15"
    model_id = REPO

    def __init__(self, directory, language=None):
        self.directory = directory
        self.language = language
        self._reset_state()

    async def prewarm(self, audio_format):
        if not blocker(self.directory):
            try:
                await asyncio.to_thread(self.preload)
            except Exception:
                # Surface a sanitized error on the first actual turn.
                return

    def preload(self):
        with _lock:
            _load(self.directory)

    async def _finalize(self, pcm, audio_format):
        problem = blocker(self.directory)
        if problem:
            raise STTAdapterError("local_stt_unavailable", problem)
        rate = audio_format.sample_rate_hz
        try:
            text = await asyncio.to_thread(_decode_pcm, self.directory, pcm, rate, self.language)
        except Exception:
            raise STTAdapterError("local_stt_inference_failed", "SraVaani recognition failed.") from None
        locale = transcript_locale(text, self.language) if text else None
        return self._result(text or None, locale, duration_ms=pcm_duration_ms(len(pcm), audio_format))
