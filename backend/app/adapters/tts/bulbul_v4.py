"""Server-side Sarvam Bulbul v4 Flash streaming TTS adapter (Ticket #3).

Streams raw mono PCM16LE (`linear16`) from POST https://api.sarvam.ai/text-to-speech/stream.
Credentials stay strictly on the backend (`SARVAM_API_KEY`); raw provider payloads,
headers, and secret values are never logged or included in raised exceptions.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx

from app.adapters.protocols import SynthesizedAudioChunk
from app.adapters.tts.models import (
    DEFAULT_BULBUL_VOICE,
    SUPPORTED_BULBUL_SAMPLE_RATES_HZ,
    TTS_MODEL_BULBUL_V4,
    TTS_PROVIDER_BULBUL,
    MissingTTSCredentialsError,
    TTSSynthesisError,
    format_sample_spec,
    normalize_sarvam_language,
    validate_bulbul_v4_voice,
)
from app.contracts.session import AudioFormat

DEFAULT_SARVAM_TTS_BASE_URL = "https://api.sarvam.ai"
DEFAULT_MAX_TEXT_CHARS = 2_000


@dataclass(slots=True)
class _ActiveStream:
    run_id: int
    cancelled: bool = False
    response: httpx.Response | None = None


class BulbulV4TTSAdapter:
    """Streaming adapter implementing TTSAdapter for Sarvam Bulbul v4 Flash."""

    provider_id = TTS_PROVIDER_BULBUL
    model_id = TTS_MODEL_BULBUL_V4
    supports_streaming = True
    uses_external_network = True

    def __init__(
        self,
        *,
        api_key: str | None,
        voice_id: str = DEFAULT_BULBUL_VOICE,
        controls: dict | None = None,
        base_url: str = DEFAULT_SARVAM_TTS_BASE_URL,
        model_id: str = TTS_MODEL_BULBUL_V4,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key.strip() if api_key else ""
        self._controls = controls or {}
        self.voice_id = validate_bulbul_v4_voice(voice_id)
        self.model_id = model_id
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._run_counter = 0
        self._active_stream: _ActiveStream | None = None

    @asynccontextmanager
    async def _borrow_client(self, timeout: httpx.Timeout):
        if self._transport is not None:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                yield client
            return
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=timeout,
                limits=httpx.Limits(max_keepalive_connections=6, keepalive_expiry=60.0),
            )
        yield self._client

    def _validate_request(self, text: str, audio_format: AudioFormat) -> str:
        if not self._api_key:
            raise MissingTTSCredentialsError()
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Synthesis text cannot be empty.")
        if len(cleaned) > DEFAULT_MAX_TEXT_CHARS:
            raise ValueError(
                f"Synthesis text length ({len(cleaned)}) exceeds {DEFAULT_MAX_TEXT_CHARS} characters."
            )
        if audio_format.encoding != "pcm_s16le":
            raise ValueError(
                f"Bulbul v4 Flash adapter expects pcm_s16le; received {audio_format.encoding!r}."
            )
        if audio_format.channels != 1:
            raise ValueError(
                f"Bulbul v4 Flash adapter expects 1 mono channel; received {audio_format.channels}."
            )
        if audio_format.sample_rate_hz not in SUPPORTED_BULBUL_SAMPLE_RATES_HZ:
            raise ValueError(
                f"Unsupported Bulbul v4 Flash sample rate {audio_format.sample_rate_hz} Hz. "
                f"Supported: {sorted(SUPPORTED_BULBUL_SAMPLE_RATES_HZ)}."
            )
        return cleaned

    def _build_chunk(
        self,
        pcm_bytes: bytes,
        *,
        audio_format: AudioFormat,
        is_final: bool,
        char_count: int,
        language_code: str,
        requested_language: str | None,
    ) -> SynthesizedAudioChunk:
        return SynthesizedAudioChunk(
            pcm_bytes=pcm_bytes,
            sample_rate_hz=audio_format.sample_rate_hz,
            channels=audio_format.channels,
            encoding=audio_format.encoding,
            is_synthetic=False,
            is_final=is_final,
            voice=self.voice_id,
            provider=self.provider_id,
            metadata={
                "model": self.model_id,
                "voice": self.voice_id,
                "char_count": char_count,
                "language_code": language_code,
                "requested_language": requested_language,
                "codec": "linear16",
                "sample_format": format_sample_spec(
                    audio_format.encoding,
                    audio_format.channels,
                    audio_format.sample_rate_hz,
                ),
            },
        )

    async def synthesize(
        self,
        text: str,
        audio_format: AudioFormat,
        *,
        language: str | None = None,
    ) -> AsyncIterator[SynthesizedAudioChunk]:
        cleaned_text = self._validate_request(text, audio_format)
        language_code = normalize_sarvam_language(language)
        char_count = len(cleaned_text)
        frame_bytes = max(2, audio_format.bytes_per_frame)

        self._run_counter += 1
        stream_state = _ActiveStream(run_id=self._run_counter)
        self._active_stream = stream_state

        url = f"{self._base_url}/text-to-speech/stream"
        headers = {
            "api-subscription-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "application/octet-stream",
        }
        payload = {
            "model": self.model_id,
            "text": cleaned_text,
            "language_code": language_code,
            "speaker": self.voice_id,
            "speech_sample_rate": audio_format.sample_rate_hz,
            "output_audio_codec": "linear16",
            **self._controls,
        }

        timeout = httpx.Timeout(
            connect=min(self._timeout_seconds, 10.0),
            read=self._timeout_seconds,
            write=min(self._timeout_seconds, 10.0),
            pool=min(self._timeout_seconds, 10.0),
        )

        buffer = bytearray()
        pending_frame: bytes | None = None

        try:
            async with self._borrow_client(timeout) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    stream_state.response = response
                    if stream_state.cancelled:
                        return

                    if response.status_code == 401 or response.status_code == 403:
                        raise TTSSynthesisError(
                            f"Sarvam Bulbul v4 Flash rejected credentials (HTTP {response.status_code}). "
                            "Verify SARVAM_API_KEY on the backend; MISTRAL_KEY cannot authenticate Sarvam.",
                            code="tts_auth_failed",
                            retryable=False,
                            status_code=response.status_code,
                        )
                    if response.status_code >= 400:
                        raise TTSSynthesisError(
                            f"Sarvam Bulbul v4 Flash synthesis failed (HTTP {response.status_code}).",
                            code="tts_synthesis_failed",
                            retryable=(response.status_code >= 500 or response.status_code == 429),
                            status_code=response.status_code,
                        )

                    async for raw_chunk in response.aiter_bytes():
                        if stream_state.cancelled:
                            return
                        if not raw_chunk:
                            continue
                        buffer.extend(raw_chunk)

                        while len(buffer) >= frame_bytes:
                            if stream_state.cancelled:
                                return
                            next_frame = bytes(buffer[:frame_bytes])
                            del buffer[:frame_bytes]

                            if pending_frame is not None:
                                yield self._build_chunk(
                                    pending_frame,
                                    audio_format=audio_format,
                                    is_final=False,
                                    char_count=char_count,
                                    language_code=language_code,
                                    requested_language=language,
                                )
                            pending_frame = next_frame

            if stream_state.cancelled:
                return

            # Flush remaining complete 16-bit PCM samples (drop any dangling half-sample byte).
            even_tail = (len(buffer) // 2) * 2
            if even_tail > 0:
                if pending_frame is not None:
                    yield self._build_chunk(
                        pending_frame,
                        audio_format=audio_format,
                        is_final=False,
                        char_count=char_count,
                        language_code=language_code,
                        requested_language=language,
                    )
                pending_frame = bytes(buffer[:even_tail])

            if pending_frame is not None:
                yield self._build_chunk(
                    pending_frame,
                    audio_format=audio_format,
                    is_final=True,
                    char_count=char_count,
                    language_code=language_code,
                    requested_language=language,
                )
        except asyncio.CancelledError:
            stream_state.cancelled = True
            raise
        except TTSSynthesisError:
            raise
        except httpx.TimeoutException as exc:
            if stream_state.cancelled:
                return
            raise TTSSynthesisError(
                f"Sarvam Bulbul v4 Flash request timed out ({type(exc).__name__}).",
                code="tts_timeout",
                retryable=True,
            ) from None
        except httpx.HTTPError as exc:
            if stream_state.cancelled:
                return
            raise TTSSynthesisError(
                f"Sarvam Bulbul v4 Flash stream interrupted ({type(exc).__name__}).",
                code="tts_stream_error",
                retryable=True,
            ) from None
        finally:
            if self._active_stream is stream_state:
                self._active_stream = None

    async def cancel(self) -> None:
        stream_state = self._active_stream
        if stream_state is None:
            return
        stream_state.cancelled = True
        response = stream_state.response
        if response is not None:
            try:
                await response.aclose()
            except Exception:  # noqa: BLE001 — cancellation cleanup must stay safe
                pass
