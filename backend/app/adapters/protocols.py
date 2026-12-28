"""Extension-point protocols consumed by Tickets #2 (STT), #3 (TTS), #4 (LLM), #5 (Observability).

Wave 2 agents implement these interfaces in their dedicated subpackages:
  - #2 STT Saaras v4:       app/adapters/stt/saaras_v4.py
  - #3 TTS Bulbul v4 Flash: app/adapters/tts/bulbul_v4.py
  - #4 LLM Sarvam 105B:     app/adapters/dialogue/sarvam_105b.py
  - #5 SQLite + Phoenix:    app/observability/sqlite_sink.py, phoenix_exporter.py
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.contracts.events import CallEvent
from app.contracts.session import AudioFormat


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    text: str | None
    is_final: bool
    language: str | None = None
    confidence: float | None = None
    billable_audio_ms: float | None = None
    partials_available: bool = False
    provider: str = "noop-local"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DialogueTurnContext:
    session_id: str
    turn_id: str
    user_text: str | None
    language: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DialogueReply:
    text: str
    language: str | None = None
    provider: str = "canned-local"
    prompt_version: str | None = None
    active_month: str | None = None
    tool_events: tuple[dict[str, Any], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SynthesizedAudioChunk:
    pcm_bytes: bytes
    sample_rate_hz: int
    channels: int = 1
    encoding: str = "pcm_s16le"
    is_synthetic: bool = True
    is_final: bool = False
    voice: str | None = None
    provider: str = "canned-pcm-local"
    metadata: dict[str, Any] = field(default_factory=dict)


class STTAdapter(Protocol):
    """Speech-to-text boundary implemented by #2 (Saaras v4) and fixture/noop doubles."""

    provider_id: str
    supports_partials: bool

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None: ...

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]: ...

    async def end_turn(self) -> TranscriptResult: ...

    async def cancel(self) -> None: ...


class DialogueAdapter(Protocol):
    """Dialogue/LLM boundary implemented by #4 (Sarvam 105B + EMI tools) and canned doubles."""

    provider_id: str

    async def respond(self, context: DialogueTurnContext) -> DialogueReply: ...


class TTSAdapter(Protocol):
    """Speech-synthesis boundary implemented by #3 (Bulbul v4 Flash) and canned doubles."""

    provider_id: str
    voice_id: str

    async def synthesize(
        self,
        text: str,
        audio_format: AudioFormat,
        *,
        language: str | None = None,
    ) -> AsyncIterator[SynthesizedAudioChunk]: ...

    async def cancel(self) -> None: ...


class EventSink(Protocol):
    """Read-only ordered event consumer implemented by #5 (SQLite + Arize Phoenix exporter)."""

    async def handle_event(self, event: CallEvent) -> None: ...


class TransportSink(Protocol):
    """Outbound connection sink bridging CallOrchestrator to WebSocket or in-memory test driver."""

    async def send_event(self, event: CallEvent) -> None: ...

    async def send_audio_frame(self, raw_frame: bytes) -> None: ...
