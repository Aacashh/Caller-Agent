"""Canonical ordered event envelope and WebSocket control message schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.contracts.session import AudioFormatRequest, ProviderSelection, SessionMode

EventSource = Literal[
    "client",
    "orchestrator",
    "audio",
    "stt",
    "llm",
    "tts",
    "playback",
    "policy",
    "fixture",
    "trace",
]

EvidenceType = Literal["observed", "inferred", "unavailable"]


class CallEvent(BaseModel):
    """Single canonical event emitted across live calls, fixtures, and downstream Wave 2 sinks."""

    model_config = ConfigDict(frozen=True)

    event_id: str
    session_id: str
    sequence: int = Field(ge=1)
    turn_id: str | None = None
    parent_event_id: str | None = None
    monotonic_offset_ms: float = Field(ge=0.0)
    wall_time_iso: str
    source: EventSource
    type: str
    evidence_type: EvidenceType = "observed"
    config_generation: int = Field(default=1, ge=1)
    playback_generation: int = Field(default=0, ge=0)
    language: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class SessionRejectedMessage(BaseModel):
    """Sent before closing a rejected WebSocket (e.g., second live session or bad origin)."""

    model_config = ConfigDict(frozen=True)

    type: Literal["session.rejected"] = "session.rejected"
    code: str
    message: str
    retryable: bool = False


class ErrorMessage(BaseModel):
    """Non-fatal or fatal protocol/validation error sent over the control channel."""

    model_config = ConfigDict(frozen=True)

    type: Literal["error"] = "error"
    code: str
    message: str
    request_id: str | None = None
    fatal: bool = False


class SessionStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["session.start"]
    request_id: str | None = None
    mode: SessionMode = "live"
    recording_consent: bool = False
    audio: AudioFormatRequest = Field(default_factory=AudioFormatRequest)
    providers: ProviderSelection = Field(default_factory=ProviderSelection)
    fixture_id: str | None = None


class TurnStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["turn.start"]
    request_id: str | None = None
    turn_id: str | None = None


class TurnTextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["turn.text"]
    request_id: str | None = None
    turn_id: str | None = None
    text: str = Field(min_length=1, max_length=2000)


class TurnEndRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["turn.end"]
    request_id: str | None = None
    turn_id: str | None = None
    text: str | None = Field(default=None, max_length=2000)


class PlaybackAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["playback.ack"]
    turn_id: str | None = None
    playback_generation: int = Field(ge=1)
    rendered_sample_offset: int = Field(ge=0)
    total_rendered_samples: int = Field(ge=0)
    first_rendered: bool = False
    is_complete: bool = False
    client_monotonic_ms: float | None = None


class PlaybackCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["playback.cancel"]
    request_id: str | None = None
    turn_id: str | None = None
    playback_generation: int | None = Field(default=None, ge=1)
    reason: str = Field(default="operator_cancel", max_length=120)


class CallReadyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["call.ready"]


class ClockSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["clock.sync"]
    sync_id: str = Field(min_length=1, max_length=64)
    client_monotonic_ms: float


class EventAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["event.ack"]
    last_sequence: int = Field(ge=0)


class SessionEndRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["session.end"]
    request_id: str | None = None
    reason: str = Field(default="hangup", max_length=120)


class TurnTakingConfigRequest(BaseModel):
    """Ticket #7: live or pre-turn update to shared VAD silence & backchannel thresholds."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["turntaking.config"]
    request_id: str | None = None
    complete_silence_ms: int | None = Field(default=None, ge=100, le=5000)
    unfinished_silence_ms: int | None = Field(default=None, ge=100, le=8000)
    backchannel_max_ms: int | None = Field(default=None, ge=100, le=2500)


class VadEvaluateRequest(BaseModel):
    """Ticket #7: feed a speech/silence step with optional partial transcript through SharedVADController."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["vad.evaluate"]
    request_id: str | None = None
    is_speech: bool
    transcript: str | None = Field(default=None, max_length=2000)
    duration_ms: float = Field(default=0.0, ge=0.0, le=60000.0)


class InterruptionEvaluateRequest(BaseModel):
    """Ticket #7: classify caller barge-in during playback as backchannel or takeover."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["interruption.evaluate"]
    request_id: str | None = None
    text: str | None = Field(default=None, max_length=2000)
    speech_duration_ms: float = Field(ge=0.0, le=60000.0)
    onset_ms: float | None = Field(default=None, ge=0.0)
    rendered_sample_offset: int | None = Field(default=None, ge=0)
    total_samples: int | None = Field(default=None, ge=0)
    alignment_available: bool = True


class LookupConfigRequest(BaseModel):
    """Ticket #8: live or pre-turn update to lookup delay & slow-update threshold."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["lookup.config"]
    request_id: str | None = None
    lookup_delay_ms: int | None = Field(default=None, ge=0, le=30000)
    slow_update_ms: int | None = Field(default=None, ge=100, le=15000)


ControlMessage = Annotated[
    Union[
        SessionStartRequest,
        TurnStartRequest,
        TurnTextRequest,
        TurnEndRequest,
        PlaybackAckRequest,
        PlaybackCancelRequest,
        CallReadyRequest,
        ClockSyncRequest,
        EventAckRequest,
        SessionEndRequest,
        TurnTakingConfigRequest,
        VadEvaluateRequest,
        InterruptionEvaluateRequest,
        LookupConfigRequest,
    ],
    Field(discriminator="type"),
]

_CONTROL_MESSAGE_ADAPTER: TypeAdapter[ControlMessage] = TypeAdapter(ControlMessage)


class ControlMessageParseError(ValueError):
    """Raised when an incoming JSON control message does not conform to the protocol."""


def parse_control_message(data: Any) -> ControlMessage:
    try:
        return _CONTROL_MESSAGE_ADAPTER.validate_python(data)
    except ValidationError as exc:
        raise ControlMessageParseError(f"Invalid control message: {exc.errors()[0]['msg']}") from exc
