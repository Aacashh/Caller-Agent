"""Deterministic in-memory canned PCM16LE TTS adapter (no committed WAV files)."""

from __future__ import annotations

import math
import struct
from collections.abc import AsyncIterator

from app.adapters.protocols import SynthesizedAudioChunk
from app.contracts.session import AudioFormat


def generate_canned_reply_pcm(
    sample_rate_hz: int = 16_000,
    duration_ms: int = 900,
    *,
    amplitude: float = 0.24,
) -> bytes:
    """Synthesize a gentle deterministic dual-tone chime reply as mono PCM16LE bytes."""
    total_samples = max(1, (sample_rate_hz * duration_ms) // 1000)
    # Three ascending pleasant chime notes (C5 -> E5 -> G5) so playback is unmistakably audible.
    notes = (
        (0.0, 0.30, 523.25),
        (0.30, 0.60, 659.25),
        (0.60, 1.0, 783.99),
    )
    attack_samples = max(1, int(sample_rate_hz * 0.015))
    release_samples = max(1, int(sample_rate_hz * 0.04))

    samples = bytearray(total_samples * 2)
    for i in range(total_samples):
        progress = i / total_samples
        freq = 523.25
        note_local_t = 0.0
        note_len = total_samples
        for start, end, note_freq in notes:
            if start <= progress <= end:
                freq = note_freq
                note_start_idx = int(start * total_samples)
                note_end_idx = max(note_start_idx + 1, int(end * total_samples))
                note_local_t = i - note_start_idx
                note_len = note_end_idx - note_start_idx
                break

        env = 1.0
        if note_local_t < attack_samples:
            env = note_local_t / attack_samples
        elif note_len - note_local_t < release_samples:
            env = max(0.0, (note_len - note_local_t) / release_samples)

        t = i / sample_rate_hz
        wave = 0.8 * math.sin(2.0 * math.pi * freq * t) + 0.2 * math.sin(
            2.0 * math.pi * (freq * 2.0) * t
        )
        pcm_val = int(max(-32767, min(32767, round(wave * env * amplitude * 32767))))
        struct.pack_into("<h", samples, i * 2, pcm_val)
    return bytes(samples)


class CannedTTSAdapter:
    """Streams deterministic canned PCM16LE chunks honoring negotiated AudioFormat."""

    provider_id = "canned-pcm-local"
    voice_id = "chime-v1"

    def __init__(
        self,
        *,
        duration_ms: int = 900,
        canned_audio: bytes | None = None,
    ) -> None:
        self._duration_ms = duration_ms
        self._custom_audio = canned_audio
        self._cancelled = False

    async def synthesize(
        self,
        text: str,
        audio_format: AudioFormat,
        *,
        language: str | None = None,
    ) -> AsyncIterator[SynthesizedAudioChunk]:
        self._cancelled = False
        pcm = (
            self._custom_audio
            if self._custom_audio is not None
            else generate_canned_reply_pcm(
                sample_rate_hz=audio_format.sample_rate_hz,
                duration_ms=self._duration_ms,
            )
        )
        chunk_bytes = audio_format.bytes_per_frame
        if chunk_bytes <= 0:
            chunk_bytes = 640

        total_len = len(pcm)
        offset = 0
        while offset < total_len and not self._cancelled:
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
                metadata={"char_count": len(text), "language": language},
            )
            offset = end

    async def cancel(self) -> None:
        self._cancelled = True
