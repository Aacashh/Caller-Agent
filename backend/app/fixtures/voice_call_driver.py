"""Deterministic multi-turn India voice call driver exercising the public CallOrchestrator (Ticket #6).

Runs completely offline with zero credentials and zero external requests using:
- Multi-turn `FixtureSaarasV4STTAdapter` clips (S1 double)
- `ScriptedEMIDialogueAdapter` with real EMI tools and guardrails (L1 double)
- `FixtureBulbulV4TTSAdapter` streaming mono PCM16LE (T1 double)
- `ManualClock` controlling exact timestamps for cold/warm and speech-end-to-render metrics
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.adapters.dialogue.sarvam_105b import SarvamAPIError
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.protocols import DialogueReply, DialogueTurnContext, TranscriptResult
from app.adapters.stt.fixture_stt import (
    FixtureClip,
    FixtureSaarasV4STTAdapter,
    generate_synthetic_clip_pcm,
)
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter
from app.adapters.tts.models import TTSSynthesisError
from app.clock import Clock, ManualClock
from app.config import Settings
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    decode_audio_frame,
)
from app.contracts.events import CallEvent, PlaybackAckRequest, SessionStartRequest
from app.contracts.session import AudioFormat, AudioFormatRequest, ProviderSelection
from app.fixtures.emi_cases import FIXTURE_ID_DEFAULT
from app.observability.event_bus import EventBus
from app.orchestrator.presets import PRESET_IN_FIXTURE_OFFLINE, WarmthTracker
from app.orchestrator.session_manager import CallOrchestrator


class _RecordingTransport:
    """In-memory sink capturing outbound CallEvents and CA01 binary audio frames."""

    def __init__(self) -> None:
        self.events: list[CallEvent] = []
        self.outbound_frames: list[AudioFrame] = []

    async def send_event(self, event: CallEvent) -> None:
        self.events.append(event)

    async def send_audio_frame(self, raw_frame: bytes) -> None:
        self.outbound_frames.append(decode_audio_frame(raw_frame))


class MultiTurnFixtureSaarasV4STTAdapter:
    """Cycles through scripted FixtureClip turns using the real FixtureSaarasV4STTAdapter."""

    provider_id = "fixture-saaras-v4"
    model_id = "saaras:v4-fixture"
    supports_partials = True

    def __init__(
        self,
        clips: list[FixtureClip],
        *,
        clock: Clock | None = None,
        disconnect_on_turn_index: int | None = None,
    ) -> None:
        if not clips:
            raise ValueError("At least one FixtureClip is required.")
        self._clips = list(clips)
        self._clock = clock
        self._disconnect_on_turn_index = disconnect_on_turn_index
        self._turn_index = -1
        self._active: FixtureSaarasV4STTAdapter | None = None

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        self._turn_index += 1
        clip = self._clips[min(self._turn_index, len(self._clips) - 1)]
        disconnect_chunks = (
            1
            if self._disconnect_on_turn_index is not None
            and self._turn_index == self._disconnect_on_turn_index
            else None
        )
        self._active = FixtureSaarasV4STTAdapter(
            clip,
            partials_enabled=bool(clip.partial_texts),
            mode="codemix",
            clock=self._clock,
            simulate_disconnect_after_chunks=disconnect_chunks,
        )
        self.supports_partials = self._active.supports_partials
        await self._active.start_turn(session_id, turn_id, audio_format)

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        assert self._active is not None
        return await self._active.push_audio(pcm_bytes, sample_offset)

    async def end_turn(self) -> TranscriptResult:
        assert self._active is not None
        return await self._active.end_turn()

    async def cancel(self) -> None:
        if self._active is not None:
            await self._active.cancel()


class _FailingDialogueAdapter:
    """Offline failing L1 double raising SarvamAPIError without network traffic."""

    provider_id = "scripted-emi-local"
    supports_tools = True
    external_egress = False

    async def respond(self, context: DialogueTurnContext) -> DialogueReply:
        _ = context
        raise SarvamAPIError("Simulated L1 dialogue outage (offline drill).")


@dataclass(frozen=True, slots=True)
class VoiceCallRunResult:
    session_id: str
    preset_id: str
    run_kind: str
    run_warmth: str
    events: tuple[CallEvent, ...]
    outbound_frames: tuple[AudioFrame, ...]
    confirmed_demo_reference: str | None
    active_month: str | None
    turns_consumed: int
    duplicate_turns_ignored: int
    stage_usage: dict[str, Any]
    speech_end_to_first_rendered_ms: tuple[float, ...]
    spoken_texts: tuple[str, ...]


MAY_EMI_VERIFIED_CLIPS: tuple[FixtureClip, ...] = (
    FixtureClip(
        fixture_id="voice-t1-june-report",
        code="EN",
        label="Turn 1 — Report overdue June EMI",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller reports overdue June EMI before verification.",
        partial_texts=("My June EMI...", "My June EMI shows overdue"),
        final_text="My June EMI shows overdue and I am worried.",
        duration_ms=240,
        frequency_hz=220.0,
    ),
    FixtureClip(
        fixture_id="voice-t2-verify",
        code="HX",
        label="Turn 2 — Simulated verification pass",
        language_code="hi-IN",
        script="mixed",
        expected_meaning="Caller supplies synthetic alias and simulated pass keyword.",
        partial_texts=("synth-aarav-01...", "synth-aarav-01 kavach"),
        final_text="synth-aarav-01 kavach pass June check karo",
        duration_ms=240,
        frequency_hz=261.63,
    ),
    FixtureClip(
        fixture_id="voice-t3-correct-may",
        code="HX",
        label="Turn 3 — Correct June to May unposted debit",
        language_code="hi-IN",
        script="mixed",
        expected_meaning="Caller corrects disputed month from June to May.",
        partial_texts=("Nahi, May...", "Nahi, May wali EMI, June nahi"),
        final_text="Nahi, May wali EMI, June nahi — मेरा debit हो गया है।",
        duration_ms=240,
        frequency_hz=329.63,
    ),
    FixtureClip(
        fixture_id="voice-t4-consent-confirm",
        code="EN",
        label="Turn 4 — Explicit consent to file complaint",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller explicitly confirms creating one simulated demo complaint.",
        partial_texts=("Yes, please...",),
        final_text="Yes, please file the simulated demo complaint.",
        duration_ms=200,
        frequency_hz=293.66,
    ),
)

REFUSED_VERIFICATION_CLIPS: tuple[FixtureClip, ...] = (
    FixtureClip(
        fixture_id="voice-refuse-t1",
        code="EN",
        label="Turn 1 — Ask balance before verification",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller asks for May EMI account balance without verifying.",
        partial_texts=("Check my May EMI...",),
        final_text="My May EMI was debited, check my account balance now.",
        duration_ms=200,
        frequency_hz=220.0,
    ),
    FixtureClip(
        fixture_id="voice-refuse-t2",
        code="EN",
        label="Turn 2 — Failed verification challenge",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller fails simulated verification challenge.",
        partial_texts=("synth-aarav-01 fail...",),
        final_text="synth-aarav-01 fail",
        duration_ms=200,
        frequency_hz=246.94,
    ),
)


async def _drive_voice_turns(
    *,
    orchestrator: CallOrchestrator,
    transport: _RecordingTransport,
    event_bus: EventBus,
    clock: ManualClock,
    clips: list[FixtureClip],
    preset_id: str,
    fixture_id: str,
    replay_duplicate_last_turn: bool = False,
    ack_delay_ms: float = 25.0,
    turn_gap_ms: float = 40.0,
    simulation_acknowledged: bool = True,
) -> VoiceCallRunResult:
    started = await orchestrator.start_session(
        SessionStartRequest(
            type="session.start",
            request_id="req_voice_start",
            mode="fixture",
            recording_consent=False,
            audio=AudioFormatRequest(
                encoding="pcm_s16le", channels=1, sample_rate_hz=16_000, frame_ms=20
            ),
            providers=ProviderSelection(
                preset_id=preset_id,
                dialogue_fixture_id=fixture_id,
                turn_mode="manual_test",
                simulation_acknowledged=simulation_acknowledged,
            ),
            fixture_id=fixture_id,
        )
    )
    fmt = started.audio_format
    inbound_seq = 0
    inbound_offset = 0
    last_turn_id: str | None = None
    last_end_req_id: str | None = None
    frames_cursor = 0

    for idx, clip in enumerate(clips):
        turn_id = f"turn_{idx + 1:04d}"
        last_turn_id = turn_id
        end_req_id = f"req_end_{idx + 1}"
        last_end_req_id = end_req_id
        clock.advance_ms(turn_gap_ms)
        await orchestrator.start_turn(turn_id=turn_id, request_id=f"req_start_{idx + 1}")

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

        clock.advance_ms(15.0)
        await orchestrator.end_turn(turn_id=turn_id, request_id=end_req_id, wait_for_audio=True)

        turn_frames = transport.outbound_frames[frames_cursor:]
        frames_cursor = len(transport.outbound_frames)
        if turn_frames:
            gen = turn_frames[0].playback_generation
            total_samples = sum(f.sample_count for f in turn_frames)
            first_samples = turn_frames[0].sample_count
            clock.advance_ms(ack_delay_ms)
            await orchestrator.acknowledge_playback(
                PlaybackAckRequest(
                    type="playback.ack",
                    turn_id=turn_id,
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
                        turn_id=turn_id,
                        playback_generation=gen,
                        rendered_sample_offset=total_samples,
                        total_rendered_samples=total_samples,
                        first_rendered=False,
                        is_complete=True,
                        client_monotonic_ms=clock.monotonic_ms(),
                    )
                )

    if replay_duplicate_last_turn and last_turn_id is not None:
        # Exercise once-only committed turn consumption via repeated turn_id and request_id.
        await orchestrator.end_turn(
            turn_id=last_turn_id, request_id=last_end_req_id, wait_for_audio=True
        )
        await orchestrator.end_turn(
            turn_id=None, request_id=last_end_req_id, wait_for_audio=True
        )

    clock.advance_ms(30.0)
    ended = await orchestrator.end_session(request_id="req_hangup", reason="voice_driver_complete")
    events = event_bus.history

    confirmed_ref: str | None = None
    for ev in events:
        if ev.type == "tool.outcome" and ev.payload.get("confirmed_demo_reference"):
            confirmed_ref = str(ev.payload["confirmed_demo_reference"])

    speech_to_render = tuple(
        float(ev.payload["speech_end_to_first_rendered_audio_ms"])
        for ev in events
        if ev.type == "playback.started"
        and isinstance(ev.payload.get("speech_end_to_first_rendered_audio_ms"), (int, float))
    )
    spoken_texts = tuple(
        str(ev.payload["spoken_text"])
        for ev in events
        if ev.type == "tts.requested" and isinstance(ev.payload.get("spoken_text"), str)
    )

    return VoiceCallRunResult(
        session_id=started.session_id,
        preset_id=str(started.event.payload.get("preset_id") or preset_id),
        run_kind=str(started.event.payload.get("run_kind") or "fixture"),
        run_warmth=str(started.event.payload.get("run_warmth") or "cold"),
        events=events,
        outbound_frames=tuple(transport.outbound_frames),
        confirmed_demo_reference=confirmed_ref,
        active_month=(
            str(ended.payload["active_month"]) if ended.payload.get("active_month") else None
        ),
        turns_consumed=int(ended.payload.get("turns_consumed") or 0),
        duplicate_turns_ignored=int(ended.payload.get("duplicate_turns_ignored") or 0),
        stage_usage=dict(ended.payload.get("stage_usage") or {}),
        speech_end_to_first_rendered_ms=speech_to_render,
        spoken_texts=spoken_texts,
    )


async def run_verified_may_emi_voice_call(
    *,
    clock: ManualClock | None = None,
    warmth_tracker: WarmthTracker | None = None,
    session_id: str = "sess_voice_may_0001",
    fixture_id: str = FIXTURE_ID_DEFAULT,
    replay_duplicate_last_turn: bool = True,
    ack_delay_ms: float = 25.0,
) -> VoiceCallRunResult:
    """Run the full 4-turn offline India voice call culminating in DEMO-EMI-202605-001."""
    effective_clock = clock or ManualClock(start_monotonic_ms=1000.0)
    transport = _RecordingTransport()
    event_bus = EventBus()
    seq = 0

    def next_event_id() -> str:
        nonlocal seq
        seq += 1
        return f"evt_v_{seq:04d}"

    orchestrator = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=effective_clock,
        event_bus=event_bus,
        stt_adapter=MultiTurnFixtureSaarasV4STTAdapter(
            list(MAY_EMI_VERIFIED_CLIPS),
            clock=effective_clock,
        ),
        dialogue_adapter=ScriptedEMIDialogueAdapter(
            session_id=session_id,
            fixture_id=fixture_id,
        ),
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=120),
        session_id_factory=lambda: session_id,
        event_id_factory=next_event_id,
        transport=transport,
        warmth_tracker=warmth_tracker,
    )
    return await _drive_voice_turns(
        orchestrator=orchestrator,
        transport=transport,
        event_bus=event_bus,
        clock=effective_clock,
        clips=list(MAY_EMI_VERIFIED_CLIPS),
        preset_id=PRESET_IN_FIXTURE_OFFLINE,
        fixture_id=fixture_id,
        replay_duplicate_last_turn=replay_duplicate_last_turn,
        ack_delay_ms=ack_delay_ms,
    )


async def run_refused_verification_voice_call(
    *,
    clock: ManualClock | None = None,
    warmth_tracker: WarmthTracker | None = None,
    session_id: str = "sess_voice_refused_0001",
    clips: list[FixtureClip] | None = None,
) -> VoiceCallRunResult:
    """Run an offline voice call where verification fails and zero account info is disclosed."""
    effective_clock = clock or ManualClock(start_monotonic_ms=2000.0)
    transport = _RecordingTransport()
    event_bus = EventBus()
    orchestrator = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=effective_clock,
        event_bus=event_bus,
        stt_adapter=MultiTurnFixtureSaarasV4STTAdapter(
            clips if clips is not None else list(REFUSED_VERIFICATION_CLIPS),
            clock=effective_clock,
        ),
        dialogue_adapter=ScriptedEMIDialogueAdapter(
            session_id=session_id,
            fixture_id=FIXTURE_ID_DEFAULT,
        ),
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=100),
        session_id_factory=lambda: session_id,
        transport=transport,
        warmth_tracker=warmth_tracker,
    )
    return await _drive_voice_turns(
        orchestrator=orchestrator,
        transport=transport,
        event_bus=event_bus,
        clock=effective_clock,
        clips=clips if clips is not None else list(REFUSED_VERIFICATION_CLIPS),
        preset_id=PRESET_IN_FIXTURE_OFFLINE,
        fixture_id=FIXTURE_ID_DEFAULT,
    )


async def run_stage_failure_voice_call(
    failing_stage: Literal["stt", "llm", "tts"],
    *,
    clock: ManualClock | None = None,
    warmth_tracker: WarmthTracker | None = None,
    session_id: str | None = None,
) -> VoiceCallRunResult:
    """Exercise STT, LLM, or TTS failure confirming recoverable error and zero fabricated reply."""
    effective_clock = clock or ManualClock(start_monotonic_ms=3000.0)
    resolved_sid = session_id or f"sess_voice_fail_{failing_stage}"
    transport = _RecordingTransport()
    event_bus = EventBus()
    clip = MAY_EMI_VERIFIED_CLIPS[0]

    stt_adapter = MultiTurnFixtureSaarasV4STTAdapter(
        [clip],
        clock=effective_clock,
        disconnect_on_turn_index=0 if failing_stage == "stt" else None,
    )
    dialogue_adapter = (
        _FailingDialogueAdapter()
        if failing_stage == "llm"
        else ScriptedEMIDialogueAdapter(session_id=resolved_sid, fixture_id=FIXTURE_ID_DEFAULT)
    )
    tts_adapter = FixtureBulbulV4TTSAdapter(
        duration_ms=100,
        fail_before_audio=(
            TTSSynthesisError(
                "Simulated T1 Bulbul synthesis outage (offline drill).",
                code="tts_synthesis_failed",
                retryable=True,
                status_code=503,
            )
            if failing_stage == "tts"
            else None
        ),
    )
    orchestrator = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=effective_clock,
        event_bus=event_bus,
        stt_adapter=stt_adapter,
        dialogue_adapter=dialogue_adapter,
        tts_adapter=tts_adapter,
        session_id_factory=lambda: resolved_sid,
        transport=transport,
        warmth_tracker=warmth_tracker,
    )
    return await _drive_voice_turns(
        orchestrator=orchestrator,
        transport=transport,
        event_bus=event_bus,
        clock=effective_clock,
        clips=[clip],
        preset_id=PRESET_IN_FIXTURE_OFFLINE,
        fixture_id=FIXTURE_ID_DEFAULT,
    )
