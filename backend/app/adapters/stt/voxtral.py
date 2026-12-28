"""Voxtral batch and realtime recognition on the shared turn boundary."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import wave
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from app.adapters.dialogue.emi_domain import detect_language
from app.adapters.protocols import TranscriptResult
from app.adapters.stt.audio_convert import pcm_duration_ms
from app.adapters.stt.saaras_v4 import (
    STTConfigurationError,
    STTStreamError,
    WebSocketLike,
    WSConnector,
    _default_ws_connector,
    detect_script,
)
from app.clock import Clock, SystemClock
from app.contracts.session import AudioFormat

VOXTRAL_BATCH_MODEL = "voxtral-mini-transcribe-3-1"
VOXTRAL_SMALL_BATCH_MODEL = "voxtral-small-transcribe-3-1"
VOXTRAL_REALTIME_MODEL = "voxtral-mini-transcribe-realtime-3-1"
VOXTRAL_TRANSCRIPTIONS_URL = "https://api.mistral.ai/v1/audio/transcriptions"
VOXTRAL_REALTIME_URL = "wss://api.mistral.ai/v1/audio/transcriptions/realtime"
EMI_CONTEXT_BIAS = [
    "Velora Finserve",
    "EMI",
    "KFS",
    "Aarav",
    "kavach",
    "May",
    "June",
    "installment",
    "instalment",
    "debited",
    "overdue",
    "reconciliation",
    "complaint",
    "AutoPay",
    "rupees",
    "haan",
    "nahi",
    "kist",
    "shikayat",
    "ruko",
]
_ALLOWED_EN_HI = frozenset({"en", "hi"})


def _normalize_voxtral_language(language: str | None) -> tuple[str | None, bool]:
    """Return (pinned_iso_code, restrict_to_en_hi) for Voxtral batch/realtime adapters."""
    raw = (language or "").strip().lower().replace("_", "-")
    if raw in {"", "auto", "all"}:
        return None, False
    if raw in {"en-hi", "hi-en", "en+hi", "hinglish", "hx", "codemix"}:
        return None, True
    base = raw.split("-", 1)[0]
    if base in _ALLOWED_EN_HI:
        return base, False
    return None, False


@dataclass(slots=True)
class _Turn:
    audio_format: AudioFormat
    started_ms: float
    pcm: bytearray = field(default_factory=bytearray)


def _validate_start(api_key: str, audio_format: AudioFormat) -> None:
    if not api_key:
        raise STTConfigurationError(
            "missing_mistral_api_key", "MISTRAL_KEY is not configured on the backend.",
        )
    if (audio_format.encoding, audio_format.channels, audio_format.sample_width_bytes) != (
        "pcm_s16le", 1, 2,
    ) or audio_format.sample_rate_hz not in {16_000, 24_000}:
        raise STTConfigurationError(
            "unsupported_stt_audio_format", "Voxtral requires 16 or 24 kHz mono PCM s16le.",
        )


def _transcript_result(
    provider_id: str,
    data: dict[str, Any],
    input_audio_ms: float,
    elapsed_ms: float,
    *,
    supports_partials: bool = False,
    first_partial_ms: float | None = None,
) -> TranscriptResult:
    raw_text = data.get("text")
    if not isinstance(raw_text, str):
        raise STTStreamError("stt_invalid_response", "Voxtral returned an invalid transcript.")
    text = raw_text.strip()
    usage = data.get("usage")
    seconds = usage.get("prompt_audio_seconds") if isinstance(usage, dict) else None
    reported = isinstance(seconds, (int, float)) and 0 <= seconds < float("inf")
    duration_ms = 1_000 * seconds if reported else input_audio_ms
    language = data.get("language")
    return TranscriptResult(
        text=text or None,
        is_final=True,
        language={"en": "en-IN", "hi": "hi-IN"}.get(language, language) if isinstance(language, str) else None,
        billable_audio_ms=duration_ms,
        partials_available=supports_partials,
        provider=provider_id,
        metadata={
            "model": provider_id,
            "script": detect_script(text),
            "first_partial_ms": first_partial_ms,
            "final_ms": elapsed_ms,
            "billable_duration_source": "provider_reported" if reported else "local_pcm_estimate",
            "partials_status": "available" if supports_partials else "unavailable",
        },
    )


class VoxtralSTTAdapter:
    """Submit each committed voice turn as an in-memory WAV for transcription."""

    supports_partials = False
    uses_external_network = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = VOXTRAL_BATCH_MODEL,
        language: str | None = None,
        clock: Clock | None = None,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.model = self.provider_id = model
        self._pinned_language, self._restrict_en_hi = _normalize_voxtral_language(language)
        self._clock = clock or SystemClock()
        self._timeout = timeout_seconds
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._turn: _Turn | None = None
        self._request: asyncio.Task[dict[str, Any]] | None = None

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        await self.cancel()
        _validate_start(self._api_key, audio_format)
        self._turn = _Turn(audio_format, self._clock.monotonic_ms())

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        if self._turn is None:
            raise STTStreamError("stt_turn_inactive", "Voxtral has no active turn.")
        if len(pcm_bytes) % 2:
            raise STTStreamError("stt_audio_alignment", "Voxtral received an incomplete PCM sample.")
        self._turn.pcm.extend(pcm_bytes)
        return []

    async def _transcribe(self, turn: _Turn, *, force_language: str | None = None) -> dict[str, Any]:
        audio_file = io.BytesIO()
        with wave.open(audio_file, "wb") as wav:
            wav.setparams((1, 2, turn.audio_format.sample_rate_hz, 0, "NONE", "not compressed"))
            wav.writeframes(turn.pcm)
        form_data: dict[str, Any] = {
            "model": self.model,
            "return_language": "true",
            "context_bias": EMI_CONTEXT_BIAS,
        }
        effective_lang = force_language if force_language is not None else self._pinned_language
        if effective_lang is not None:
            form_data["language"] = effective_lang
        try:
            if self._transport is not None:
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                    response = await client.post(
                        VOXTRAL_TRANSCRIPTIONS_URL,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        data=form_data,
                        files={"file": ("turn.wav", audio_file.getvalue(), "audio/wav")},
                    )
            else:
                if self._client is None or self._client.is_closed:
                    self._client = httpx.AsyncClient(
                        timeout=self._timeout,
                        limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=60.0),
                    )
                response = await self._client.post(
                    VOXTRAL_TRANSCRIPTIONS_URL,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    data=form_data,
                    files={"file": ("turn.wav", audio_file.getvalue(), "audio/wav")},
                )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            code = {401: "stt_auth_failed", 403: "stt_auth_failed", 429: "stt_rate_limited"}.get(
                status, "stt_stream_error",
            )
            raise STTStreamError(code, f"Voxtral transcription failed with HTTP {status}.") from None
        except httpx.TimeoutException:
            raise STTStreamError("stt_timeout", "Voxtral transcription timed out.") from None
        except httpx.HTTPError:
            raise STTStreamError("stt_connection_failed", "Voxtral transcription connection failed.") from None
        except ValueError:
            raise STTStreamError("stt_invalid_response", "Voxtral returned an invalid response.") from None
        if not isinstance(data, dict):
            raise STTStreamError("stt_invalid_response", "Voxtral returned an invalid response.")
        return data

    async def end_turn(self) -> TranscriptResult:
        turn, self._turn = self._turn, None
        if turn is None or not turn.pcm:
            return TranscriptResult(None, True, billable_audio_ms=0.0, provider=self.provider_id)
        request = asyncio.create_task(self._transcribe(turn))
        self._request = request
        try:
            data = await request
        finally:
            if self._request is request:
                self._request = None

        rejected_language: str | None = None
        if self._restrict_en_hi:
            detected = data.get("language")
            if isinstance(detected, str) and detected.strip():
                base_lang = detected.strip().lower().replace("_", "-").split("-", 1)[0]
                if base_lang not in _ALLOWED_EN_HI:
                    rejected_language = detected.strip()
                    raw = data.get("text")
                    hint = detect_language(raw if isinstance(raw, str) else None)
                    retry_language = "hi" if hint != "en-IN" else "en"
                    retry_req = asyncio.create_task(self._transcribe(turn, force_language=retry_language))
                    self._request = retry_req
                    try:
                        data = await retry_req
                    finally:
                        if self._request is retry_req:
                            self._request = None

        result = _transcript_result(
            self.provider_id,
            data,
            pcm_duration_ms(len(turn.pcm), turn.audio_format),
            round(self._clock.monotonic_ms() - turn.started_ms, 3),
        )
        if rejected_language is not None:
            result.metadata["language_guard_retried"] = True
            result.metadata["rejected_language"] = rejected_language
        return result

    async def cancel(self) -> None:
        self._turn = None
        if self._request is not None:
            self._request.cancel()
            self._request = None

    async def close(self) -> None:
        await self.cancel()
        client, self._client = self._client, None
        if client is not None and not client.is_closed:
            await client.aclose()


@dataclass(slots=True)
class _RealtimeTurn:
    audio_format: AudioFormat
    started_ms: float
    ws: WebSocketLike | None = None
    reader: asyncio.Task[dict[str, Any]] | None = None
    bytes_sent: int = 0
    deltas: list[str] = field(default_factory=list)
    last_emitted_delta_count: int = 0
    first_partial_ms: float | None = None
    finalizing: bool = False


class VoxtralRealtimeSTTAdapter:
    """Stream a voice turn over a server-side socket while local VAD owns the endpoint."""

    uses_external_network = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = VOXTRAL_REALTIME_MODEL,
        language: str | None = None,
        clock: Clock | None = None,
        timeout_seconds: float = 10.0,
        ws_connector: WSConnector | None = None,
        partials_enabled: bool = True,
        target_streaming_delay_ms: int = 240,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.model = self.provider_id = model
        self._pinned_language, self._restrict_en_hi = _normalize_voxtral_language(language)
        self.supports_partials = partials_enabled
        self._target_streaming_delay_ms = max(80, int(target_streaming_delay_ms))
        self._clock = clock or SystemClock()
        self._timeout = timeout_seconds
        self._connect = ws_connector or _default_ws_connector
        self._turn: _RealtimeTurn | None = None
        self._closing: set[asyncio.Task] = set()
        self._standby: tuple[AudioFormat, WebSocketLike] | None = None
        self._prewarm_task: asyncio.Task[None] | None = None

    async def _connect_and_configure(self, audio_format: AudioFormat) -> WebSocketLike:
        query = urlencode({"model": self.model})
        ws = await self._connect(
            f"{VOXTRAL_REALTIME_URL}?{query}", {"Authorization": f"Bearer {self._api_key}"},
        )
        try:
            await self._receive_event(ws)
            session_cfg: dict[str, Any] = {
                "audio_format": {"encoding": "pcm_s16le", "sample_rate": audio_format.sample_rate_hz},
                "target_streaming_delay_ms": self._target_streaming_delay_ms,
                "context_bias": EMI_CONTEXT_BIAS,
            }
            if self._pinned_language is not None:
                session_cfg["language"] = self._pinned_language
            await ws.send(json.dumps({"type": "session.update", "session": session_cfg}))
            try:
                event = await self._receive_event(ws)
            except STTStreamError:
                if "language" not in session_cfg:
                    raise
                logging.getLogger(__name__).warning(
                    "Voxtral realtime rejected language pin in session.update; retrying without language."
                )
                session_cfg.pop("language", None)
                await ws.send(json.dumps({"type": "session.update", "session": session_cfg}))
                event = await self._receive_event(ws)
            if event.get("type") != "session.updated":
                raise STTStreamError("stt_invalid_response", "Voxtral did not confirm the realtime session.")
            return ws
        except BaseException:
            try:
                await asyncio.wait_for(ws.close(), timeout=1.0)
            except Exception:
                pass
            raise

    async def _close_standby(self) -> None:
        standby, self._standby = self._standby, None
        if standby is not None:
            _, ws = standby
            try:
                await asyncio.wait_for(ws.close(), timeout=1.0)
            except Exception:
                pass

    async def prewarm(self, audio_format: AudioFormat) -> None:
        """Open and configure a standby WebSocket so the next turn streams with 0ms connect delay."""
        if self._standby is not None and self._standby[0] == audio_format:
            return
        await self._close_standby()
        try:
            _validate_start(self._api_key, audio_format)
            async with asyncio.timeout(self._timeout):
                ws = await self._connect_and_configure(audio_format)
            self._standby = (audio_format, ws)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — prewarm failure must never disrupt an active call
            return

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        await self.cancel()
        _validate_start(self._api_key, audio_format)
        turn = _RealtimeTurn(audio_format, self._clock.monotonic_ms())
        self._turn = turn
        if self._standby is not None:
            standby_fmt, ws = self._standby
            self._standby = None
            if standby_fmt == audio_format:
                turn.ws = ws
                turn.reader = asyncio.create_task(self._read_transcript(turn, ws))
            else:
                try:
                    await asyncio.wait_for(ws.close(), timeout=1.0)
                except Exception:
                    pass

    async def _receive_event(self, ws: WebSocketLike) -> dict[str, Any]:
        try:
            event = json.loads(await ws.recv())
        except Exception:
            raise STTStreamError("stt_disconnected", "Voxtral realtime connection closed.") from None
        if not isinstance(event, dict) or event.get("type") == "error":
            raise STTStreamError("stt_stream_error", "Voxtral rejected the realtime session or audio.")
        return event

    async def _open(self, turn: _RealtimeTurn) -> WebSocketLike:
        try:
            async with asyncio.timeout(self._timeout):
                ws = await self._connect_and_configure(turn.audio_format)
                turn.ws = ws
                if self._turn is not turn:
                    await self._close(turn)
                    raise asyncio.CancelledError
                turn.reader = asyncio.create_task(self._read_transcript(turn, ws))
                return ws
        except asyncio.CancelledError:
            await self._close(turn)
            raise
        except STTStreamError:
            await self._close(turn)
            raise
        except TimeoutError:
            await self._close(turn)
            raise STTStreamError("stt_timeout", "Voxtral realtime connection timed out.") from None
        except Exception as exc:
            await self._close(turn)
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in {401, 403}:
                raise STTStreamError("stt_auth_failed", "Voxtral realtime rejected Mistral credentials.") from None
            raise STTStreamError("stt_connection_failed", "Voxtral realtime connection failed.") from None

    async def _read_transcript(self, turn: _RealtimeTurn, ws: WebSocketLike) -> dict[str, Any]:
        while True:
            event = await self._receive_event(ws)
            event_type = event.get("type")
            if event_type == "transcription.done":
                return event
            text = event.get("text")
            if event_type == "transcription.text.delta" and isinstance(text, str) and text:
                turn.deltas.append(text)
                if self.supports_partials and turn.first_partial_ms is None and text.strip():
                    turn.first_partial_ms = round(self._clock.monotonic_ms() - turn.started_ms, 3)

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        turn = self._turn
        if turn is None or turn.finalizing:
            raise STTStreamError("stt_turn_inactive", "Voxtral has no active turn.")
        if len(pcm_bytes) % 2:
            raise STTStreamError("stt_audio_alignment", "Voxtral received an incomplete PCM sample.")
        if not pcm_bytes:
            return []
        ws = turn.ws or await self._open(turn)
        if turn.reader is not None and turn.reader.done():
            await turn.reader
            raise STTStreamError("stt_disconnected", "Voxtral ended the realtime stream early.")
        try:
            await ws.send(json.dumps({"type": "input_audio.append", "audio": base64.b64encode(pcm_bytes).decode()}))
        except Exception:
            raise STTStreamError("stt_disconnected", "Voxtral realtime connection closed.") from None
        turn.bytes_sent += len(pcm_bytes)
        if not self.supports_partials or turn.last_emitted_delta_count == len(turn.deltas):
            return []
        turn.last_emitted_delta_count = len(turn.deltas)
        text = "".join(turn.deltas).strip()
        if not text:
            return []
        return [TranscriptResult(
            text, False, partials_available=True, provider=self.provider_id,
            metadata={"first_partial_ms": turn.first_partial_ms, "model": self.model},
        )]

    async def end_turn(self) -> TranscriptResult:
        turn = self._turn
        if turn is None or turn.finalizing:
            return TranscriptResult(None, True, billable_audio_ms=0.0, provider=self.provider_id)
        turn.finalizing = True
        try:
            if turn.ws is None or turn.reader is None:
                return TranscriptResult(None, True, billable_audio_ms=0.0, provider=self.provider_id)
            async with asyncio.timeout(self._timeout):
                await turn.ws.send(json.dumps({"type": "input_audio.end"}))
                data = await turn.reader
            return _transcript_result(
                self.provider_id, data, pcm_duration_ms(turn.bytes_sent, turn.audio_format),
                round(self._clock.monotonic_ms() - turn.started_ms, 3),
                supports_partials=self.supports_partials, first_partial_ms=turn.first_partial_ms,
            )
        except TimeoutError:
            raise STTStreamError("stt_timeout", "Voxtral did not finalize the realtime transcript.") from None
        except STTStreamError:
            raise
        except Exception:
            raise STTStreamError("stt_disconnected", "Voxtral realtime connection closed.") from None
        finally:
            if self._turn is turn:
                self._turn = None
            # A finished socket belongs only to this turn. Don't delay dialogue
            # while the remote peer completes its WebSocket close handshake.
            task = asyncio.create_task(self._close(turn))
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)
            await asyncio.wait({task}, timeout=0.01)

    async def _close(self, turn: _RealtimeTurn) -> None:
        reader, turn.reader = turn.reader, None
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        ws, turn.ws = turn.ws, None
        if ws is not None:
            try:
                await asyncio.wait_for(ws.close(), timeout=1.0)
            except Exception:
                pass

    async def cancel(self) -> None:
        turn, self._turn = self._turn, None
        if turn is not None:
            await self._close(turn)

    async def close(self) -> None:
        task, self._prewarm_task = self._prewarm_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._close_standby()
        await self.cancel()
        if self._closing:
            await asyncio.gather(*self._closing, return_exceptions=True)
