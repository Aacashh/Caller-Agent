"""Sarvam Saaras v4 realtime streaming STT adapter (Ticket #2).

Uses Sarvam's WebSocket endpoint (`wss://api.sarvam.ai/speech-to-text-realtime/ws`)
strictly from the backend with `Api-Subscription-Key` passed in handshake headers.
MISTRAL_KEY cannot authenticate Sarvam and is never substituted here.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from urllib.parse import urlencode

from app.adapters.protocols import TranscriptResult
from app.adapters.stt.audio_convert import (
    Pcm16MonoResampler,
    STTFormatError,
    pcm_duration_ms,
    validate_saaras_audio_format,
)
from app.clock import Clock, SystemClock
from app.contracts.session import AudioFormat

SAARAS_V4_WS_URL = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
SAARAS_V4_MODEL = "saaras:v4"
SUPPORTED_SAARAS_MODELS: tuple[str, ...] = ("saaras:v4",)
SUPPORTED_SAARAS_MODES: tuple[str, ...] = (
    "codemix",
    "transcribe",
    "translate",
    "verbatim",
    "translit",
)


class STTAdapterError(RuntimeError):
    """Base sanitized STT error safe to emit to events and browser UI."""

    def __init__(self, code: str, message: str, *, recoverable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recoverable = recoverable


class STTConfigurationError(STTAdapterError):
    """Raised before connecting when model, mode, audio format, or credentials are invalid."""


class STTStreamError(STTAdapterError):
    """Raised when the Sarvam WebSocket handshake or stream fails or disconnects."""


class WebSocketLike(Protocol):
    """Minimal async WebSocket surface enabling offline unit tests without network access."""

    async def send(self, message: str | bytes) -> Any: ...

    async def recv(self) -> str | bytes: ...

    async def close(self) -> Any: ...


WSConnector = Callable[[str, dict[str, str]], Awaitable[WebSocketLike]]


async def _default_ws_connector(url: str, headers: dict[str, str]) -> WebSocketLike:
    import websockets

    # websockets >= 14 uses `additional_headers`.
    return await websockets.connect(url, additional_headers=headers, open_timeout=10)


def detect_script(text: str) -> str:
    """Classify text script as latin, devanagari, mixed, or other without mutating the string."""
    has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in text)
    has_latin = any(("A" <= ch <= "Z") or ("a" <= ch <= "z") for ch in text)
    if has_devanagari and has_latin:
        return "mixed"
    if has_devanagari:
        return "devanagari"
    if has_latin:
        return "latin"
    return "other"


def validate_saaras_model_and_mode(model: str, mode: str) -> None:
    if model not in SUPPORTED_SAARAS_MODELS:
        raise STTConfigurationError(
            code="invalid_stt_model",
            message=(
                f"Model {model!r} is not approved for Saaras v4 adapter. "
                f"Allowed: {list(SUPPORTED_SAARAS_MODELS)}."
            ),
            recoverable=True,
        )
    if mode not in SUPPORTED_SAARAS_MODES:
        raise STTConfigurationError(
            code="invalid_stt_mode",
            message=(
                f"Mode {mode!r} is not supported by Saaras v4. "
                f"Allowed: {list(SUPPORTED_SAARAS_MODES)}."
            ),
            recoverable=True,
        )


def build_saaras_ws_url(
    *,
    base_url: str = SAARAS_V4_WS_URL,
    model: str = SAARAS_V4_MODEL,
    mode: str = "codemix",
    language_code: str = "auto",
    sample_rate_hz: int = 16_000,
    stream_type: str = "balanced",
) -> str:
    """Build Saaras v4 realtime WebSocket URL (never places API credentials in query params)."""
    params = {
        "model": model,
        "mode": mode,
        "language_code": language_code,
        "encoding": "linear16",
        "sample_rate": str(sample_rate_hz),
        "endpointing": "manual",
        "stream_type": stream_type,
    }
    return f"{base_url}?{urlencode(params)}"


def _extract_language(msg: dict[str, Any], fallback: str | None) -> str | None:
    lang = msg.get("language_code") or msg.get("language")
    if isinstance(lang, str) and lang.strip():
        return lang.strip()
    return fallback


def _extract_duration_ms(msg: dict[str, Any]) -> float | None:
    raw_s = msg.get("audio_duration_s")
    if isinstance(raw_s, (int, float)) and raw_s >= 0:
        return round(float(raw_s) * 1000.0, 2)
    raw_ms = msg.get("audio_duration_ms")
    if isinstance(raw_ms, (int, float)) and raw_ms >= 0:
        return round(float(raw_ms), 2)
    return None


def _sanitize_provider_error_code(raw_code: Any) -> tuple[str, str]:
    """Map provider error codes to static safe messages without copying provider payloads."""
    try:
        numeric = int(raw_code)
    except (TypeError, ValueError):
        numeric = 0
    if numeric in {401, 403}:
        return (
            "stt_auth_failed",
            "Sarvam Saaras v4 rejected the API key. Check SARVAM_API_KEY on the backend.",
        )
    if numeric == 429:
        return (
            "stt_rate_limited",
            "Sarvam Saaras v4 rate limit reached. Retry or switch to offline fixture.",
        )
    return (
        "stt_stream_error",
        "Sarvam Saaras v4 returned a stream error. Switch to offline fixture or retry.",
    )


class SaarasV4STTAdapter:
    """Server-side streaming adapter for Sarvam Saaras v4 with code-mixed final transcripts."""

    provider_id = "saaras-v4"
    supports_partials = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_key_loader: Callable[[], str | None] | None = None,
        model: str = SAARAS_V4_MODEL,
        mode: str = "codemix",
        language_code: str = "auto",
        ws_url: str = SAARAS_V4_WS_URL,
        ws_connector: WSConnector | None = None,
        clock: Clock | None = None,
        use_binary_frames: bool = True,
        connect_timeout_s: float = 10.0,
        finalize_timeout_s: float = 8.0,
        partials_enabled: bool = True,
    ) -> None:
        self._explicit_api_key = api_key.strip() if api_key else None
        self._api_key_loader = api_key_loader
        self.model = model
        self.mode = mode
        self.language_code = language_code
        self._ws_url = ws_url
        self._ws_connector: WSConnector = ws_connector or _default_ws_connector
        self._clock: Clock = clock or SystemClock()
        self._use_binary_frames = use_binary_frames
        self._connect_timeout_s = connect_timeout_s
        self._finalize_timeout_s = finalize_timeout_s
        self.supports_partials = bool(partials_enabled)

        self._ws: WebSocketLike | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._turn_generation = 0
        self._active_turn_id: str | None = None
        self._audio_format: AudioFormat | None = None
        self._wire_rate_hz: int | None = None
        self._resampler: Pcm16MonoResampler | None = None
        self._conversion_required = False

        self._turn_start_ms = 0.0
        self._first_partial_ms: float | None = None
        self._final_ms: float | None = None
        self._bytes_received = 0
        self._detected_language: str | None = None
        self._provider_audio_duration_ms: float | None = None
        self._partial_queue: asyncio.Queue[TranscriptResult] = asyncio.Queue()
        self._final_event = asyncio.Event()
        self._final_result: TranscriptResult | None = None
        self._finalized_turns: set[str] = set()
        self._stream_error: STTStreamError | None = None
        self._session_begun = asyncio.Event()

    def _resolve_api_key(self) -> str | None:
        if self._explicit_api_key:
            return self._explicit_api_key
        if self._api_key_loader is not None:
            loaded = self._api_key_loader()
            return loaded.strip() if loaded else None
        return None

    def validate_before_connect(self, audio_format: AudioFormat) -> tuple[int, bool]:
        """Validate model, mode, audio format, and SARVAM_API_KEY before opening any socket."""
        validate_saaras_model_and_mode(self.model, self.mode)
        try:
            wire_rate_hz, conversion_required = validate_saaras_audio_format(audio_format)
        except STTFormatError as exc:
            raise STTConfigurationError(
                code="unsupported_stt_audio_format",
                message=str(exc),
                recoverable=True,
            ) from None

        if not self._resolve_api_key():
            raise STTConfigurationError(
                code="missing_sarvam_api_key",
                message=(
                    "SARVAM_API_KEY is not configured on the backend. "
                    "MISTRAL_KEY cannot authenticate Sarvam Saaras v4. "
                    "Set SARVAM_API_KEY in backend .env or select 'fixture-saaras-v4'."
                ),
                recoverable=True,
            )
        return wire_rate_hz, conversion_required

    def _elapsed_turn_ms(self) -> float:
        return round(max(0.0, self._clock.monotonic_ms() - self._turn_start_ms), 3)

    def _drain_partials(self) -> list[TranscriptResult]:
        items: list[TranscriptResult] = []
        while not self._partial_queue.empty():
            try:
                items.append(self._partial_queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return items

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        _ = session_id
        # Close any prior reader/stream so late events cannot leak into this turn.
        await self.cancel()

        wire_rate_hz, conversion_required = self.validate_before_connect(audio_format)
        api_key = self._resolve_api_key()
        assert api_key is not None  # guaranteed by validate_before_connect

        self._turn_generation += 1
        generation = self._turn_generation
        self._active_turn_id = turn_id
        self._audio_format = audio_format
        self._wire_rate_hz = wire_rate_hz
        self._conversion_required = conversion_required
        # Initialize exactly one resampler per turn/stream.
        self._resampler = (
            Pcm16MonoResampler(audio_format.sample_rate_hz, wire_rate_hz)
            if conversion_required
            else None
        )

        self._turn_start_ms = self._clock.monotonic_ms()
        self._first_partial_ms = None
        self._final_ms = None
        self._bytes_received = 0
        self._detected_language = None if self.language_code == "auto" else self.language_code
        self._provider_audio_duration_ms = None
        self._partial_queue = asyncio.Queue()
        self._final_event = asyncio.Event()
        self._final_result = None
        self._stream_error = None
        self._session_begun = asyncio.Event()

        url = build_saaras_ws_url(
            base_url=self._ws_url,
            model=self.model,
            mode=self.mode,
            language_code=self.language_code,
            sample_rate_hz=wire_rate_hz,
        )
        headers = {"Api-Subscription-Key": api_key}

        try:
            ws = await asyncio.wait_for(
                self._ws_connector(url, headers),
                timeout=self._connect_timeout_s,
            )
        except TimeoutError:
            raise STTStreamError(
                code="stt_timeout",
                message="Timed out connecting to Sarvam Saaras v4 streaming endpoint.",
                recoverable=True,
            ) from None
        except STTAdapterError:
            raise
        except Exception as exc:  # noqa: BLE001 — never leak raw exception text or headers
            status_code = getattr(exc, "status_code", None)
            if status_code is None:
                response = getattr(exc, "response", None)
                status_code = getattr(response, "status_code", None)
            if status_code in {401, 403}:
                code, message = _sanitize_provider_error_code(status_code)
                raise STTStreamError(code=code, message=message, recoverable=True) from None
            raise STTStreamError(
                code="stt_connection_failed",
                message=(
                    "Unable to connect to Sarvam Saaras v4 streaming endpoint. "
                    "Verify network access and SARVAM_API_KEY, or switch to offline fixture."
                ),
                recoverable=True,
            ) from None

        self._ws = ws
        self._reader_task = asyncio.create_task(self._read_loop(ws, generation, turn_id))
        try:
            await ws.send(json.dumps({"event": "speech_start"}))
        except Exception:  # noqa: BLE001 — sanitized disconnect
            await self.cancel()
            raise STTStreamError(
                code="stt_disconnected",
                message="Sarvam Saaras v4 stream disconnected before speech started.",
                recoverable=True,
            ) from None

    async def _read_loop(self, ws: WebSocketLike, generation: int, turn_id: str) -> None:
        try:
            while generation == self._turn_generation:
                raw = await ws.recv()
                if generation != self._turn_generation:
                    return
                if not isinstance(raw, str):
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                self._handle_server_message(msg, generation, turn_id)
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001 — sanitize disconnect; never expose raw payload
            if generation == self._turn_generation and not self._final_event.is_set():
                self._stream_error = STTStreamError(
                    code="stt_disconnected",
                    message="Sarvam Saaras v4 stream disconnected unexpectedly.",
                    recoverable=True,
                )
                self._final_event.set()

    def _handle_server_message(
        self, msg: dict[str, Any], generation: int, turn_id: str
    ) -> None:
        if generation != self._turn_generation:
            return
        event_name = msg.get("event")

        if event_name == "session.begin":
            self._session_begun.set()
            return

        if event_name == "transcript.partial":
            if not self.supports_partials or turn_id in self._finalized_turns:
                return
            text = msg.get("text", msg.get("transcript"))
            if not isinstance(text, str):
                return
            elapsed = self._elapsed_turn_ms()
            if self._first_partial_ms is None:
                self._first_partial_ms = elapsed
            lang = _extract_language(msg, self._detected_language)
            if lang:
                self._detected_language = lang
            self._partial_queue.put_nowait(
                TranscriptResult(
                    text=text,
                    is_final=False,
                    language=lang,
                    partials_available=True,
                    provider=self.provider_id,
                    metadata={
                        "fixture": False,
                        "model": self.model,
                        "mode": self.mode,
                        "script": detect_script(text),
                        "first_partial_ms": self._first_partial_ms,
                        "partial_offset_ms": elapsed,
                        "audio_converted": self._conversion_required,
                        "wire_sample_rate_hz": self._wire_rate_hz,
                    },
                )
            )
            return

        if event_name == "transcript.final":
            # Idempotent finalization: ignore repeated final events for the same turn.
            if turn_id in self._finalized_turns:
                return
            self._finalized_turns.add(turn_id)
            text = msg.get("text", msg.get("transcript"))
            clean_text = text if isinstance(text, str) else ""
            lang = _extract_language(msg, self._detected_language)
            if lang:
                self._detected_language = lang
            duration_ms = _extract_duration_ms(msg)
            if duration_ms is not None:
                self._provider_audio_duration_ms = duration_ms
            self._final_ms = self._elapsed_turn_ms()
            self._final_result = self._build_final_result(clean_text, lang)
            self._final_event.set()
            return

        if event_name == "session.end":
            duration_ms = _extract_duration_ms(msg)
            if duration_ms is not None:
                self._provider_audio_duration_ms = duration_ms
                if self._final_result is not None:
                    self._final_result = self._build_final_result(
                        self._final_result.text or "",
                        self._final_result.language,
                    )
            self._final_event.set()
            return

        if event_name == "error":
            code, safe_message = _sanitize_provider_error_code(msg.get("code"))
            self._stream_error = STTStreamError(code=code, message=safe_message, recoverable=True)
            self._final_event.set()

    def _build_final_result(self, text: str, language: str | None) -> TranscriptResult:
        if self._provider_audio_duration_ms is not None:
            billable_ms = self._provider_audio_duration_ms
            duration_source = "provider_reported"
        elif self._audio_format is not None:
            billable_ms = pcm_duration_ms(self._bytes_received, self._audio_format)
            duration_source = "local_pcm_estimate"
        else:
            billable_ms = 0.0
            duration_source = "unavailable"

        return TranscriptResult(
            text=text,
            is_final=True,
            language=language,
            billable_audio_ms=billable_ms,
            partials_available=self.supports_partials,
            provider=self.provider_id,
            metadata={
                "fixture": False,
                "model": self.model,
                "mode": self.mode,
                "script": detect_script(text),
                "first_partial_ms": self._first_partial_ms,
                "final_ms": self._final_ms,
                "billable_duration_source": duration_source,
                "partials_status": "available" if self.supports_partials else "unavailable",
                "audio_converted": self._conversion_required,
                "input_sample_rate_hz": (
                    self._audio_format.sample_rate_hz if self._audio_format else None
                ),
                "wire_sample_rate_hz": self._wire_rate_hz,
                "resampler_passes": self._resampler.conversion_count if self._resampler else 0,
            },
        )

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        _ = sample_offset
        if self._stream_error is not None:
            err = self._stream_error
            self._stream_error = None
            raise err
        if self._ws is None or self._audio_format is None:
            raise STTStreamError(
                code="stt_disconnected",
                message="Sarvam Saaras v4 stream is not connected.",
                recoverable=True,
            )

        self._bytes_received += len(pcm_bytes)
        payload = self._resampler.convert(pcm_bytes) if self._resampler is not None else pcm_bytes

        try:
            if payload:
                if self._use_binary_frames:
                    await self._ws.send(payload)
                else:
                    encoded = base64.b64encode(payload).decode("ascii")
                    await self._ws.send(json.dumps({"event": "audio_input", "audio": encoded}))
        except Exception:  # noqa: BLE001 — sanitized disconnect
            await self.cancel()
            raise STTStreamError(
                code="stt_disconnected",
                message="Sarvam Saaras v4 stream disconnected while sending audio.",
                recoverable=True,
            ) from None

        # Yield briefly so already-queued server messages can be read in unit/live loops.
        await asyncio.sleep(0)
        if self._stream_error is not None:
            err = self._stream_error
            self._stream_error = None
            raise err
        return self._drain_partials()

    async def end_turn(self) -> TranscriptResult:
        if self._final_result is not None:
            return self._final_result
        if self._stream_error is not None:
            err = self._stream_error
            self._stream_error = None
            await self.cancel()
            raise err
        if self._ws is None:
            raise STTStreamError(
                code="stt_disconnected",
                message="Sarvam Saaras v4 stream is not connected.",
                recoverable=True,
            )

        ws = self._ws
        try:
            await ws.send(json.dumps({"event": "speech_end"}))
            await ws.send(json.dumps({"event": "flush"}))
        except Exception:  # noqa: BLE001 — sanitized disconnect
            await self.cancel()
            raise STTStreamError(
                code="stt_disconnected",
                message="Sarvam Saaras v4 stream disconnected before finalization.",
                recoverable=True,
            ) from None

        try:
            await asyncio.wait_for(self._final_event.wait(), timeout=self._finalize_timeout_s)
        except TimeoutError:
            await self.cancel()
            raise STTStreamError(
                code="stt_timeout",
                message="Timed out waiting for Saaras v4 final transcript.",
                recoverable=True,
            ) from None

        if self._stream_error is not None:
            err = self._stream_error
            self._stream_error = None
            await self.cancel()
            raise err

        result = self._final_result
        await self.cancel()
        if result is None:
            raise STTStreamError(
                code="stt_disconnected",
                message="Sarvam Saaras v4 stream ended before returning a final transcript.",
                recoverable=True,
            )
        return result

    async def cancel(self) -> None:
        self._turn_generation += 1
        task = self._reader_task
        self._reader_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001 — cleanup must not leak provider exceptions
                pass
        self._drain_partials()
        self._active_turn_id = None
