"""Kokoro-82M Hindi and English speech with fully local voice files."""

from __future__ import annotations

import re
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Lock

from app.adapters.stt.audio_convert import Pcm16MonoResampler
from app.adapters.tts.local_pcm import (
    DEVANAGARI,
    LocalPCMVoice,
    float_audio_to_pcm,
    speech_pieces,
    torch_device,
    trim_speech_edges,
)

_MODEL_REPO = "hexgrad/Kokoro-82M"
_MODEL_WEIGHTS = "kokoro-v1_0.pth"
_HINDI_VOICES = frozenset({"hf_alpha", "hf_beta", "hm_omega", "hm_psi"})
_ENGLISH_VOICE = re.compile(r"[ab][fm]_[a-z0-9]+")
_HINDI_HINTS = frozenset({"hi", "hx", "hinglish", "mixed", "codemix"})
_LOCK = Lock()


def local_kokoro_blocker(
    model_dir: str | None,
    *,
    voice: str = "hf_alpha",
    english_voice: str = "af_heart",
) -> str | None:
    if not model_dir:
        return "Configure the local Kokoro-82M model directory."
    if voice not in _HINDI_VOICES or not _ENGLISH_VOICE.fullmatch(english_voice):
        return "Select a Kokoro Hindi voice and a Kokoro American or British English voice."
    path = Path(model_dir).expanduser()
    model_files = ("config.json", _MODEL_WEIGHTS, f"voices/{voice}.pt", f"voices/{english_voice}.pt")
    missing = [name for name in model_files if not (path / name).is_file()]
    if missing:
        return f"Local Kokoro model is missing {', '.join(missing)}."
    packages = ("kokoro", "torch", "misaki", "spacy", "espeakng_loader", "phonemizer")
    if any(find_spec(package) is None for package in packages):
        return "Install backend/requirements-local-kokoro.txt."
    if find_spec("en_core_web_sm") is None:
        return "Install the local spaCy English model with: python -m spacy download en_core_web_sm."
    return None


@lru_cache(maxsize=1)
def _load_model(model_dir: Path):
    from kokoro import KModel
    from loguru import logger

    # Upstream DEBUG messages can contain reply text.
    logger.disable("kokoro")
    return KModel(
        repo_id=_MODEL_REPO,
        config=str(model_dir / "config.json"),
        model=str(model_dir / _MODEL_WEIGHTS),
    ).to(torch_device()).eval()


@lru_cache(maxsize=3)
def _load_pipeline(model_dir: Path, lang_code: str):
    from kokoro import KPipeline
    from misaki.espeak import EspeakFallback
    from spacy.util import is_package

    if lang_code in {"a", "b"}:
        # Misaki can otherwise install spaCy or a fallback model during synthesis.
        if not is_package("en_core_web_sm"):
            raise RuntimeError("The spaCy English model must be installed locally.")
        EspeakFallback(british=lang_code == "b")
    return KPipeline(lang_code=lang_code, repo_id=_MODEL_REPO, model=_load_model(model_dir), device=torch_device())


# Only these fixed, synthetic phrases may be kept in memory. Never cache caller text.
_LEADS = {
    "en": ("Hello.", "Hi.", "Namaste.", "I understand.", "Thank you.", "Sure.", "Got it.", "Of course."),
    "hi": ("नमस्ते।", "जी।", "जी हाँ।", "ठीक है।", "धन्यवाद।"),
}
_WARM_AUDIO: dict[tuple[str, str, str, int], bytes] = {}


class LocalKokoroTTSAdapter(LocalPCMVoice):
    provider_id = "local-kokoro"
    model_id = "kokoro-82m-v1.0"

    def __init__(
        self,
        model_dir: str | None,
        *,
        voice: str = "hf_alpha",
        english_voice: str = "af_heart",
        speed: float = 1.,
    ) -> None:
        super().__init__()
        self.voice_id = voice
        self._english_voice = english_voice
        self.speed = speed
        self._model_dir = str(Path(model_dir).expanduser().resolve()) if model_dir else None

    def preload(self) -> None:
        if self.speed != 1:
            return
        for lang, phrases in _LEADS.items():
            voice = self.voice_id if lang == "hi" else self._english_voice
            for phrase in phrases:
                key = (self._model_dir, voice, phrase)
                if (*key, 24000) not in _WARM_AUDIO:
                    spoken = phrase.replace("।", ".") if lang == "hi" else phrase
                    pcm, rate, _ = self._render(spoken, lang, Event())
                    for target in (16000, 24000):
                        _WARM_AUDIO[(*key, target)] = Pcm16MonoResampler(rate, target).convert(pcm)

    def _prepared_pcm(self, text: str, language: str | None, rate: int) -> tuple[bytes, str] | None:
        if self.speed != 1:
            return None
        hint = (language or "").lower().replace("_", "-").split("-", 1)[0]
        hindi = bool(DEVANAGARI.search(text)) or hint in _HINDI_HINTS
        voice = self.voice_id if hindi else self._english_voice
        lookup = text.rstrip("!.।") + ("।" if hindi else ".") if text.endswith(("!", ".", "।")) else text
        pcm = _WARM_AUDIO.get((self._model_dir, voice, lookup, rate))
        return (pcm, voice) if pcm else None

    def _render(self, text: str, language: str | None, stop: Event) -> tuple[bytes, int, str]:
        blocker = local_kokoro_blocker(self._model_dir, voice=self.voice_id, english_voice=self._english_voice)
        if blocker:
            raise RuntimeError(blocker)
        hint = (language or "").lower().replace("_", "-").split("-", 1)[0]
        hindi = bool(DEVANAGARI.search(text)) or hint in _HINDI_HINTS
        voice = self.voice_id if hindi else self._english_voice
        lang_code = voice[0]
        model_dir = Path(self._model_dir)
        voice_file = str(model_dir / "voices" / f"{voice}.pt")
        chunks = []
        try:
            with _LOCK:
                if not stop.is_set():
                    pipeline = _load_pipeline(model_dir, lang_code)
                    for piece in speech_pieces(text, max_chars=160):
                        if stop.is_set():
                            break
                        for result in pipeline(piece, voice=voice_file, **({"speed": self.speed} if self.speed != 1 else {})):
                            if stop.is_set():
                                break
                            if result.audio is not None:
                                chunks.append(float_audio_to_pcm(result.audio))
        except Exception:
            raise RuntimeError("Local Kokoro synthesis failed. Verify the model, voice files, spaCy and eSpeak NG.") from None
        pcm = b"".join(chunks)
        # Kokoro can insert >350 ms of leading near-silence and >450 ms of trailing dead air.
        # Preserve 40 ms of attack and natural clause/sentence pauses with a smooth fade-out.
        if pcm:
            pcm = trim_speech_edges(
                pcm,
                24_000,
                clause=text.rstrip().endswith((",", ";", ":", "—", "–")),
            )
        return pcm, 24_000, voice
