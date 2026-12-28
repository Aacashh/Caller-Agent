"""Offline deterministic Bulbul v4 Flash fixture TTS adapter (Ticket #3).

Generates speech-cadence PCM16LE mono audio entirely in memory with zero external
requests, distinct per-language contours (EN, HI, HX), and configurable arrival
delays / injected failures for timing and cancellation verification.
"""

from __future__ import annotations

import asyncio
import math
import struct
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from app.adapters.protocols import SynthesizedAudioChunk
from app.adapters.tts.models import (
    DEFAULT_BULBUL_VOICE,
    TTS_MODEL_BULBUL_V4_FIXTURE,
    TTS_PROVIDER_FIXTURE,
    format_sample_spec,
    normalize_sarvam_language,
)
from app.contracts.session import AudioFormat


def _base_pitch_for_language(requested_language: str | None) -> tuple[float, float]:
    lowered = (requested_language or "en-IN").strip().lower()
    if lowered in {"hx", "hx-in", "hinglish", "en-hi", "hi-en"}:
        return (212.0, 28.0)
    if lowered in {"hi", "hi-in", "hindi"}:
        return (228.0, 22.0)
    return (192.0, 18.0)


def synthesize_fixture_speech_pcm(
    text: str,
    *,
    sample_rate_hz: int = 16_000,
    language: str | None = "en-IN",
    duration_ms: int | None = None,
    amplitude: float = 0.22,
) -> bytes:
    """Create deterministic speech-cadence mono PCM16LE bytes shaped to text length."""
    target_ms = (
        duration_ms
        if duration_ms is not None
        else max(360, min(1_800, 180 + len(text.strip()) * 14))
    )
    total_samples = max(1, (sample_rate_hz * target_ms) // 1000)
    base_hz, contour_hz = _base_pitch_for_language(language)
    syllable_hz = 4.2 if "hi" in (language or "").lower() else 3.6
    fade_samples = max(1, int(sample_rate_hz * 0.015))

    samples = bytearray(total_samples * 2)
    phase = 0.0
    for i in range(total_samples):
        t = i / sample_rate_hz
        progress = i / total_samples
        # Syllable envelope with gentle pauses resembling spoken words.
        syllable = 0.55 + 0.45 * math.sin(2.0 * math.pi * syllable_hz * t)
        phrase_env = 1.0
        if i < fade_samples:
            phrase_env = i / fade_samples
        elif total_samples - i < fade_samples:
            phrase_env = max(0.0, (total_samples - i) / fade_samples)

        freq = base_hz + contour_hz * math.sin(2.0 * math.pi * 1.15 * progress)
        phase += (2.0 * math.pi * freq) / sample_rate_hz
        voiced = (
            0.62 * math.sin(phase)
            + 0.24 * math.sin(2.0 * phase + 0.3)
            + 0.14 * math.sin(3.0 * phase + 0.7)
        )
        pcm_val = int(max(-32767, min(32767, round(voiced * syllable * phrase_env * amplitude * 32767))))
        struct.pack_into("<h", samples, i * 2, pcm_val)
    return bytes(samples)


@dataclass(slots=True)
class _FixtureRun:
    run_id: int
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)


class FixtureBulbulV4TTSAdapter:
    """Offline deterministic stand-in implementing the exact Bulbul v4 Flash metadata contract."""

    provider_id = TTS_PROVIDER_FIXTURE
    model_id = TTS_MODEL_BULBUL_V4_FIXTURE
    supports_streaming = True
    uses_external_network = False

    def __init__(
        self,
        *,
        voice_id: str = DEFAULT_BULBUL_VOICE,
        duration_ms: int | None = None,
        first_chunk_delay_ms: float = 0.0,
        chunk_delay_ms: float = 0.0,
        fail_before_audio: Exception | None = None,
        fail_after_chunks: int | None = None,
        mid_stream_error: Exception | None = None,
    ) -> None:
        self.voice_id = voice_id.strip() or DEFAULT_BULBUL_VOICE
        self._duration_ms = duration_ms
        self._first_chunk_delay_ms = max(0.0, first_chunk_delay_ms)
        self._chunk_delay_ms = max(0.0, chunk_delay_ms)
        self._fail_before_audio = fail_before_audio
        self._fail_after_chunks = fail_after_chunks
        self._mid_stream_error = mid_stream_error
        self._run_counter = 0
        self._active_run: _FixtureRun | None = None

    async def _sleep_or_cancel(self, delay_ms: float, cancel_event: asyncio.Event) -> bool:
        if delay_ms <= 0:
            return cancel_event.is_set()
        try:
            await asyncio.wait_for(cancel_event.wait(), timeout=delay_ms / 1000.0)
            return True
        except TimeoutError:
            return cancel_event.is_set()

    async def synthesize(
        self,
        text: str,
        audio_format: AudioFormat,
        *,
        language: str | None = None,
    ) -> AsyncIterator[SynthesizedAudioChunk]:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Synthesis text cannot be empty.")

        self._run_counter += 1
        run = _FixtureRun(run_id=self._run_counter)
        self._active_run = run

        language_code = normalize_sarvam_language(language)
        sample_spec = format_sample_spec(
            audio_format.encoding,
            audio_format.channels,
            audio_format.sample_rate_hz,
        )

        try:
            if self._first_chunk_delay_ms > 0:
                if await self._sleep_or_cancel(self._first_chunk_delay_ms, run.cancel_event):
                    return
            if self._fail_before_audio is not None:
                raise self._fail_before_audio

            pcm = synthesize_fixture_speech_pcm(
                cleaned,
                sample_rate_hz=audio_format.sample_rate_hz,
                language=language,
                duration_ms=self._duration_ms,
            )
            chunk_bytes = max(2, audio_format.bytes_per_frame)
            total_len = len(pcm)
            offset = 0
            chunks_yielded = 0

            while offset < total_len and not run.cancel_event.is_set():
                if self._fail_after_chunks is not None and chunks_yielded >= self._fail_after_chunks:
                    raise self._mid_stream_error or RuntimeError("Injected mid-stream fixture failure.")

                end = min(total_len, offset + chunk_bytes)
                yield SynthesizedAudioChunk(
                    pcm_bytes=pcm[offset:end],
                    sample_rate_hz=audio_format.sample_rate_hz,
                    channels=audio_format.channels,
                    encoding=audio_format.encoding,
                    is_synthetic=True,
                    is_final=(end >= total_len),
                    voice=self.voice_id,
                    provider=self.provider_id,
                    metadata={
                        "model": self.model_id,
                        "voice": self.voice_id,
                        "char_count": len(cleaned),
                        "language_code": language_code,
                        "requested_language": language,
                        "codec": "linear16",
                        "sample_format": sample_spec,
                        "fixture": True,
                    },
                )
                offset = end
                chunks_yielded += 1

                if offset < total_len and self._chunk_delay_ms > 0:
                    if await self._sleep_or_cancel(self._chunk_delay_ms, run.cancel_event):
                        return
        finally:
            if self._active_run is run:
                self._active_run = None

    async def cancel(self) -> None:
        if self._active_run is not None:
            self._active_run.cancel_event.set()
