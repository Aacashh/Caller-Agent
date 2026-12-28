"""Session configuration, audio format negotiation, and capability contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SUPPORTED_ENCODINGS: tuple[str, ...] = ("pcm_s16le",)
SUPPORTED_CHANNELS: tuple[int, ...] = (1,)
SUPPORTED_SAMPLE_RATES_HZ: tuple[int, ...] = (16_000, 24_000)
SUPPORTED_FRAME_MS: tuple[int, ...] = (10, 20, 40)

SessionMode = Literal["live", "fixture"]
SessionState = Literal["idle", "active", "ended"]


class UnsupportedAudioFormatError(ValueError):
    """Raised when a client requests an unsupported audio encoding, channel count, or rate."""


class AudioFormatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    encoding: str = "pcm_s16le"
    channels: int = 1
    sample_rate_hz: int = 16_000
    frame_ms: int = 20


class AudioFormat(BaseModel):
    model_config = ConfigDict(frozen=True)

    encoding: Literal["pcm_s16le"] = "pcm_s16le"
    channels: int = 1
    sample_rate_hz: int = 16_000
    frame_ms: int = 20
    sample_width_bytes: int = 2

    @property
    def samples_per_frame(self) -> int:
        return (self.sample_rate_hz * self.frame_ms) // 1000

    @property
    def bytes_per_frame(self) -> int:
        return self.samples_per_frame * self.channels * self.sample_width_bytes

    def to_payload(self) -> dict[str, int | str]:
        return {
            "encoding": self.encoding,
            "channels": self.channels,
            "sample_rate_hz": self.sample_rate_hz,
            "frame_ms": self.frame_ms,
            "sample_width_bytes": self.sample_width_bytes,
            "samples_per_frame": self.samples_per_frame,
            "bytes_per_frame": self.bytes_per_frame,
        }


def negotiate_audio_format(request: AudioFormatRequest | None) -> AudioFormat:
    """Explicitly validate requested audio format without silently substituting unsupported values."""
    req = request or AudioFormatRequest()
    if req.encoding not in SUPPORTED_ENCODINGS:
        raise UnsupportedAudioFormatError(
            f"Unsupported encoding {req.encoding!r}. Supported: {list(SUPPORTED_ENCODINGS)}."
        )
    if req.channels not in SUPPORTED_CHANNELS:
        raise UnsupportedAudioFormatError(
            f"Unsupported channel count {req.channels}. Supported: {list(SUPPORTED_CHANNELS)}."
        )
    if req.sample_rate_hz not in SUPPORTED_SAMPLE_RATES_HZ:
        raise UnsupportedAudioFormatError(
            f"Unsupported sample_rate_hz {req.sample_rate_hz}. "
            f"Supported: {list(SUPPORTED_SAMPLE_RATES_HZ)}."
        )
    if req.frame_ms not in SUPPORTED_FRAME_MS:
        raise UnsupportedAudioFormatError(
            f"Unsupported frame_ms {req.frame_ms}. Supported: {list(SUPPORTED_FRAME_MS)}."
        )
    return AudioFormat(
        encoding="pcm_s16le",
        channels=req.channels,
        sample_rate_hz=req.sample_rate_hz,
        frame_ms=req.frame_ms,
        sample_width_bytes=2,
    )


class ProviderSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stt: str | None = None
    llm: str | None = None
    tts: str | None = None
    voice_settings: dict[str, str | int | float] = Field(default_factory=dict, max_length=8, strict=True)
    turn_mode: Literal["manual_test", "shared_vad", "provider_native"] = "manual_test"
    # Ticket #2: optional Saaras v4 mode & language hint (defaults preserve Ticket #1 clients).
    stt_mode: Literal["codemix", "transcribe", "translate", "verbatim", "translit"] | None = None
    stt_language: str | None = None
    # Ticket #4: separate dialogue fixture ID so STT and EMI fixtures never collide.
    call_direction: Literal["inbound", "outbound"] | None = None
    dialogue_fixture_id: str | None = None
    # Ticket #6: explicit India voice preset and pre-input simulation disclosure ack.
    preset_id: str | None = None
    linked_demo_account: bool = False
    simulation_acknowledged: bool | None = None
    # Ticket #7: configurable pause/endpointing thresholds for shared_vad mode.
    complete_silence_ms: int | None = Field(default=None, ge=100, le=5000)
    unfinished_silence_ms: int | None = Field(default=None, ge=100, le=8000)
    backchannel_max_ms: int | None = Field(default=None, ge=100, le=2500)
    # Ticket #8: operator-controlled lookup delay and single contextual update threshold.
    lookup_delay_ms: int | None = Field(default=None, ge=0, le=30000)
    slow_update_ms: int | None = Field(default=None, ge=100, le=15000)


class Capabilities(BaseModel):
    model_config = ConfigDict(frozen=True)

    duplex_binary_audio: bool = True
    audio_frame_protocol: str = "CA01"
    partial_transcripts: bool = False
    streaming_tts: bool = False
    tool_calling: bool = False
    playback_cancellation: bool = True
    playback_ack: bool = True
    recording: bool = False
    phoenix_export: bool = False
    external_egress: bool = False


class SessionConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    mode: SessionMode = "live"
    recording_consent: bool = False
    providers: ProviderSelection = Field(default_factory=ProviderSelection)
    fixture_id: str | None = None
