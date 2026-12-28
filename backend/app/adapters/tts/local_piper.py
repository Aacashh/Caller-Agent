"""Piper ONNX voices. Each guarded phrase is rendered independently on CPU."""
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

from app.adapters.tts.local_pcm import DEVANAGARI, LocalPCMVoice

_VOICES = {"en": "en/en_US/lessac/medium/en_US-lessac-medium.onnx",
           "hi": "hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx"}
_LOCK = Lock()


def local_piper_blocker(directory):
    if not directory or not all((Path(directory) / (file + ext)).is_file()
                                for file in _VOICES.values() for ext in ("", ".json")):
        return "Install the Piper Lessac and Pratham ONNX files and configs."
    if not find_spec("piper_tts"):
        return "Install backend/requirements-local-piper.txt."
    return None


@lru_cache(maxsize=2)
def _load(path):
    from piper_tts import PiperVoice
    return PiperVoice.load(path)


class LocalPiperTTSAdapter(LocalPCMVoice):
    provider_id = "local-piper"
    model_id = "piper-medium"
    voice_id = "lessac"

    def __init__(self, directory: str | Path | None, *, speed=1., noise_scale=.667, noise_w_scale=.8, volume=.9):
        super().__init__()
        self.directory = Path(directory).expanduser().resolve() if directory else None
        self.options = dict(length_scale=1 / speed, noise_scale=noise_scale,
                            noise_w_scale=noise_w_scale, volume=volume)

    def preload(self):
        from threading import Event
        self._render("Hello.", "en", Event())
        self._render("नमस्ते.", "hi", Event())

    def _render(self, text, language, stop):
        blocker = local_piper_blocker(self.directory)
        if blocker:
            raise RuntimeError(blocker)
        from piper_tts import SynthesisConfig
        hint = (language or "").lower().replace("_", "-").split("-", 1)[0]
        lang = "hi" if DEVANAGARI.search(text) or hint in {"hi", "hx", "hinglish", "mixed", "codemix"} else "en"
        try:
            with _LOCK:
                model = _load(self.directory / _VOICES[lang])
                chunks = []
                for part in model.synthesize(text, syn_config=SynthesisConfig(**self.options)):
                    if stop.is_set():
                        break
                    chunks.append(part.audio_int16_bytes)
                return b"".join(chunks), model.config.sample_rate, "pratham" if lang == "hi" else "lessac"
        except Exception:
            raise RuntimeError("Piper synthesis failed. Verify the ONNX voices and configuration.") from None
