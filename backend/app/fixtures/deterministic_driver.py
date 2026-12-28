"""Deterministic call driver running through the exact same CallOrchestrator interface.

Used by automated tests and downstream Wave 2 agents (#2-#5) to exercise the full
session -> turn -> audio -> reply -> playback ack -> end lifecycle with zero
credentials and zero external requests.
"""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.adapters.dialogue.canned import CannedDialogueAdapter, DEFAULT_CANNED_REPLY
from app.adapters.stt.noop import FixtureSTTAdapter
from app.adapters.tts.canned import CannedTTSAdapter, generate_canned_reply_pcm
from app.clock import ManualClock
from app.config import Settings
from app.turntaking.vad import SileroOrEnergyVAD
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    decode_audio_frame,
)
from app.contracts.events import CallEvent, PlaybackAckRequest, SessionStartRequest
from app.contracts.session import AudioFormat, AudioFormatRequest, ProviderSelection
from app.observability.event_bus import EventBus
from app.orchestrator.session_manager import CallOrchestrator


def generate_synthetic_speech_pcm(
    sample_rate_hz: int = 16_000,
    duration_ms: int = 120,
    *,
    frequency_hz: float = 220.0,
) -> bytes:
    """Create a deterministic low-volume sine clip representing synthetic caller speech."""
    total_samples = max(1, (sample_rate_hz * duration_ms) // 1000)
    buf = bytearray(total_samples * 2)
    for i in range(total_samples):
        sample = math.sin(2.0 * math.pi * frequency_hz * (i / sample_rate_hz)) * 0.2
        struct.pack_into("<h", buf, i * 2, int(round(sample * 32767)))
    return bytes(buf)


class _RecordingTransport:
    """Captures outbound CA01 binary audio frames emitted by CallOrchestrator."""

    def __init__(self) -> None:
        self.events: list[CallEvent] = []
        self.outbound_frames: list[AudioFrame] = []

    async def send_event(self, event: CallEvent) -> None:
        self.events.append(event)

    async def send_audio_frame(self, raw_frame: bytes) -> None:
        self.outbound_frames.append(decode_audio_frame(raw_frame))


@dataclass(frozen=True, slots=True)
class DeterministicRunResult:
    session_id: str
    audio_format: AudioFormat
    events: tuple[CallEvent, ...]
    outbound_frames: tuple[AudioFrame, ...]
    total_inbound_samples: int
    total_outbound_samples: int

    def to_example_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "audio_format": self.audio_format.to_payload(),
            "total_inbound_samples": self.total_inbound_samples,
            "total_outbound_samples": self.total_outbound_samples,
            "outbound_frame_count": len(self.outbound_frames),
            "events": [event.model_dump() for event in self.events],
        }


