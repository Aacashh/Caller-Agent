"""Voxtral speech generation with streaming PCM output for browser playback."""

from __future__ import annotations

import base64
import json
import math
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx

try:
    import numpy as _np  # type: ignore[import-not-found]
except ImportError:
    _np = None

from app.adapters.dialogue.emi_domain import detect_language
from app.adapters.protocols import SynthesizedAudioChunk
from app.adapters.stt.audio_convert import Pcm16MonoResampler
from app.adapters.stt.saaras_v4 import detect_script
from app.adapters.tts.models import MissingTTSCredentialsError, TTSSynthesisError, format_sample_spec
from app.contracts.session import AudioFormat

VOXTRAL_TTS_MODEL = "voxtral-mini-tts-3-1"
VOXTRAL_TTS_VOICE = "voice_3139"
VOXTRAL_TTS_SAMPLE_RATE_HZ = 24_000
VOXTRAL_SPEECH_URL = "https://api.mistral.ai/v1/audio/speech"
_FLOAT_SAMPLE_BYTES = 4


@dataclass(slots=True)
class _ActiveStream:
    cancelled: bool = False
    response: httpx.Response | None = None


async def _speech_events(response: httpx.Response) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    event_name = ""
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif not line:
            if data_lines and data_lines != ["[DONE]"]:
                data = json.loads("\n".join(data_lines))
                if not isinstance(data, dict):
                    raise ValueError("Invalid Voxtral speech event.")
                yield event_name or data.get("type", ""), data
            event_name = ""
            data_lines.clear()


def _spoken_language(text: str, requested_language: str | None) -> str | None:
    """Pin single-language input and give the model both scripts for code-switching."""
    requested = (requested_language or detect_language(text)).lower()
    script = detect_script(text)
    if requested in {"en", "en-in", "english"} and script == "latin":
        return "en"
    if requested in {"hi", "hi-in", "hindi"} and script == "devanagari":
        return "hi"
    return None


def _pcm_float32_to_s16le(pcm: bytes) -> bytes:
    """Convert Voxtral's streamed float32 samples to the browser's PCM16 format."""
    if not pcm:
        return b""
    if _np is not None:
        arr = _np.frombuffer(pcm, dtype="<f4")
        if not bool(_np.isfinite(arr).all()):
            raise ValueError("Invalid Voxtral PCM sample.")
        return _np.clip(_np.rint(arr * 32_768.0), -32_768.0, 32_767.0).astype("<i2").tobytes()
    samples = []
    for (sample,) in struct.iter_unpack("<f", pcm):
        if not math.isfinite(sample):
            raise ValueError("Invalid Voxtral PCM sample.")
        samples.append(min(32_767, max(-32_768, round(sample * 32_768))))
    return struct.pack(f"<{len(samples)}h", *samples)


