"""Multilingual faster-whisper recognition from a local CTranslate2 checkpoint."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import logging
import os
import sys
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from threading import Lock

from app.adapters.protocols import TranscriptResult
from app.adapters.stt.audio_convert import Pcm16MonoResampler, pcm_duration_ms
from app.adapters.stt.saaras_v4 import STTAdapterError
from app.contracts.session import AudioFormat, SUPPORTED_SAMPLE_RATES_HZ

_SIZES = frozenset({"tiny", "base", "base-en", "small"})
_MODEL_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
_INPUT_RATE = 16_000
_MODEL_LOCK = Lock()


def local_whisper_blocker(model_dir: str | None) -> str | None:
    if not model_dir:
        return "Configure the local multilingual Whisper model directory."
    path = Path(model_dir).expanduser()
    missing = [name for name in _MODEL_FILES if not (path / name).is_file()]
    if missing:
        return f"Local Whisper model is missing {', '.join(missing)}."
    if find_spec("faster_whisper") is None:
        return "Install the optional Whisper runtime with uv sync --project backend --extra whisper --inexact."
    return None


@lru_cache(maxsize=1)
def _use_cuda() -> bool:
    import ctranslate2

    if os.getenv("LOCAL_SPEECH_DEVICE", "auto") == "cpu":
        return False
    try:
        if not ctranslate2.get_cuda_device_count() or "float16" not in ctranslate2.get_supported_compute_types("cuda"):
            return False
        if sys.platform == "win32":
            # CTranslate2 loads cuBLAS on first decode. Preload the venv DLL before selecting CUDA.
            import ctypes

            dll = Path(sys.prefix) / "Lib/site-packages/nvidia/cublas/bin/cublas64_12.dll"
            ctypes.WinDLL(str(dll) if dll.is_file() else dll.name)
        return True
    except (RuntimeError, OSError):
        logging.getLogger(__name__).warning("Whisper CUDA runtime unavailable. Using CPU INT8.")
        return False


@lru_cache(maxsize=len(_SIZES))
def _load_model(model_dir: str):
    from faster_whisper import WhisperModel

    if _use_cuda():
        return WhisperModel(model_dir, device="cuda", compute_type="float16", local_files_only=True)
    return WhisperModel(model_dir, device="cpu", compute_type="int8", local_files_only=True)


_EN_HI_HINTS = frozenset({"en-hi", "hi-en", "en+hi", "hinglish", "hx", "codemix"})
_PROMPT_EN_HI = (
    "Velora Finserve support call in Indian English or Hinglish. "
    "EMI, May, June, payment, overdue, debited, KFS, Aarav, kavach."
)
_PROMPT_HI = "Velora Finserve कस्टमर सपोर्ट कॉल। मेरी मई की EMI, जून की किस्त, पेमेंट, KFS, आरव, कवच।"


def _select_en_hi_language(model, samples) -> str:
    """Restrict Whisper language auto-detection strictly to English or Hindi (never French, etc.)."""
    if not getattr(model.model, "is_multilingual", True):
        return "en"
    if not hasattr(model, "detect_language"):
        return "en"
    try:
        _top_lang, _top_prob, all_probs = model.detect_language(audio=samples, vad_filter=True)
    except TypeError:
        _top_lang, _top_prob, all_probs = model.detect_language(audio=samples)
    except Exception:  # noqa: BLE001
        return "en"
    probs = dict(all_probs or [])
    p_en = float(probs.get("en", 0.0))
    p_hi = float(probs.get("hi", 0.0))
    return "hi" if p_hi > p_en else "en"


def _transcribe(model_dir: str, pcm: bytes, sample_rate: int, language: str | None):
    import numpy as np

    resampler = Pcm16MonoResampler(sample_rate, _INPUT_RATE)
    # Whisper consumes normalized float32 mono PCM at 16 kHz.
    samples = np.frombuffer(resampler.convert(pcm), dtype="<i2").astype(np.float32) / 32768.0
    if not samples.any():
        return None, language, None
    with _MODEL_LOCK:
        model = _load_model(model_dir)
    if not model.model.is_multilingual and language not in {"en", "en-hi"}:
        raise RuntimeError("Select a multilingual Whisper checkpoint for local recognition.")

    resolved_lang = _select_en_hi_language(model, samples) if language == "en-hi" else language
    initial_prompt = None
    if resolved_lang == "hi":
        initial_prompt = _PROMPT_HI
    elif resolved_lang == "en" or language == "en-hi":
        initial_prompt = _PROMPT_EN_HI

    options: dict[str, object] = {
        "language": resolved_lang,
        "task": "transcribe",
        "beam_size": 1 if model.model.device == "cuda" else 3,
        "condition_on_previous_text": False,
        "vad_filter": True,
        "vad_parameters": {"min_silence_duration_ms": 500, "threshold": 0.5},
        "no_speech_threshold": 0.6,
        "log_prob_threshold": -1.0,
        "compression_ratio_threshold": 2.4,
    }
    if initial_prompt is not None:
        options["initial_prompt"] = initial_prompt

    segments, info = model.transcribe(samples, **options)
    kept_texts = [
        segment.text.strip()
        for segment in segments
        if segment.text.strip() and float(getattr(segment, "no_speech_prob", 0.0)) <= 0.85
    ]
    transcript = " ".join(kept_texts)
    return transcript or None, info.language, float(info.language_probability)


class RollingPCMAdapter:
    """Decode rolling snapshots off-loop. Only a committed turn may trigger dialogue."""

    supports_partials = True

    def _reset_state(self) -> None:
        self._preview: asyncio.Task[TranscriptResult] | None = None
        self._preview_size = 0
        self._paused = False
        self._pause_result: TranscriptResult | None = None
        self._last_text = None
        self._audio_format: AudioFormat | None = None
        self._buffer = bytearray()
        self._decode: asyncio.Task[TranscriptResult] | None = None
        self._cancelled = False

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        if (
            audio_format.encoding != "pcm_s16le"
            or audio_format.channels != 1
            or audio_format.sample_width_bytes != 2
            or audio_format.sample_rate_hz not in SUPPORTED_SAMPLE_RATES_HZ
        ):
            raise STTAdapterError("invalid_stt_audio", "Local recognition requires mono PCM16LE at 16 kHz or 24 kHz.")
        await self.cancel()
        self._audio_format = audio_format
        self._cancelled = False

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        if self._audio_format is None or self._cancelled or self._decode is not None:
            return []
        if len(pcm_bytes) % 2:
            raise STTAdapterError("invalid_stt_audio", "Local recognition requires complete PCM16LE samples.")
        self._buffer.extend(pcm_bytes)
        results = []
        if self._preview and self._preview.done():
            task, self._preview = self._preview, None
            try:
                result = task.result()
            except STTAdapterError:
                pass  # A fresh final decode will surface persistent errors.
            else:
                if self._paused:
                    self._pause_result = result
                if result.text and result.text != self._last_text:
                    self._last_text = result.text
                    results.append(replace(result, is_final=False))
        return results

    def observe_vad(self, speaking: bool, silence_ms: float) -> None:
        """Start one decode per 640 ms of speech and once at the start of a pause."""
        fmt = self._audio_format
        if not fmt or self._cancelled or self._decode:
            return
        if speaking:
            self._paused = False
        if self._preview or self._paused:
            return
        if speaking:
            if pcm_duration_ms(len(self._buffer) - self._preview_size, fmt) < 640:
                return
        elif silence_ms < 60:
            return
        self._pause_result = None
        self._paused = not speaking
        self._preview_size = len(self._buffer)
        self._preview = asyncio.create_task(self._finalize(bytes(self._buffer), fmt))

    async def _commit(self, pcm: bytes, fmt: AudioFormat) -> TranscriptResult:
        if self._paused:
            try:
                result = await self._preview if self._preview else self._pause_result
            except STTAdapterError:
                result = None
            if result and result.text:
                return replace(result, metadata={
                    **result.metadata,
                    "input_audio_ms": pcm_duration_ms(len(pcm), fmt),
                    "reused_pause": True,
                })
        return await self._finalize(pcm, fmt)

    def _result(
        self,
        text: str | None = None,
        language: str | None = None,
        language_probability: float | None = None,
        duration_ms: float = 0.0,
        *,
        cancelled: bool = False,
    ) -> TranscriptResult:
        locale = {"en": "en-IN", "hi": "hi-IN"}.get(language, language)
        return TranscriptResult(
            text=text,
            is_final=True,
            partials_available=True,
            language=locale,
            billable_audio_ms=0.0,
            provider=self.provider_id,
            metadata={
                "model": self.model_id,
                "local_inference": True,
                "input_audio_ms": duration_ms,
                "language_probability": language_probability,
                "cancelled": cancelled,
            },
        )

    async def end_turn(self) -> TranscriptResult:
        if self._cancelled or self._audio_format is None:
            return self._result(cancelled=self._cancelled)
        if self._decode is None:
            pcm = bytes(self._buffer)
            self._buffer.clear()
            self._decode = asyncio.create_task(self._commit(pcm, self._audio_format))
        decode = self._decode
        try:
            return await decode
        except asyncio.CancelledError:
            if self._decode is decode:
                raise
            return self._result(cancelled=True)

    async def cancel(self) -> None:
        self._cancelled = True
        if self._preview:
            self._preview.cancel()
            await asyncio.gather(self._preview, return_exceptions=True)
        self._preview = None
        self._preview_size = 0
        self._paused = False
        self._pause_result = None
        self._last_text = None
        self._buffer.clear()
        if self._decode is not None:
            self._decode.cancel()
            self._decode = None


class LocalWhisperSTTAdapter(RollingPCMAdapter):
    def __init__(self, model_size: str, model_dir: str | None, language: str | None = None) -> None:
        if model_size not in _SIZES:
            raise ValueError("Unsupported local Whisper size.")
        self.provider_id = f"local-whisper-{model_size}"
        self.model_id = f"faster-whisper-{model_size}"
        self._model_dir = str(Path(model_dir).expanduser().resolve()) if model_dir else None
        raw_hint = (language or "").strip().lower().replace("_", "-")
        if raw_hint in _EN_HI_HINTS:
            self._language = "en" if model_size == "base-en" else "en-hi"
        elif raw_hint in {"", "auto", "all"}:
            self._language = "en" if model_size == "base-en" else None
        else:
            base = raw_hint.split("-", 1)[0]
            if model_size == "base-en":
                if base != "en":
                    raise ValueError("Whisper Base.en supports English only.")
                self._language = "en"
            else:
                self._language = base if base in {"hi", "en"} else None
        self._reset_state()

    def preload(self) -> None:
        import numpy as np
        from faster_whisper.vad import get_speech_timestamps

        with _MODEL_LOCK:
            model = _load_model(self._model_dir)
            silence = np.zeros(_INPUT_RATE, dtype=np.float32)
            get_speech_timestamps(silence)
            if model.model.device == "cuda":
                # Exercise language detection and decoding even though VAD rejects silence.
                segments, _ = model.transcribe(silence, beam_size=1)
                list(segments)

    async def _finalize(self, pcm: bytes, audio_format: AudioFormat) -> TranscriptResult:
        text = None
        language = self._language
        language_probability = None
        duration_ms = pcm_duration_ms(len(pcm), audio_format)
        if pcm:
            blocker = local_whisper_blocker(self._model_dir)
            if blocker:
                raise STTAdapterError("local_stt_unavailable", blocker)
            try:
                text, language, language_probability = await asyncio.to_thread(
                    _transcribe, self._model_dir, pcm, audio_format.sample_rate_hz, language
                )
            except Exception:
                raise STTAdapterError(
                    "local_stt_inference_failed",
                    "Local Whisper recognition failed. Verify the model and runtime or set LOCAL_SPEECH_DEVICE=cpu.",
                ) from None
        return self._result(text, language, language_probability, duration_ms)
