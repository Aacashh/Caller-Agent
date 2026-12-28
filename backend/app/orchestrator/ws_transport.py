"""WebSocket transport bridging /ws/call to CallOrchestrator with strict origin checks."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from pydantic import ValidationError  # Ticket #3

from app.adapters.tts.models import TTSSynthesizeRequest  # Ticket #3
from app.clock import Clock
from app.config import Settings
from app.contracts.audio_frame import AudioFrameError, decode_audio_frame
from app.contracts.events import (
    CallEvent,
    CallReadyRequest,
    ClockSyncRequest,
    ControlMessageParseError,
    ErrorMessage,
    EventAckRequest,
    InterruptionEvaluateRequest,
    LookupConfigRequest,
    PlaybackAckRequest,
    PlaybackCancelRequest,
    SessionEndRequest,
    SessionRejectedMessage,
    SessionStartRequest,
    TurnEndRequest,
    TurnStartRequest,
    TurnTakingConfigRequest,
    TurnTextRequest,
    VadEvaluateRequest,
    parse_control_message,
)
from app.contracts.session import UnsupportedAudioFormatError
from app.observability.event_bus import EventBus
from app.orchestrator.session_manager import (
    CallOrchestrator,
    SessionManager,
    SessionProtocolError,
    UnsupportedSettingError,
)

logger = logging.getLogger(__name__)

WS_CLOSE_POLICY_VIOLATION = 1008
WS_CLOSE_SESSION_BUSY = 4409
WS_CLOSE_NORMAL = 1000


class WebSocketTransportSink:
    """Thread/task-safe outbound WebSocket sender implementing TransportSink."""

    concurrent_dialogue = True

    def __init__(self, websocket: WebSocket) -> None:
        self._ws = websocket
        self._send_lock = asyncio.Lock()
        self._closed = False

    def mark_closed(self) -> None:
        self._closed = True

    async def send_event(self, event: CallEvent) -> None:
        if self._closed:
            return
        async with self._send_lock:
            if not self._closed:
                await self._ws.send_text(event.model_dump_json())

    async def send_audio_frame(self, raw_frame: bytes) -> None:
        if self._closed:
            return
        async with self._send_lock:
            if not self._closed:
                await self._ws.send_bytes(raw_frame)

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self._closed:
            return
        async with self._send_lock:
            if not self._closed:
                await self._ws.send_text(json.dumps(payload))


async def _send_error(
    sink: WebSocketTransportSink,
    *,
    code: str,
    message: str,
    request_id: str | None = None,
    fatal: bool = False,
) -> None:
    msg = ErrorMessage(code=code, message=message, request_id=request_id, fatal=fatal)
    await sink.send_json(msg.model_dump())


async def handle_call_websocket(
    websocket: WebSocket,
    *,
    settings: Settings,
    session_manager: SessionManager,
    event_bus: EventBus,
    orchestrator_factory: Callable[[], CallOrchestrator] | None = None,
    clock: Clock | None = None,
) -> None:
    """Handle one browser or test client WebSocket session over /ws/call."""
    origin = websocket.headers.get("origin")
    if not settings.is_origin_allowed(origin):
        logger.warning("Rejected WebSocket connection from disallowed origin: %s", origin)
        await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Origin not allowed")
        return

    await websocket.accept()
    sink = WebSocketTransportSink(websocket)
    orchestrator: CallOrchestrator | None = None
    acquired_session_id: str | None = None

    try:
        # Step 1: Receive session.start within the handshake timeout.
        try:
            first_raw = await asyncio.wait_for(
                websocket.receive(),
                timeout=settings.handshake_timeout_seconds,
            )
        except TimeoutError:
            await _send_error(
                sink,
                code="handshake_timeout",
                message="Timed out waiting for session.start control message.",
                fatal=True,
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Handshake timeout")
            return

        if first_raw.get("type") == "websocket.disconnect":
            return
        if "text" not in first_raw or first_raw["text"] is None:
            await _send_error(
                sink,
                code="expected_session_start",
                message="First WebSocket message must be a JSON session.start control frame.",
                fatal=True,
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Expected session.start")
            return

        try:
            first_msg = parse_control_message(json.loads(first_raw["text"]))
        except (json.JSONDecodeError, ControlMessageParseError) as exc:
            await _send_error(
                sink,
                code="invalid_control_message",
                message=str(exc),
                fatal=True,
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Invalid session.start")
            return

        if not isinstance(first_msg, SessionStartRequest):
            await _send_error(
                sink,
                code="expected_session_start",
                message="First control message must have type='session.start'.",
                fatal=True,
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Expected session.start")
            return

        # Step 2: Enforce single live session atomically before emitting session.started.
        orchestrator = (
            orchestrator_factory()
            if orchestrator_factory is not None
            else CallOrchestrator(settings=settings, clock=clock, event_bus=event_bus)
        )
        # Pre-check lock with a unique reservation ID, then update after start_session.
        reservation_id = f"res_{id(orchestrator)}"
        if not await session_manager.try_acquire(reservation_id):
            rejected = SessionRejectedMessage(
                code="session_already_active",
                message=(
                    "Another live call session is already active. "
                    "Hang up the active call before starting a new one."
                ),
                retryable=True,
            )
            await sink.send_json(rejected.model_dump())
            await websocket.close(code=WS_CLOSE_SESSION_BUSY, reason="Session already active")
            return
        acquired_session_id = reservation_id

        try:
            await orchestrator.start_session(first_msg, transport=sink)
        except UnsupportedAudioFormatError as exc:
            await _send_error(
                sink,
                code="unsupported_audio_format",
                message=str(exc),
                request_id=first_msg.request_id,
                fatal=True,
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Unsupported audio format")
            return
        except UnsupportedSettingError as exc:
            await _send_error(
                sink,
                code=exc.code,
                message=str(exc),
                request_id=first_msg.request_id,
                fatal=True,
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason=exc.code)
            return
        except SessionProtocolError as exc:
            await _send_error(
                sink,
                code="session_start_rejected",
                message=str(exc),
                request_id=first_msg.request_id,
                fatal=True,
            )
            await websocket.close(code=WS_CLOSE_POLICY_VIOLATION, reason="Session start rejected")
            return

        # Step 3: Process duplex binary audio frames and JSON control messages.
        while True:
            incoming = await websocket.receive()
            msg_type = incoming.get("type")
            if msg_type == "websocket.disconnect":
                break

            raw_bytes = incoming.get("bytes")
            if raw_bytes is not None:
                try:
                    frame = decode_audio_frame(
                        raw_bytes,
                        max_frame_bytes=settings.max_audio_frame_bytes,
                    )
                except AudioFrameError as exc:
                    await _send_error(sink, code="invalid_audio_frame", message=str(exc))
                    continue
                result = await orchestrator.push_inbound_audio(frame)
                if not result.accepted and result.error_code:
                    await _send_error(
                        sink,
                        code=result.error_code,
                        message=result.error_message or "Rejected inbound audio frame.",
                    )
                continue

            raw_text = incoming.get("text")
            if raw_text is None:
                continue

            try:
                raw_data = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                await _send_error(sink, code="invalid_control_message", message=str(exc))
                continue

            # Ticket #3: handle direct TTS synthesis control message without modifying shared events.py.
            if isinstance(raw_data, dict) and raw_data.get("type") == "tts.synthesize":
                try:
                    tts_req = TTSSynthesizeRequest.model_validate(raw_data)
                except ValidationError as exc:
                    await _send_error(
                        sink,
                        code="invalid_control_message",
                        message=f"Invalid tts.synthesize message: {exc.errors()[0]['msg']}",
                    )
                    continue
                try:
                    await orchestrator.synthesize_reply(
                        text=tts_req.text,
                        language=tts_req.language,
                        provider=tts_req.provider,
                        voice=tts_req.voice,
                        request_id=tts_req.request_id,
                    )
                except SessionProtocolError as exc:
                    await _send_error(
                        sink,
                        code="protocol_error",
                        message=str(exc),
                        request_id=tts_req.request_id,
                    )
                continue

            try:
                control = parse_control_message(raw_data)
            except ControlMessageParseError as exc:
                await _send_error(sink, code="invalid_control_message", message=str(exc))
                continue

            try:
                if isinstance(control, SessionStartRequest):
                    await _send_error(
                        sink,
                        code="session_already_started",
                        message="A session is already active on this WebSocket.",
                        request_id=control.request_id,
                    )
                elif isinstance(control, TurnStartRequest):
                    await orchestrator.start_turn(
                        turn_id=control.turn_id,
                        request_id=control.request_id,
                    )
                elif isinstance(control, TurnTextRequest):
                    await orchestrator.submit_text_turn(
                        text=control.text,
                        turn_id=control.turn_id,
                        request_id=control.request_id,
                    )
                elif isinstance(control, TurnEndRequest):
                    await orchestrator.end_turn(
                        turn_id=control.turn_id,
                        request_id=control.request_id,
                        text=control.text,
                    )
                elif isinstance(control, PlaybackAckRequest):
                    await orchestrator.acknowledge_playback(control)
                elif isinstance(control, PlaybackCancelRequest):
                    await orchestrator.cancel_playback(
                        request_id=control.request_id,
                        reason=control.reason,
                        playback_generation=control.playback_generation,
                    )
                elif isinstance(control, CallReadyRequest):
                    await orchestrator.open_call()
                elif isinstance(control, ClockSyncRequest):
                    await orchestrator.sync_clock(
                        client_monotonic_ms=control.client_monotonic_ms,
                        sync_id=control.sync_id,
                    )
                elif isinstance(control, EventAckRequest):
                    # Accepted as a no-op anchor for Ticket #5 / A18 reconnect resumption.
                    pass
                elif isinstance(control, TurnTakingConfigRequest):
                    await orchestrator.update_turntaking_config(
                        complete_silence_ms=control.complete_silence_ms,
                        unfinished_silence_ms=control.unfinished_silence_ms,
                        backchannel_max_ms=control.backchannel_max_ms,
                        request_id=control.request_id,
                    )
                elif isinstance(control, VadEvaluateRequest):
                    await orchestrator.evaluate_vad_step(
                        is_speech=control.is_speech,
                        transcript=control.transcript,
                        duration_ms=control.duration_ms,
                        request_id=control.request_id,
                    )
                elif isinstance(control, InterruptionEvaluateRequest):
                    await orchestrator.handle_interruption(
                        text=control.text,
                        speech_duration_ms=control.speech_duration_ms,
                        onset_ms=control.onset_ms,
                        rendered_sample_offset=control.rendered_sample_offset,
                        total_samples=control.total_samples,
                        alignment_available=control.alignment_available,
                        request_id=control.request_id,
                    )
                elif isinstance(control, LookupConfigRequest):
                    await orchestrator.update_lookup_config(
                        lookup_delay_ms=control.lookup_delay_ms,
                        slow_update_ms=control.slow_update_ms,
                        request_id=control.request_id,
                    )
                elif isinstance(control, SessionEndRequest):
                    await orchestrator.end_session(
                        request_id=control.request_id,
                        reason=control.reason,
                    )
                    sink.mark_closed()
                    await websocket.close(code=WS_CLOSE_NORMAL, reason="Session ended")
                    return
            except UnsupportedSettingError as exc:
                await _send_error(
                    sink,
                    code=exc.code,
                    message=str(exc),
                    request_id=getattr(control, "request_id", None),
                )
            except SessionProtocolError as exc:
                await _send_error(
                    sink,
                    code="protocol_error",
                    message=str(exc),
                    request_id=getattr(control, "request_id", None),
                )
    except WebSocketDisconnect:
        pass
    finally:
        sink.mark_closed()
        if orchestrator is not None and orchestrator.state == "active":
            try:
                await orchestrator.end_session(reason="disconnect")
            except Exception as exc:  # noqa: BLE001 — cleanup must not mask disconnect
                logger.warning("Error finalizing session on disconnect: %s", type(exc).__name__)
        if acquired_session_id is not None:
            await session_manager.release(acquired_session_id)