class VoxtralTTSAdapter:
    """Stream live speech to the negotiated 16 or 24 kHz mono PCM format."""

    uses_external_network = True
    supports_streaming = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = VOXTRAL_TTS_MODEL,
        voice_id: str = VOXTRAL_TTS_VOICE,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        if not self._api_key:
            raise MissingTTSCredentialsError("MISTRAL_KEY is not configured on the backend.")
        self.model_id = self.provider_id = model
        self.voice_id = voice_id.strip()
        if not self.voice_id:
            raise ValueError("Voxtral requires a voice ID.")
        self._timeout = timeout_seconds
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._active_stream: _ActiveStream | None = None

    @asynccontextmanager
    async def _borrow_client(self):
        if self._transport is not None:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                yield client
            return
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                limits=httpx.Limits(max_keepalive_connections=6, keepalive_expiry=60.0),
            )
        yield self._client

    async def synthesize(
        self, text: str, audio_format: AudioFormat, *, language: str | None = None,
    ) -> AsyncIterator[SynthesizedAudioChunk]:
        spoken_text = text.strip()
        if not spoken_text:
            raise ValueError("Voxtral requires text to synthesize.")
        if (audio_format.encoding, audio_format.channels, audio_format.sample_width_bytes) != (
            "pcm_s16le", 1, 2,
        ) or audio_format.sample_rate_hz not in {16_000, VOXTRAL_TTS_SAMPLE_RATE_HZ}:
            raise ValueError("Voxtral output requires 16 or 24 kHz mono PCM s16le.")
        frame_bytes = audio_format.bytes_per_frame
        if frame_bytes <= 0:
            raise ValueError("Voxtral output requires a positive frame size.")

        await self.cancel()
        stream = _ActiveStream()
        self._active_stream = stream
        resampler = Pcm16MonoResampler(VOXTRAL_TTS_SAMPLE_RATE_HZ, audio_format.sample_rate_hz)
        buffer = bytearray()
        float_tail = b""
        spoken_language = _spoken_language(spoken_text, language)
        payload = {
            "model": self.model_id,
            "voice_id": self.voice_id,
            "input": spoken_text,
            "response_format": "pcm",
            "stream": True,
        }
        if spoken_language is not None:
            payload["language"] = spoken_language
        metadata = {
            "model": self.model_id,
            "voice": self.voice_id,
            "char_count": len(spoken_text),
            "language_code": spoken_language or "auto",
            "requested_language": language,
            "codec": "pcm_s16le",
            "sample_format": format_sample_spec(
                audio_format.encoding, audio_format.channels, audio_format.sample_rate_hz,
            ),
        }

        def make_chunk(pcm: bytes, *, final: bool) -> SynthesizedAudioChunk:
            return SynthesizedAudioChunk(
                pcm_bytes=pcm,
                sample_rate_hz=audio_format.sample_rate_hz,
                is_synthetic=False,
                is_final=final,
                voice=self.voice_id,
                provider=self.provider_id,
                metadata=metadata,
            )

        try:
            async with self._borrow_client() as client:
                async with client.stream(
                    "POST", VOXTRAL_SPEECH_URL,
                    headers={"Authorization": f"Bearer {self._api_key}", "Accept": "text/event-stream"},
                    json=payload,
                ) as response:
                    stream.response = response
                    if stream.cancelled:
                        return
                    response.raise_for_status()
                    async for event_type, data in _speech_events(response):
                        if stream.cancelled:
                            return
                        if event_type == "speech.audio.done":
                            if float_tail:
                                raise ValueError("Incomplete Voxtral PCM sample.")
                            if not buffer:
                                raise TTSSynthesisError("Voxtral returned no speech audio.")
                            yield make_chunk(bytes(buffer), final=True)
                            return
                        if event_type == "error":
                            raise TTSSynthesisError("Voxtral interrupted the speech stream.", code="tts_stream_error")
                        if event_type != "speech.audio.delta":
                            continue
                        encoded = data.get("audio_data")
                        if not isinstance(encoded, str):
                            raise ValueError("Missing Voxtral PCM payload.")
                        provider_pcm = float_tail + base64.b64decode(encoded, validate=True)
                        aligned_bytes = len(provider_pcm) // _FLOAT_SAMPLE_BYTES * _FLOAT_SAMPLE_BYTES
                        float_tail = provider_pcm[aligned_bytes:]
                        pcm16 = _pcm_float32_to_s16le(provider_pcm[:aligned_bytes])
                        buffer.extend(resampler.convert(pcm16))
                        # Keep one frame for the end-of-stream marker.
                        while len(buffer) > frame_bytes:
                            if stream.cancelled:
                                return
                            frame = bytes(buffer[:frame_bytes])
                            del buffer[:frame_bytes]
                            yield make_chunk(frame, final=False)
            if not stream.cancelled:
                raise TTSSynthesisError("Voxtral speech stream ended early.", code="tts_stream_error")
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise TTSSynthesisError(
                f"Voxtral speech request failed with HTTP {status}.",
                code="tts_auth_failed" if status in {401, 403} else "tts_synthesis_failed",
                retryable=status == 429 or status >= 500,
                status_code=status,
            ) from None
        except httpx.TimeoutException:
            if not stream.cancelled:
                raise TTSSynthesisError("Voxtral speech request timed out.", code="tts_timeout") from None
        except (httpx.HTTPError, httpx.StreamError, ValueError):
            if not stream.cancelled:
                raise TTSSynthesisError("Voxtral speech stream failed.", code="tts_stream_error") from None
        finally:
            if self._active_stream is stream:
                self._active_stream = None

    async def cancel(self) -> None:
        stream, self._active_stream = self._active_stream, None
        if stream is None:
            return
        stream.cancelled = True
        if stream.response is not None:
            try:
                await stream.response.aclose()
            except (httpx.HTTPError, httpx.StreamError):
                pass