class DeterministicCallDriver:
    """Drives injected audio, transcripts, reply text, canned audio, and a controllable clock."""

    def __init__(
        self,
        *,
        clock: ManualClock | None = None,
        injected_audio: bytes | None = None,
        partial_texts: tuple[str, ...] = ("Mera EMI...", "Mera May EMI debit"),
        finalized_text: str = "Mera May EMI debit ho gaya, lekin overdue dikh raha hai.",
        reply_text: str = DEFAULT_CANNED_REPLY,
        canned_audio: bytes | None = None,
        audio_format_request: AudioFormatRequest | None = None,
        fixture_id: str = "canned-call-v1",
        session_id: str = "sess_fixture_0001",
    ) -> None:
        self.clock = clock or ManualClock()
        self.audio_format_request = audio_format_request or AudioFormatRequest(
            encoding="pcm_s16le", channels=1, sample_rate_hz=16_000, frame_ms=20
        )
        self.injected_audio = (
            injected_audio
            if injected_audio is not None
            else generate_synthetic_speech_pcm(
                sample_rate_hz=self.audio_format_request.sample_rate_hz,
                duration_ms=120,
            )
        )
        self.partial_texts = partial_texts
        self.finalized_text = finalized_text
        self.reply_text = reply_text
        self.canned_audio = (
            canned_audio
            if canned_audio is not None
            else generate_canned_reply_pcm(
                sample_rate_hz=self.audio_format_request.sample_rate_hz,
                duration_ms=120,
            )
        )
        self.fixture_id = fixture_id
        self.session_id = session_id

    async def run(self) -> DeterministicRunResult:
        seq_counter = 0

        def next_event_id() -> str:
            nonlocal seq_counter
            seq_counter += 1
            return f"evt_fix_{seq_counter:04d}"

        transport = _RecordingTransport()
        event_bus = EventBus()
        orchestrator = CallOrchestrator(
            settings=Settings(chunk_pacing_ms=0),
            vad=SileroOrEnergyVAD(force_fallback=True),
            clock=self.clock,
            event_bus=event_bus,
            stt_adapter=FixtureSTTAdapter(
                self.finalized_text,
                partial_texts=self.partial_texts,
                language="hi-IN",
            ),
            dialogue_adapter=CannedDialogueAdapter(reply_text=self.reply_text),
            tts_adapter=CannedTTSAdapter(canned_audio=self.canned_audio),
            session_id_factory=lambda: self.session_id,
            event_id_factory=next_event_id,
            transport=transport,
        )

        # 1. Start session
        started = await orchestrator.start_session(
            SessionStartRequest(
                type="session.start",
                request_id="req_start_1",
                mode="fixture",
                recording_consent=False,
                audio=self.audio_format_request,
                providers=ProviderSelection(
                    stt="fixture-stt-local",
                    llm="canned-local",
                    tts="canned-pcm-local",
                    turn_mode="manual_test",
                ),
                fixture_id=self.fixture_id,
            )
        )
        fmt = started.audio_format

        # 2. Start turn and push injected binary frames aligned to the controllable clock.
        self.clock.advance_ms(50.0)
        turn_event = await orchestrator.start_turn(request_id="req_turn_1")

        bytes_per_frame = fmt.bytes_per_frame
        inbound_seq = 0
        inbound_offset = 0
        pos = 0
        while pos < len(self.injected_audio):
            end = min(len(self.injected_audio), pos + bytes_per_frame)
            chunk = self.injected_audio[pos:end]
            inbound_seq += 1
            flags = AudioFrameFlags.SYNTHETIC
            if end >= len(self.injected_audio):
                flags |= AudioFrameFlags.END_OF_STREAM
            frame = AudioFrame(
                direction=AudioDirection.INBOUND,
                sequence=inbound_seq,
                playback_generation=0,
                sample_offset=inbound_offset,
                payload=chunk,
                flags=flags,
            )
            result = await orchestrator.push_inbound_audio(frame)
            assert result.accepted, f"Fixture audio frame rejected: {result.error_message}"
            inbound_offset += frame.sample_count
            pos = end
            self.clock.advance_ms(fmt.frame_ms)

        # 3. End turn and wait deterministically for outbound canned audio frames.
        self.clock.advance_ms(20.0)
        await orchestrator.end_turn(request_id="req_end_turn_1", wait_for_audio=True)

        # 4. Simulate browser playback acknowledgments (first rendered sample + final rendered).
        outbound_frames = transport.outbound_frames
        total_outbound_samples = sum(frame.sample_count for frame in outbound_frames)
        if outbound_frames:
            generation = outbound_frames[0].playback_generation
            first_samples = outbound_frames[0].sample_count
            self.clock.advance_ms(15.0)
            await orchestrator.acknowledge_playback(
                PlaybackAckRequest(
                    type="playback.ack",
                    turn_id=turn_event.turn_id,
                    playback_generation=generation,
                    rendered_sample_offset=first_samples,
                    total_rendered_samples=first_samples,
                    first_rendered=True,
                    is_complete=(first_samples >= total_outbound_samples),
                    client_monotonic_ms=self.clock.monotonic_ms(),
                )
            )
            if total_outbound_samples > first_samples:
                remaining_ms = ((total_outbound_samples - first_samples) / fmt.sample_rate_hz) * 1000.0
                self.clock.advance_ms(remaining_ms)
                await orchestrator.acknowledge_playback(
                    PlaybackAckRequest(
                        type="playback.ack",
                        turn_id=turn_event.turn_id,
                        playback_generation=generation,
                        rendered_sample_offset=total_outbound_samples,
                        total_rendered_samples=total_outbound_samples,
                        first_rendered=False,
                        is_complete=True,
                        client_monotonic_ms=self.clock.monotonic_ms(),
                    )
                )

        # 5. End session
        self.clock.advance_ms(40.0)
        await orchestrator.end_session(request_id="req_hangup_1", reason="fixture_complete")

        return DeterministicRunResult(
            session_id=started.session_id,
            audio_format=fmt,
            events=event_bus.history,
            outbound_frames=tuple(outbound_frames),
            total_inbound_samples=inbound_offset,
            total_outbound_samples=total_outbound_samples,
        )


def write_example_transcript(result: DeterministicRunResult, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result.to_example_dict(), indent=2) + "\n", encoding="utf-8")
