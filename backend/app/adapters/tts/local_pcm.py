"""Negotiated PCM framing shared by the local neural voices."""

from __future__ import annotations

import asyncio
import os
import re
import textwrap
from collections.abc import AsyncIterator, Iterator
from threading import Event

from app.adapters.protocols import SynthesizedAudioChunk
from app.adapters.stt.audio_convert import Pcm16MonoResampler
from app.contracts.session import AudioFormat, SUPPORTED_SAMPLE_RATES_HZ

DEVANAGARI = re.compile(r"[\u0900-\u097f]")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?।])\s+|\n+")
_CLAUSE_BREAK = re.compile(r"(?<=[,;:—–])\s+")


def speech_pieces(text: str, max_chars: int) -> Iterator[str]:
    for sentence in _SENTENCE_BREAK.split(text):
        cleaned = sentence.strip()
        if not cleaned:
            continue
        if len(cleaned) <= max_chars:
            yield cleaned
            continue
        buf = ""
        for clause in _CLAUSE_BREAK.split(cleaned):
            clause = clause.strip()
            if not clause:
                continue
            candidate = f"{buf} {clause}".strip() if buf else clause
            if len(candidate) <= max_chars:
                buf = candidate
                continue
            if buf:
                yield buf
                buf = ""
            if len(clause) <= max_chars:
                buf = clause
            else:
                yield from textwrap.wrap(clause, width=max_chars, break_on_hyphens=False)
        if buf:
            yield buf


def trim_speech_edges(
    pcm: bytes,
    sample_rate: int,
    *,
    clause: bool = False,
    threshold: int = 164,
) -> bytes:
    """Trim excessive leading dead-air and cap trailing silence while preserving smooth fades."""
    if not pcm or sample_rate <= 0:
        return pcm
    import numpy as np

    samples = np.frombuffer(pcm, dtype="<i2")
    active = np.flatnonzero((samples > threshold) | (samples < -threshold))
    if not active.size:
        return pcm
    lead_keep = int(round(0.04 * sample_rate))
    tail_keep = int(round((0.14 if clause else 0.22) * sample_rate))
    start = max(0, int(active[0]) - lead_keep)
    end_limit = int(active[-1]) + 1 + tail_keep
    if len(samples) <= end_limit:
        return pcm[start * 2:]
    trimmed = samples[start:end_limit].copy()
    fade = min(int(round(0.01 * sample_rate)), tail_keep, len(trimmed))
    if fade > 1:
        trimmed[-fade:] = np.rint(trimmed[-fade:] * np.linspace(1.0, 0.0, fade)).astype("<i2")
    return trimmed.tobytes()


def torch_device() -> str:
    import torch

    return "cuda" if os.getenv("LOCAL_SPEECH_DEVICE") != "cpu" and torch.cuda.is_available() else "cpu"


def float_audio_to_pcm(samples) -> bytes:
    import numpy as np

    if hasattr(samples, "detach"):
        samples = samples.detach().float().cpu()
    signal = np.asarray(samples, dtype=np.float32).reshape(-1)
    if not np.isfinite(signal).all():
        raise ValueError("The local speech model returned malformed audio.")
    return np.rint(signal * 32768.0).clip(-32768, 32767).astype("<i2").tobytes()


class LocalPCMVoice:
    """Render off the event loop, then deliver audio in negotiated frame sizes."""

    supports_streaming = True
    provider_id: str
    model_id: str
    voice_id: str

    def __init__(self) -> None:
        self._stop = Event()

    def _render(self, text: str, language: str | None, stop: Event) -> tuple[bytes, int, str]:
        raise NotImplementedError

    def _prepared_pcm(self, text: str, language: str | None, rate: int) -> tuple[bytes, str] | None:
        return None

    async def synthesize(
        self,
        text: str,
        audio_format: AudioFormat,
        *,
        language: str | None = None,
    ) -> AsyncIterator[SynthesizedAudioChunk]:
        self._stop.set()
        stop = self._stop = Event()
        if not text.strip():
            return
        if (
            audio_format.encoding != "pcm_s16le"
            or audio_format.channels != 1
            or audio_format.sample_width_bytes != 2
            or audio_format.sample_rate_hz not in SUPPORTED_SAMPLE_RATES_HZ
            or audio_format.bytes_per_frame <= 0
        ):
            raise ValueError("Local TTS requires mono PCM16LE at 16 kHz or 24 kHz.")

        def render_pcm(piece: str) -> tuple[bytes, str]:
            pcm, source_rate, voice = self._render(piece, language, stop)
            if not pcm and not stop.is_set():
                raise RuntimeError("The local speech model produced no audio.")
            return Pcm16MonoResampler(source_rate, audio_format.sample_rate_hz).convert(pcm), voice

        pieces = list(speech_pieces(text, max_chars=150))
        # Keep the language choice consistent across mixed-script sentences.
        if DEVANAGARI.search(text):
            language = "hi-IN"
        frame_bytes = audio_format.bytes_per_frame
        async def render(piece: str) -> tuple[bytes, str]:
            prepared = self._prepared_pcm(piece, language, audio_format.sample_rate_hz)
            if prepared is not None:
                return prepared
            return await asyncio.to_thread(render_pcm, piece)

        pending = asyncio.create_task(render(pieces[0]))
        carry = b""
        try:
            for index in range(len(pieces)):
                pcm, voice = await pending
                if stop.is_set():
                    return
                last = index == len(pieces) - 1
                if not last:
                    pending = asyncio.create_task(render(pieces[index + 1]))
                pcm = carry + pcm
                limit = len(pcm) if last else len(pcm) // frame_bytes * frame_bytes
                carry = pcm[limit:]
                for offset in range(0, limit, frame_bytes):
                    if stop.is_set():
                        return
                    end = offset + frame_bytes
                    yield SynthesizedAudioChunk(
                        pcm_bytes=pcm[offset:end],
                        sample_rate_hz=audio_format.sample_rate_hz,
                        is_final=last and end >= len(pcm),
                        voice=voice,
                        provider=self.provider_id,
                        metadata={
                            "model": self.model_id,
                            "char_count": len(text),
                            "language": language,
                            "local_inference": True,
                        },
                    )
        finally:
            stop.set()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    async def cancel(self) -> None:
        self._stop.set()
