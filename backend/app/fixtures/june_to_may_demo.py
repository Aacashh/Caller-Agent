"""Deterministic June-to-May mid-lookup interruption voice demonstration driver (Ticket #8).

Exercises the public `CallOrchestrator` interface completely offline with:
- `in-fixture-offline` (S1 `FixtureSaarasV4STTAdapter`, L1 `ScriptedEMIDialogueAdapter`, T1 `FixtureBulbulV4TTSAdapter`)
- `shared_vad` turn mode (open microphone during in-flight lookups)
- `ManualClock` controlling exact 2 s slow-update and 4 s lookup timings
- `velora-emi-lost-ack-v1` proving idempotent complaint confirmation under retry (`DEMO-EMI-202605-001`)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.stt.fixture_stt import FixtureClip, generate_synthetic_clip_pcm
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter
from app.clock import ManualClock
from app.config import Settings
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    decode_audio_frame,
)
from app.contracts.events import CallEvent, PlaybackAckRequest, SessionStartRequest
from app.contracts.session import AudioFormat, AudioFormatRequest, ProviderSelection
from app.fixtures.emi_cases import FIXTURE_ID_LOST_ACK
from app.fixtures.voice_call_driver import MultiTurnFixtureSaarasV4STTAdapter
from app.observability.event_bus import EventBus
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore
from app.orchestrator.presets import PRESET_IN_FIXTURE_OFFLINE
from app.orchestrator.session_manager import CallOrchestrator


class _CapturingTransport:
    """In-memory sink capturing outbound events and CA01 binary audio frames."""

    def __init__(self) -> None:
        self.events: list[CallEvent] = []
        self.outbound_frames: list[AudioFrame] = []

    async def send_event(self, event: CallEvent) -> None:
        self.events.append(event)

    async def send_audio_frame(self, raw_frame: bytes) -> None:
        self.outbound_frames.append(decode_audio_frame(raw_frame))


@dataclass(frozen=True, slots=True)
class JuneToMayDemoResult:
    session_id: str
    arrival_order: str
    events: tuple[CallEvent, ...]
    outbound_frames: tuple[AudioFrame, ...]
    ordered_event_types: tuple[str, ...]
    lookup_summary: dict[str, Any]
    confirmed_demo_reference: str | None
    complaint_write_count: int
    complaint_count: int
    delivered_turns: tuple[dict[str, str], ...]
    looked_up_months: tuple[str, ...]
    superseded_months: tuple[str, ...]
    spoken_texts: tuple[str, ...]
    active_month: str | None


JUNE_TO_MAY_CLIPS: tuple[FixtureClip, ...] = (
    FixtureClip(
        fixture_id="t8-t1-verify",
        code="EN",
        label="Turn 1 — Simulated verification pass",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller verifies synthetic profile before requesting June EMI.",
        partial_texts=("synth-aarav-01...",),
        final_text="synth-aarav-01 kavach pass",
        duration_ms=200,
        frequency_hz=220.0,
    ),
    FixtureClip(
        fixture_id="t8-t2-june-lookup",
        code="EN",
        label="Turn 2 — Request June EMI (slow lookup starts)",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller asks to check June EMI, triggering lookup_gen=1.",
        partial_texts=("Check my June...",),
        final_text="Check my June EMI record.",
        duration_ms=200,
        frequency_hz=261.63,
    ),
    FixtureClip(
        fixture_id="t8-t3-correct-may",
        code="HX",
        label="Turn 3 — Interrupt before 2s and correct June to May",
        language_code="hi-Latn",
        script="mixed",
        expected_meaning="Caller corrects disputed month from June to May while June is pending.",
        partial_texts=("Nahi, May...", "Nahi, May wali EMI, June nahi."),
        final_text="Nahi, May wali EMI, June nahi.",
        duration_ms=200,
        frequency_hz=329.63,
    ),
    FixtureClip(
        fixture_id="t8-t4-confirm-1",
        code="EN",
        label="Turn 4 — First May complaint confirmation (lost ack)",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller confirms creating simulated complaint; first ack is lost.",
        partial_texts=("Yes, please file...",),
        final_text="Yes, please file the simulated demo complaint.",
        duration_ms=200,
        frequency_hz=293.66,
    ),
    FixtureClip(
        fixture_id="t8-t5-confirm-2-retry",
        code="EN",
        label="Turn 5 — Retry confirmation reconciling existing complaint",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller retries confirmation and reconciles the single May complaint.",
        partial_texts=("Yes, please retry...",),
        final_text="Yes, please retry and confirm the complaint.",
        duration_ms=200,
        frequency_hz=349.23,
    ),
)


async def _push_clip_and_finalize(
    orchestrator: CallOrchestrator,
    clock: ManualClock,
    fmt: AudioFormat,
    clip: FixtureClip,
    *,
    turn_id: str,
    inbound_seq: int,
    inbound_offset: int,
    wait_for_audio: bool = True,
) -> tuple[int, int]:
    """Stream a synthetic FixtureClip through the open microphone and finalize the turn."""
    await orchestrator.start_turn(turn_id=turn_id)
    pcm = generate_synthetic_clip_pcm(clip, fmt.sample_rate_hz)
    step = fmt.bytes_per_frame
    for pos in range(0, len(pcm), step):
        chunk = pcm[pos : min(len(pcm), pos + step)]
        inbound_seq += 1
        flags = AudioFrameFlags.SYNTHETIC
        if pos + step >= len(pcm):
            flags |= AudioFrameFlags.END_OF_STREAM
        frame = AudioFrame(
            direction=AudioDirection.INBOUND,
            sequence=inbound_seq,
            playback_generation=0,
            sample_offset=inbound_offset,
            payload=chunk,
            flags=flags,
        )
        await orchestrator.push_inbound_audio(frame)
        inbound_offset += frame.sample_count
        clock.advance_ms(float(fmt.frame_ms))
    clock.advance_ms(10.0)
    await orchestrator.end_turn(turn_id=turn_id, wait_for_audio=wait_for_audio)
    return inbound_seq, inbound_offset


async def _ack_latest_playback(
    orchestrator: CallOrchestrator,
    transport: _CapturingTransport,
    clock: ManualClock,
    fmt: AudioFormat,
    frames_cursor: int,
) -> int:
    turn_frames = transport.outbound_frames[frames_cursor:]
    if not turn_frames:
        return frames_cursor
    gen = turn_frames[0].playback_generation
    total_samples = sum(f.sample_count for f in turn_frames)
    first_samples = turn_frames[0].sample_count
    clock.advance_ms(20.0)
    await orchestrator.acknowledge_playback(
        PlaybackAckRequest(
            type="playback.ack",
            playback_generation=gen,
            rendered_sample_offset=first_samples,
            total_rendered_samples=first_samples,
            first_rendered=True,
            is_complete=(first_samples >= total_samples),
            client_monotonic_ms=clock.monotonic_ms(),
        )
    )
    if total_samples > first_samples:
        remaining_ms = ((total_samples - first_samples) / fmt.sample_rate_hz) * 1000.0
        clock.advance_ms(remaining_ms)
        await orchestrator.acknowledge_playback(
            PlaybackAckRequest(
                type="playback.ack",
                playback_generation=gen,
                rendered_sample_offset=total_samples,
                total_rendered_samples=total_samples,
                first_rendered=False,
                is_complete=True,
                client_monotonic_ms=clock.monotonic_ms(),
            )
        )
    return len(transport.outbound_frames)


async def run_june_to_may_voice_demo(
    *,
    arrival_order: Literal["before_active_completed", "after_active_completed"] = (
        "before_active_completed"
    ),
    lookup_delay_ms: int = 4000,
    slow_update_ms: int = 2000,
    interrupt_at_ms: float = 800.0,
    clock: ManualClock | None = None,
    session_id: str | None = None,
    sqlite_store: SQLiteEventStore | None = None,
) -> JuneToMayDemoResult:
    """Run the full deterministic June-to-May interruption and idempotent May complaint flow."""
    effective_clock = clock or ManualClock(start_monotonic_ms=1000.0)
    resolved_sid = session_id or f"sess_t8_{arrival_order}"
    transport = _CapturingTransport()
    event_bus = EventBus()
    if sqlite_store is not None:
        event_bus.subscribe(SQLiteEventSink(sqlite_store))

    seq = 0

    def next_event_id() -> str:
        nonlocal seq
        seq += 1
        return f"evt_t8_{seq:04d}"

    dialogue = ScriptedEMIDialogueAdapter(
        session_id=resolved_sid,
        fixture_id=FIXTURE_ID_LOST_ACK,
    )
    orchestrator = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0, trace_ids_enabled=True),
        clock=effective_clock,
        event_bus=event_bus,
        stt_adapter=MultiTurnFixtureSaarasV4STTAdapter(
            list(JUNE_TO_MAY_CLIPS),
            clock=effective_clock,
        ),
        dialogue_adapter=dialogue,
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=120),
        session_id_factory=lambda: resolved_sid,
        event_id_factory=next_event_id,
        transport=transport,
    )

    started = await orchestrator.start_session(
        SessionStartRequest(
            type="session.start",
            request_id="req_t8_start",
            mode="fixture",
            recording_consent=False,
            audio=AudioFormatRequest(
                encoding="pcm_s16le", channels=1, sample_rate_hz=16_000, frame_ms=20
            ),
            providers=ProviderSelection(
                preset_id=PRESET_IN_FIXTURE_OFFLINE,
                dialogue_fixture_id=FIXTURE_ID_LOST_ACK,
                turn_mode="shared_vad",
                simulation_acknowledged=True,
                lookup_delay_ms=lookup_delay_ms,
                slow_update_ms=slow_update_ms,
            ),
            fixture_id=FIXTURE_ID_LOST_ACK,
        )
    )
    fmt = started.audio_format
    inbound_seq = 0
    inbound_offset = 0
    frames_cursor = 0

    # Turn 1: Verify synthetic profile before requesting June EMI.
    inbound_seq, inbound_offset = await _push_clip_and_finalize(
        orchestrator,
        effective_clock,
        fmt,
        JUNE_TO_MAY_CLIPS[0],
        turn_id="turn_0001",
        inbound_seq=inbound_seq,
        inbound_offset=inbound_offset,
    )
    frames_cursor = await _ack_latest_playback(
        orchestrator, transport, effective_clock, fmt, frames_cursor
    )

    # Turn 2: Start slow June lookup (lookup_gen=1, delay=4000ms, update=2000ms).
    inbound_seq, inbound_offset = await _push_clip_and_finalize(
        orchestrator,
        effective_clock,
        fmt,
        JUNE_TO_MAY_CLIPS[1],
        turn_id="turn_0002",
        inbound_seq=inbound_seq,
        inbound_offset=inbound_offset,
        wait_for_audio=False,
    )

    # Wait less than 2 s, then interrupt via open microphone correcting June -> May.
    effective_clock.advance_ms(interrupt_at_ms)
    inbound_seq, inbound_offset = await _push_clip_and_finalize(
        orchestrator,
        effective_clock,
        fmt,
        JUNE_TO_MAY_CLIPS[2],
        turn_id="turn_0003",
        inbound_seq=inbound_seq,
        inbound_offset=inbound_offset,
        wait_for_audio=False,
    )

    if arrival_order == "before_active_completed":
        # Late June arrives BEFORE May completes.
        effective_clock.advance_ms(400.0)
        await orchestrator.deliver_lookup_result(
            lookup_generation=1, month="2026-06", wait_for_audio=True
        )
        # Complete May (gen=2).
        effective_clock.advance_ms(200.0)
        await orchestrator.deliver_lookup_result(
            lookup_generation=2, month="2026-05", wait_for_audio=True
        )
    else:
        # May completes FIRST, then late June arrives AFTER May completed.
        effective_clock.advance_ms(400.0)
        await orchestrator.deliver_lookup_result(
            lookup_generation=2, month="2026-05", wait_for_audio=True
        )
        effective_clock.advance_ms(2000.0)
        await orchestrator.deliver_lookup_result(
            lookup_generation=1, month="2026-06", wait_for_audio=True
        )

    frames_cursor = await _ack_latest_playback(
        orchestrator, transport, effective_clock, fmt, frames_cursor
    )

    # Turn 4: Confirm May complaint (first attempt hits lost_ack -> pending, no ref yet).
    inbound_seq, inbound_offset = await _push_clip_and_finalize(
        orchestrator,
        effective_clock,
        fmt,
        JUNE_TO_MAY_CLIPS[3],
        turn_id="turn_0004",
        inbound_seq=inbound_seq,
        inbound_offset=inbound_offset,
    )
    frames_cursor = await _ack_latest_playback(
        orchestrator, transport, effective_clock, fmt, frames_cursor
    )

    # Turn 5: Retry confirmation -> reconciles existing action_id -> DEMO-EMI-202605-001.
    inbound_seq, inbound_offset = await _push_clip_and_finalize(
        orchestrator,
        effective_clock,
        fmt,
        JUNE_TO_MAY_CLIPS[4],
        turn_id="turn_0005",
        inbound_seq=inbound_seq,
        inbound_offset=inbound_offset,
    )
    frames_cursor = await _ack_latest_playback(
        orchestrator, transport, effective_clock, fmt, frames_cursor
    )

    effective_clock.advance_ms(25.0)
    await orchestrator.end_session(request_id="req_t8_end", reason="june_to_may_demo_complete")

    events = event_bus.history
    confirmed_ref: str | None = None
    for ev in events:
        if ev.type == "tool.outcome" and ev.payload.get("confirmed_demo_reference"):
            confirmed_ref = str(ev.payload["confirmed_demo_reference"])

    spoken_texts = tuple(
        str(ev.payload["spoken_text"])
        for ev in events
        if ev.type == "tts.requested" and isinstance(ev.payload.get("spoken_text"), str)
    )

    return JuneToMayDemoResult(
        session_id=resolved_sid,
        arrival_order=arrival_order,
        events=events,
        outbound_frames=tuple(transport.outbound_frames),
        ordered_event_types=tuple(ev.type for ev in events),
        lookup_summary=orchestrator.get_lookup_summary(),
        confirmed_demo_reference=confirmed_ref,
        complaint_write_count=dialogue.fixture_store.write_count,
        complaint_count=len(dialogue.fixture_store.complaints),
        delivered_turns=tuple(dialogue.state.delivered_turns),
        looked_up_months=tuple(dialogue.state.looked_up_months),
        superseded_months=tuple(dialogue.state.superseded_months),
        spoken_texts=spoken_texts,
        active_month=orchestrator.active_month,
    )
