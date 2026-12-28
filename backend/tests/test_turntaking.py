"""Ticket #7 tests: shared local VAD, pause/endpointing boundaries, backchannel vs takeover,
cancellation & unheard-tail truncation, SQLite config persistence, and benchmark separation.
"""

from __future__ import annotations

import asyncio
import json
import math
import struct
from pathlib import Path
from typing import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from app.adapters.dialogue.sarvam_105b import Sarvam105BDialogueAdapter
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.protocols import DialogueReply, DialogueTurnContext, SynthesizedAudioChunk
from app.clock import ManualClock
from app.config import Settings
from app.contracts.audio_frame import AudioDirection, AudioFrame, AudioFrameFlags
from app.contracts.events import PlaybackAckRequest, SessionStartRequest
from app.contracts.session import AudioFormat, ProviderSelection
from app.main import create_app
from app.observability.event_bus import EventBus
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore
from app.orchestrator.session_manager import CallOrchestrator, UnsupportedSettingError
from app.turntaking import (
    DEFAULT_COMPLETE_SILENCE_MS,
    DEFAULT_UNFINISHED_SILENCE_MS,
    InterruptionTrialRecord,
    SIGNAL_SOURCE_FALLBACK,
    SileroOrEnergyVAD,
    UNAVAILABLE_SILERO_ONNX,
    assess_transcript_completeness,
    classify_interruption,
    compute_benchmark_summary,
    nearest_rank_percentile,
    truncate_assistant_reply_to_rendered,
)

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


def _make_pcm_tone(*, sample_rate_hz: int = 16_000, duration_ms: int = 20, amplitude: int = 12_000, freq_hz: float = 300.0) -> bytes:
    count = (sample_rate_hz * duration_ms) // 1000
    samples = [int(amplitude * math.sin(2.0 * math.pi * freq_hz * i / sample_rate_hz)) for i in range(count)]
    return struct.pack(f"<{count}h", *samples)


def _make_pcm_silence(*, sample_rate_hz: int = 16_000, duration_ms: int = 20) -> bytes:
    count = (sample_rate_hz * duration_ms) // 1000
    return b"\x00\x00" * count


class _SlowChunkTTS:
    """Controllable TTS emitting multiple 20 ms chunks so takeover can cancel mid-stream."""

    provider_id = "slow-test-tts"
    voice_id = "test-voice"
    model_id = "slow-test-tts-v1"
    supports_streaming = True
    uses_external_network = False

    def __init__(self, *, chunks: int = 20, delay_s: float = 0.05) -> None:
        self._chunks = chunks
        self._delay_s = delay_s
        self.cancelled = False
        self.chunks_yielded = 0

    async def synthesize(
        self,
        text: str,
        audio_format: AudioFormat,
        *,
        language: str | None = None,
    ) -> AsyncIterator[SynthesizedAudioChunk]:
        self.cancelled = False
        pcm = _make_pcm_tone(sample_rate_hz=audio_format.sample_rate_hz, duration_ms=20, amplitude=4000)
        for idx in range(self._chunks):
            if self.cancelled:
                break
            self.chunks_yielded += 1
            yield SynthesizedAudioChunk(
                pcm_bytes=pcm,
                sample_rate_hz=audio_format.sample_rate_hz,
                channels=audio_format.channels,
                encoding=audio_format.encoding,
                is_synthetic=True,
                is_final=(idx == self._chunks - 1),
                voice=self.voice_id,
                provider=self.provider_id,
            )
            await asyncio.sleep(self._delay_s)

    async def cancel(self) -> None:
        self.cancelled = True


class _SlowDialogueAdapter:
    """Test dialogue adapter that pauses inside respond() so takeover can cancel active LLM work."""

    provider_id = "slow-test-llm"
    supports_tools = False
    external_egress = False

    def __init__(self, *, gate: asyncio.Event | None = None) -> None:
        self._gate = gate
        self.cancelled = False

    async def respond(self, context: DialogueTurnContext) -> DialogueReply:
        if self._gate is not None:
            try:
                await self._gate.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return DialogueReply(
            text="May EMI shows a reported debit awaiting confirmation. Would you like me to file complaint REF_SECRET_TAIL?",
            language="en-IN",
            provider=self.provider_id,
            prompt_version="test-v1",
        )


def test_vad_fallback_explicit_labeling_and_pcm_detection() -> None:
    vad = SileroOrEnergyVAD(sample_rate_hz=16_000, onset_smooth_frames=2, force_fallback=True)
    assert vad.signal_source == SIGNAL_SOURCE_FALLBACK
    assert vad.silero_available is False
    assert UNAVAILABLE_SILERO_ONNX in vad.unavailable_signals

    silence = _make_pcm_silence()
    tone = _make_pcm_tone()

    r0 = vad.process_frame(silence)
    assert r0.is_speech is False
    assert r0.signal_source == SIGNAL_SOURCE_FALLBACK

    # Two consecutive tone frames trigger onset smoothing.
    r1 = vad.process_frame(tone)
    assert r1.is_speech is False
    r2 = vad.process_frame(tone)
    assert r2.is_speech is True
    assert r2.signal_source == SIGNAL_SOURCE_FALLBACK
    assert UNAVAILABLE_SILERO_ONNX in r2.unavailable_signals

    # Hangover holds 1 frame then drops cleanly to silence.
    r3 = vad.process_frame(silence)
    assert r3.is_speech is True
    r4 = vad.process_frame(silence)
    assert r4.is_speech is False


def test_completeness_classifier_en_hi_hx() -> None:
    for incomplete in ("Mera EMI...", "मेरा ईएमआई...", "My May...", "actually...", "Mera EMI", "मेरा ईएमआई"):
        res = assess_transcript_completeness(incomplete)
        assert res.is_complete is False, f"Expected incomplete for {incomplete!r}"
        assert res.applied_threshold_ms == DEFAULT_UNFINISHED_SILENCE_MS

    for complete in (
        "May ka debited hai",
        "Check my May EMI please.",
        "I meant May, not June.",
        "What is my balance?",
        "haan",
        "हाँ",
        "मेरा मई का ईएमआई कट गया है।",
    ):
        res = assess_transcript_completeness(complete)
        assert res.is_complete is True, f"Expected complete for {complete!r}"
        assert res.applied_threshold_ms == DEFAULT_COMPLETE_SILENCE_MS


def test_interruption_classifier_backchannel_vs_takeover() -> None:
    for bc in ("haan", "हाँ", "hmm", "okay", "achha", "अच्छा", "जी", "right", "yes"):
        res = classify_interruption(text=bc, speech_duration_ms=300, playback_active=True, playback_generation=1)
        assert res.decision == "backchannel_continue", f"False stop for {bc!r}"

    # Embedded backchannel followed by correction MUST be takeover.
    for takeover in (
        "haan nahi, May wali EMI",
        "ok wait",
        "nahi",
        "नहीं",
        "ruko",
        "stop",
        "actually June nahi May",
        "galat",
        "sorry",
        "hold on",
    ):
        res = classify_interruption(text=takeover, speech_duration_ms=350, playback_active=True, playback_generation=1)
        assert res.decision == "takeover_stop", f"Missed takeover for {takeover!r}"

    # Pure "haan" held longer than backchannel_max_ms becomes a sustained barge-in takeover.
    long_bc = classify_interruption(text="haan", speech_duration_ms=900, playback_active=True, playback_generation=1)
    assert long_bc.decision == "takeover_stop"
    assert long_bc.reason == "sustained_barge_in_duration"


@pytest.mark.asyncio
async def test_boundary_a_complete_request_commits_once_after_450ms() -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(clock=clock, vad=SileroOrEnergyVAD(force_fallback=True))
    started = await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    tt = started.event.payload["turntaking"]
    assert tt["turn_mode"] == "shared_vad"
    assert tt["complete_silence_ms"] == 450
    assert tt["unfinished_silence_ms"] == 1200
    assert tt["signal_source"] == SIGNAL_SOURCE_FALLBACK
    assert UNAVAILABLE_SILERO_ONNX in tt["unavailable_signals"]

    await orch.start_turn()
    ev_speech = await orch.evaluate_vad_step(is_speech=True, transcript="May ka debited hai", duration_ms=400)
    assert ev_speech[0].payload["decision"] == "wait"

    # Silence begins at +0 ms; at +440 ms (< 450 ms) must still WAIT.
    ev_s0 = await orch.evaluate_vad_step(is_speech=False)
    assert ev_s0[0].payload["decision"] == "wait"
    clock.advance_ms(440)
    ev_440 = await orch.evaluate_vad_step(is_speech=False)
    assert ev_440[0].payload["decision"] == "wait"
    assert ev_440[0].payload["applied_threshold_ms"] == 450

    # At +450 ms commits EXACTLY once.
    clock.advance_ms(10)
    ev_450 = await orch.evaluate_vad_step(is_speech=False)
    assert ev_450[0].payload["decision"] == "commit_turn"
    assert ev_450[0].payload["applied_threshold_ms"] == 450
    assert any(e.type == "turn.ended" for e in ev_450)
    assert any(e.type == "llm.reply_text" for e in ev_450)

    # Further silence MUST NOT re-commit.
    clock.advance_ms(500)
    ev_after = await orch.evaluate_vad_step(is_speech=False)
    assert ev_after[0].payload["decision"] == "idle"
    assert not any(e.type == "turn.ended" for e in ev_after)
    assert sum(1 for e in orch.event_bus.history if e.type == "turn.ended") == 1
    await orch.end_session()


@pytest.mark.asyncio
async def test_boundary_b_unfinished_phrase_1000ms_pause_resets_and_commits_one_turn() -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(clock=clock, vad=SileroOrEnergyVAD(force_fallback=True))
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.start_turn()
    await orch.evaluate_vad_step(is_speech=True, transcript="Mera EMI...", duration_ms=300)

    # Pause starts; advance 1,000 ms (< 1,200 ms unfinished threshold) -> MUST keep waiting!
    await orch.evaluate_vad_step(is_speech=False)
    clock.advance_ms(1000)
    ev_pause = await orch.evaluate_vad_step(is_speech=False)
    assert ev_pause[0].payload["decision"] == "wait"
    assert ev_pause[0].payload["applied_threshold_ms"] == 1200
    assert ev_pause[0].payload["completeness"]["status"] == "incomplete"

    # Caller resumes with continuation -> resets silence timer and stitches transcript.
    clock.advance_ms(50)
    ev_resume = await orch.evaluate_vad_step(is_speech=True, transcript="May ka debited hai", duration_ms=400)
    assert ev_resume[0].payload["decision"] == "wait"
    assert ev_resume[0].payload["evidence"]["timer_reset"] is True
    assert ev_resume[0].payload["pause_resets"] == 1
    assert ev_resume[0].payload["transcript"] == "Mera EMI May ka debited hai"
    assert ev_resume[0].payload["applied_threshold_ms"] == 450

    # Complete silence starts fresh; commits after 450 ms as ONE single turn.
    await orch.evaluate_vad_step(is_speech=False)
    clock.advance_ms(450)
    ev_commit = await orch.evaluate_vad_step(is_speech=False)
    assert ev_commit[0].payload["decision"] == "commit_turn"
    stt_final = next(e for e in ev_commit if e.type == "stt.final")
    assert stt_final.payload["text"] == "Mera EMI May ka debited hai"
    assert sum(1 for e in orch.event_bus.history if e.type == "turn.ended") == 1
    await orch.end_session()


@pytest.mark.asyncio
async def test_boundary_c_changing_threshold_450_to_900_changes_commit_timing() -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(clock=clock, vad=SileroOrEnergyVAD(force_fallback=True))
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad", complete_silence_ms=450),
        )
    )
    cfg_event = await orch.update_turntaking_config(complete_silence_ms=900)
    assert cfg_event.type == "turntaking.config_updated"
    assert cfg_event.payload["turntaking"]["complete_silence_ms"] == 900

    await orch.start_turn()
    await orch.evaluate_vad_step(is_speech=True, transcript="May ka debited hai", duration_ms=300)
    await orch.evaluate_vad_step(is_speech=False)

    # At 450 ms (old threshold) MUST still WAIT.
    clock.advance_ms(450)
    ev_450 = await orch.evaluate_vad_step(is_speech=False)
    assert ev_450[0].payload["decision"] == "wait"
    assert ev_450[0].payload["applied_threshold_ms"] == 900

    # At 899 ms still waiting; at 900 ms commits.
    clock.advance_ms(449)
    ev_899 = await orch.evaluate_vad_step(is_speech=False)
    assert ev_899[0].payload["decision"] == "wait"
    clock.advance_ms(1)
    ev_900 = await orch.evaluate_vad_step(is_speech=False)
    assert ev_900[0].payload["decision"] == "commit_turn"
    await orch.end_session()


@pytest.mark.asyncio
async def test_boundary_d_short_haan_during_playback_keeps_playback_active() -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    tts = _SlowChunkTTS(chunks=10, delay_s=0.02)
    orch = CallOrchestrator(clock=clock, tts_adapter=tts, vad=SileroOrEnergyVAD(force_fallback=True))
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.submit_text_turn(text="Check May EMI", wait_for_audio=False)
    await asyncio.sleep(0.03)
    gen_before = orch.active_playback_generation
    assert gen_before is not None and gen_before >= 1

    ev_bc = await orch.handle_interruption(
        text="haan",
        speech_duration_ms=260,
        expected_label="acknowledgment",
        language_code="HX",
    )
    assert [e.type for e in ev_bc] == ["interruption.evaluated", "interruption.backchannel"]
    assert ev_bc[1].payload["decision"] == "backchannel_continue"
    assert ev_bc[1].payload["playback_preserved"] is True
    assert orch.active_playback_generation == gen_before
    assert tts.cancelled is False

    await orch.await_active_audio()
    summary = orch.get_turntaking_summary()
    assert summary["counters"]["false_stop_count"] == 0
    assert summary["counters"]["ack_count"] == 1
    assert summary["benchmark"]["acknowledgment_gate"]["false_stop_rate"] == 0.0
    await orch.end_session()


@pytest.mark.asyncio
async def test_boundary_e_takeover_cancels_tts_retires_gen_rejects_late_acks_and_truncates_history() -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    tts = _SlowChunkTTS(chunks=30, delay_s=0.03)
    dialogue = ScriptedEMIDialogueAdapter(session_id="sess_t7_trunc")
    orch = CallOrchestrator(
        clock=clock,
        dialogue_adapter=dialogue,
        tts_adapter=tts,
        vad=SileroOrEnergyVAD(force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.submit_text_turn(text="Hi, I am test_user_01", wait_for_audio=False)
    await asyncio.sleep(0.05)
    old_gen = orch.active_playback_generation
    assert old_gen is not None

    # Inject a distinctive unheard-tail detail/question into the last assistant history entry.
    dialogue.state.delivered_turns[-1]["text"] = (
        "Thank you for verifying. UNIQUE_UNHEARD_DETAIL: Do you want code ZXQ991 emailed?"
    )
    orch._generation_reply_text[old_gen] = dialogue.state.delivered_turns[-1]["text"]
    orch._generation_total_samples[old_gen] = 16_000

    # Caller rendered only first 4,000 samples (25% -> heard prefix stops before UNIQUE_UNHEARD_DETAIL).
    onset_ms = clock.monotonic_ms() - orch._session_start_ms
    clock.advance_ms(95)
    events = await orch.handle_interruption(
        text="Haan nahi, May wali EMI, June nahi.",
        speech_duration_ms=780,
        onset_ms=onset_ms,
        rendered_sample_offset=4_000,
        total_samples=16_000,
        expected_label="interruption",
        language_code="HX",
    )

    types = [e.type for e in events]
    assert "interruption.evaluated" in types
    assert "playback.cancelled" in types
    assert "interruption.takeover" in types
    takeover = next(e for e in events if e.type == "interruption.takeover")
    assert takeover.payload["decision"] == "takeover_stop"
    assert takeover.payload["onset_to_stop_ms"] == 95.0
    assert takeover.payload["cancelled_generation"] == old_gen
    assert takeover.payload["min_valid_generation"] == old_gen + 1
    assert tts.cancelled is True
    assert orch.active_playback_generation is None

    # Late ack for retired generation MUST be rejected (ignored).
    late_events = await orch.acknowledge_playback(
        PlaybackAckRequest(
            type="playback.ack",
            playback_generation=old_gen,
            rendered_sample_offset=12_000,
            total_rendered_samples=12_000,
            first_rendered=False,
            is_complete=True,
        )
    )
    assert late_events == []

    # Verify unheard tail was REMOVED from dialogue history before next turn!
    last_assistant = next(t for t in reversed(dialogue.state.delivered_turns) if t["role"] == "assistant")
    assert "UNIQUE_UNHEARD_DETAIL" not in last_assistant["text"]
    assert "ZXQ991" not in last_assistant["text"]
    assert "Thank" in last_assistant["text"]

    # Subsequent turn on Sarvam-style message builder sees ONLY heard prefix, never unheard tail.
    sarvam_check = Sarvam105BDialogueAdapter(api_key="synthetic-test-key", session_id="sess_check")
    sarvam_check.restore_snapshot(dialogue.get_pre_turn_snapshot())
    next_messages = sarvam_check._build_messages("Check May EMI")
    joined = "\n".join(str(m.get("content", "")) for m in next_messages)
    assert "UNIQUE_UNHEARD_DETAIL" not in joined
    assert "ZXQ991" not in joined
    assert "do NOT assume" in joined.lower() or "do not assume" in joined.lower()

    await orch.end_session()


@pytest.mark.asyncio
async def test_takeover_cancels_in_flight_llm_generation() -> None:
    gate = asyncio.Event()
    slow_llm = _SlowDialogueAdapter(gate=gate)
    orch = CallOrchestrator(
        clock=ManualClock(),
        dialogue_adapter=slow_llm,
        vad=SileroOrEnergyVAD(force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    turn_task = asyncio.create_task(orch.submit_text_turn(text="Check June EMI", wait_for_audio=False))
    await asyncio.sleep(0.02)

    ev = await orch.handle_interruption(text="Wait, stop!", speech_duration_ms=400)
    await turn_task
    takeover = next(e for e in ev if e.type == "interruption.takeover")
    assert takeover.payload["llm_cancelled"] is True
    assert slow_llm.cancelled is True
    # No stale llm.reply_text emitted after cancellation.
    assert not any(e.type == "llm.reply_text" for e in orch.event_bus.history)
    await orch.end_session()


def test_uncertain_truncation_when_alignment_unavailable() -> None:
    res = truncate_assistant_reply_to_rendered(
        "Your May EMI shows a reported debit. Should I raise a complaint?",
        rendered_sample_offset=None,
        total_samples=16_000,
        alignment_available=True,
    )
    assert res.truncation_certainty == "uncertain"
    assert res.clarification_needed is True
    assert res.heard_text == ""
    assert "complaint" in res.unheard_tail

    res_no_align = truncate_assistant_reply_to_rendered(
        "Your May EMI shows a reported debit. Should I raise a complaint?",
        rendered_sample_offset=4_000,
        total_samples=16_000,
        alignment_available=False,
    )
    assert res_no_align.truncation_certainty == "uncertain"
    assert res_no_align.clarification_needed is True
    assert res_no_align.heard_text == ""


@pytest.mark.asyncio
async def test_turntaking_config_persisted_in_sqlite_session_metadata(tmp_path: Path) -> None:
    db_path = tmp_path / "turntaking_test.sqlite3"
    store = SQLiteEventStore(db_path)
    bus = EventBus()
    bus.subscribe(SQLiteEventSink(store))
    try:
        orch = CallOrchestrator(
            clock=ManualClock(),
            event_bus=bus,
            vad=SileroOrEnergyVAD(force_fallback=True),
        )
        started = await orch.start_session(
            SessionStartRequest(
                type="session.start",
                mode="fixture",
                providers=ProviderSelection(
                    turn_mode="shared_vad",
                    complete_silence_ms=520,
                    unfinished_silence_ms=1400,
                ),
            )
        )
        await orch.update_turntaking_config(complete_silence_ms=700)
        await orch.end_session()

        detail = store.get_session_detail(started.session_id)
        assert detail is not None
        assert detail["session"]["turn_mode"] == "shared_vad"
        assert detail["session"]["complete_silence_ms"] == 700
        assert detail["session"]["unfinished_silence_ms"] == 1400
        assert detail["session"]["turntaking_config"]["signal_source"] == SIGNAL_SOURCE_FALLBACK
        assert UNAVAILABLE_SILERO_ONNX in detail["session"]["turntaking_config"]["unavailable_signals"]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_provider_native_rejected_explicitly() -> None:
    orch = CallOrchestrator(clock=ManualClock())
    with pytest.raises(UnsupportedSettingError) as exc_info:
        await orch.start_session(
            SessionStartRequest(
                type="session.start",
                providers=ProviderSelection(turn_mode="provider_native"),
            )
        )
    assert exc_info.value.code == "unsupported_turn_mode"


def test_benchmark_summary_separates_latency_and_marks_non_qualifying() -> None:
    trials = [
        InterruptionTrialRecord("i1", "interruption", "EN", "wait", 500, 100, 220, 120, "takeover_stop", False, False),
        InterruptionTrialRecord("i2", "interruption", "HI", "रुको", 600, 200, 460, 260, "takeover_stop", False, False),
        InterruptionTrialRecord("a1", "acknowledgment", "HX", "haan", 250, 300, None, None, "backchannel_continue", False, False),
        InterruptionTrialRecord("a2", "acknowledgment", "EN", "okay", 280, 400, None, None, "backchannel_continue", False, False),
    ]
    summary = compute_benchmark_summary(trials, ordinary_response_latencies_ms=[810.0, 940.0])
    assert summary["sample_qualifies_full_benchmark"] is False
    assert summary["interruption_gate"]["goal_p95_ms"] == 300.0
    assert summary["interruption_gate"]["p50_ms"] == 120.0
    assert summary["interruption_gate"]["p95_ms"] == 260.0
    assert summary["acknowledgment_gate"]["goal_max_rate"] == 0.05
    assert summary["acknowledgment_gate"]["false_stop_rate"] == 0.0
    assert summary["ordinary_response_latency"]["metric"] == "speech_end_to_first_rendered_audio_ms"
    assert summary["ordinary_response_latency"]["p50_ms"] == 810.0
    assert nearest_rank_percentile([float(i) for i in range(1, 61)], 95) == 57.0


def test_turntaking_api_and_ws_shared_vad() -> None:
    app = create_app(settings=Settings())
    with TestClient(app) as client:
        status = client.get("/api/turntaking/status")
        assert status.status_code == 200
        body = status.json()
        assert body["supported_turn_modes"] == ["manual_test", "shared_vad"]
        assert body["unsupported_turn_modes"] == ["provider_native"]
        assert body["default_complete_silence_ms"] == 450
        assert body["default_unfinished_silence_ms"] == 1200
        assert body["signal_source"] in {"silero_vad", SIGNAL_SOURCE_FALLBACK}

        bench = client.get("/api/turntaking/benchmark")
        assert bench.status_code == 200
        bench_body = bench.json()
        assert bench_body["sample_qualifies_full_benchmark"] is False
        assert bench_body["interruption_gate"]["goal_p95_ms"] == 300.0
        assert bench_body["acknowledgment_gate"]["goal_max_rate"] == 0.05
        assert len(bench_body["examples"]) == 6

        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "mode": "fixture",
                        "providers": {
                            "turn_mode": "shared_vad",
                            "complete_silence_ms": 450,
                            "unfinished_silence_ms": 1200,
                        },
                    }
                )
            )
            started = json.loads(ws.receive_text())
            assert started["type"] == "session.started"
            assert started["payload"]["turntaking"]["turn_mode"] == "shared_vad"

            ws.send_text(
                json.dumps(
                    {
                        "type": "turntaking.config",
                        "complete_silence_ms": 600,
                        "unfinished_silence_ms": 1350,
                    }
                )
            )
            cfg_ev = json.loads(ws.receive_text())
            assert cfg_ev["type"] == "turntaking.config_updated"
            assert cfg_ev["payload"]["turntaking"]["complete_silence_ms"] == 600

            ws.send_text(json.dumps({"type": "interruption.evaluate", "text": "haan", "speech_duration_ms": 250}))
            ev1 = json.loads(ws.receive_text())
            ev2 = json.loads(ws.receive_text())
            assert ev1["type"] == "interruption.evaluated"
            assert ev2["type"] == "interruption.backchannel"

            ws.send_text(json.dumps({"type": "session.end", "reason": "test_done"}))
            ended = json.loads(ws.receive_text())
            assert ended["type"] == "session.ended"


class _StreamingPartialSTT:
    """Minimal STT stub emitting predetermined partials per push_audio call."""

    provider_id = "streaming-partial-test-stt"
    supports_partials = True

    def __init__(self, partial_text: str) -> None:
        self._partial_text = partial_text

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        pass

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int):
        from app.adapters.protocols import TranscriptResult

        return [
            TranscriptResult(
                text=self._partial_text,
                is_final=False,
                language="hi-IN",
                partials_available=True,
                provider=self.provider_id,
            )
        ]

    async def end_turn(self):
        from app.adapters.protocols import TranscriptResult

        return TranscriptResult(
            text=self._partial_text,
            is_final=True,
            language="hi-IN",
            partials_available=True,
            provider=self.provider_id,
        )

    async def cancel(self) -> None:
        pass


@pytest.mark.asyncio
async def test_mid_stream_tts_takeover_without_total_samples_marks_uncertain_and_drops_tail() -> None:
    """Defect #1 regression: when TTS has not completed and total_samples is omitted,
    do NOT treat partial streamed chunk count as 100% heard."""
    clock = ManualClock(start_monotonic_ms=1000.0)
    tts = _SlowChunkTTS(chunks=20, delay_s=0.05)
    dialogue = ScriptedEMIDialogueAdapter(session_id="sess_midstream_t7")
    orch = CallOrchestrator(
        clock=clock,
        dialogue_adapter=dialogue,
        tts_adapter=tts,
        vad=SileroOrEnergyVAD(force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.submit_text_turn(text="Hi, I am test_user_01", wait_for_audio=False)
    await asyncio.sleep(0.08)  # ~2 of 20 chunks sent; TTS still streaming!
    old_gen = orch.active_playback_generation
    assert old_gen is not None
    assert old_gen not in orch._generation_tts_completed
    partial_sent = orch._generation_total_samples[old_gen]
    assert partial_sent > 0

    dialogue.state.delivered_turns[-1]["text"] = (
        "Thank you for verifying. UNSYNTHESIZED_SECRET_TAIL: Shall I submit complaint XYZ888?"
    )
    orch._generation_reply_text[old_gen] = dialogue.state.delivered_turns[-1]["text"]

    # Browser rendered EVERY sample sent so far (partial_sent), but TTS is NOT complete.
    events = await orch.handle_interruption(
        text="Wait, stop!",
        speech_duration_ms=420,
        rendered_sample_offset=partial_sent,
        total_samples=None,  # omitted!
    )
    takeover = next(e for e in events if e.type == "interruption.takeover")
    trunc = takeover.payload["truncation"]
    assert trunc["truncation_certainty"] == "uncertain"
    assert trunc["clarification_needed"] is True
    assert trunc["heard_text"] == ""
    assert "UNSYNTHESIZED_SECRET_TAIL" in trunc["unheard_tail"]
    # Ensure dialogue history dropped the unverified assistant reply!
    assert not any(
        t["role"] == "assistant" and "UNSYNTHESIZED_SECRET_TAIL" in t["text"]
        for t in dialogue.state.delivered_turns
    )
    await orch.end_session()


@pytest.mark.asyncio
async def test_push_inbound_audio_backchannel_preserves_playback_no_end_turn() -> None:
    """Defect #2A regression: short 'haan' over inbound audio during active playback
    must emit interruption.backchannel and preserve playback without calling end_turn."""
    clock = ManualClock(start_monotonic_ms=1000.0)
    tts = _SlowChunkTTS(chunks=30, delay_s=0.04)
    stt = _StreamingPartialSTT("haan")
    orch = CallOrchestrator(
        clock=clock,
        stt_adapter=stt,
        tts_adapter=tts,
        vad=SileroOrEnergyVAD(onset_smooth_frames=1, hangover_smooth_frames=0, force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.submit_text_turn(text="Check May EMI", wait_for_audio=False)
    await asyncio.sleep(0.03)
    gen_before = orch.active_playback_generation
    assert gen_before is not None

    tone = _make_pcm_tone(duration_ms=20, amplitude=12_000)
    silence = _make_pcm_silence(duration_ms=20)
    turn_ended_before = sum(1 for e in orch.event_bus.history if e.type == "turn.ended")

    # 20 ms speech frame ("haan") + silence crossing 450 ms threshold.
    r1 = await orch.push_inbound_audio(
        AudioFrame(
            direction=AudioDirection.INBOUND,
            sequence=1,
            playback_generation=0,
            sample_offset=0,
            payload=tone,
            flags=AudioFrameFlags.SYNTHETIC,
        )
    )
    assert r1.accepted
    clock.advance_ms(20)
    r2 = await orch.push_inbound_audio(
        AudioFrame(
            direction=AudioDirection.INBOUND,
            sequence=2,
            playback_generation=0,
            sample_offset=320,
            payload=silence,
            flags=AudioFrameFlags.SYNTHETIC,
        )
    )
    clock.advance_ms(500)
    r3 = await orch.push_inbound_audio(
        AudioFrame(
            direction=AudioDirection.INBOUND,
            sequence=3,
            playback_generation=0,
            sample_offset=640,
            payload=silence,
            flags=AudioFrameFlags.SYNTHETIC,
        )
    )
    emitted_types = [e.type for e in (*r1.events, *r2.events, *r3.events)]
    assert "interruption.backchannel" in emitted_types
    assert "interruption.takeover" not in emitted_types
    assert "playback.cancelled" not in emitted_types
    assert orch.active_playback_generation == gen_before
    assert tts.cancelled is False
    assert sum(1 for e in orch.event_bus.history if e.type == "turn.ended") == turn_ended_before
    assert orch.active_turn_id is None
    await orch.end_session()


@pytest.mark.asyncio
async def test_push_inbound_audio_takeover_cancels_immediately_without_duplicate() -> None:
    """Defect #2B regression: takeover cue over inbound audio stops playback immediately
    without waiting for silence, and does not emit duplicate takeovers on the same generation."""
    clock = ManualClock(start_monotonic_ms=1000.0)
    tts = _SlowChunkTTS(chunks=30, delay_s=0.04)
    stt = _StreamingPartialSTT("ruko May EMI")
    orch = CallOrchestrator(
        clock=clock,
        stt_adapter=stt,
        tts_adapter=tts,
        vad=SileroOrEnergyVAD(onset_smooth_frames=1, hangover_smooth_frames=0, force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.submit_text_turn(text="Check June EMI", wait_for_audio=False)
    await asyncio.sleep(0.03)
    old_gen = orch.active_playback_generation
    assert old_gen is not None

    tone = _make_pcm_tone(duration_ms=20, amplitude=12_000)
    r1 = await orch.push_inbound_audio(
        AudioFrame(
            direction=AudioDirection.INBOUND,
            sequence=1,
            playback_generation=0,
            sample_offset=0,
            payload=tone,
            flags=AudioFrameFlags.SYNTHETIC,
        )
    )
    # Stopped immediately on the speech frame itself (before any silence!).
    assert any(e.type == "interruption.takeover" for e in r1.events)
    assert tts.cancelled is True
    assert orch.active_playback_generation is None

    # Follow-up speech frame MUST NOT trigger a second takeover on the same generation.
    clock.advance_ms(20)
    r2 = await orch.push_inbound_audio(
        AudioFrame(
            direction=AudioDirection.INBOUND,
            sequence=2,
            playback_generation=0,
            sample_offset=320,
            payload=tone,
            flags=AudioFrameFlags.SYNTHETIC,
        )
    )
    assert not any(e.type == "interruption.takeover" for e in r2.events)
    takeovers = [e for e in orch.event_bus.history if e.type == "interruption.takeover"]
    assert len(takeovers) == 1
    assert takeovers[0].payload["cancelled_generation"] == old_gen
    await orch.end_session()


@pytest.mark.asyncio
async def test_manual_end_turn_resets_vad_transcript_buffer() -> None:
    """Defect #2C regression: manual end_turn must clear uncommitted VAD transcript state."""
    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(clock=clock, vad=SileroOrEnergyVAD(force_fallback=True))
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.start_turn()
    await orch.evaluate_vad_step(is_speech=True, transcript="LEFTOVER_TURN1", duration_ms=200)
    assert "LEFTOVER_TURN1" in orch.vad_controller.accumulated_transcript

    # Operator manually ends Turn 1 before silence threshold expires.
    await orch.end_turn(text="Actual Turn 1")
    assert orch.vad_controller.accumulated_transcript == ""

    # Turn 2 MUST NOT stitch LEFTOVER_TURN1.
    await orch.start_turn()
    ev = await orch.evaluate_vad_step(is_speech=True, transcript="Fresh Turn 2", duration_ms=200)
    assert ev[0].payload["transcript"] == "Fresh Turn 2"
    assert "LEFTOVER_TURN1" not in ev[0].payload["transcript"]
    await orch.end_session()


@pytest.mark.asyncio
async def test_multilingual_otp_redacted_in_turntaking_and_interruption_events() -> None:
    """Defect #3 regression: Hinglish/Devanagari OTPs must be scrubbed before emitting
    turntaking.decision, interruption.*, and recording InterruptionTrialRecord."""
    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(clock=clock, vad=SileroOrEnergyVAD(force_fallback=True))
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )
    await orch.start_turn()
    ev_vad = await orch.evaluate_vad_step(
        is_speech=True,
        transcript="मेरा ओटीपी 654321 है",
        duration_ms=300,
    )
    assert "654321" not in json.dumps(ev_vad[0].payload, ensure_ascii=False)
    await orch.end_turn(text="done")

    ev_int = await orch.handle_interruption(
        text="Mera otp hai 991122 ruko",
        speech_duration_ms=500,
    )
    for ev in ev_int:
        assert "991122" not in json.dumps(ev.payload, ensure_ascii=False)

    ev_int2 = await orch.handle_interruption(
        text="778899 is my pin wait",
        speech_duration_ms=500,
        expected_label="acknowledgment",
    )
    takeover2 = next(e for e in ev_int2 if e.type == "interruption.takeover")
    assert "778899" not in json.dumps(takeover2.payload, ensure_ascii=False)
    assert takeover2.payload["false_stop"] is True

    summary = orch.get_turntaking_summary()
    serialized_trials = json.dumps(summary["benchmark"]["examples"], ensure_ascii=False)
    for secret in ("654321", "991122", "778899"):
        assert secret not in serialized_trials
    await orch.end_session()


def test_bundled_silero_v6_onnx_detection_and_streaming_silence() -> None:
    """Bundled faster-whisper silero_vad_v6.onnx loads offline and keeps silence non-speech."""
    from app.turntaking import SIGNAL_SOURCE_SILERO, detect_silero_availability

    probe = detect_silero_availability()
    assert probe.available is True
    assert probe.signal_source == SIGNAL_SOURCE_SILERO
    assert probe.unavailable_signals == ()

    vad = SileroOrEnergyVAD(sample_rate_hz=16_000, force_fallback=False)
    assert vad.silero_available is True
    assert vad.signal_source == SIGNAL_SOURCE_SILERO

    silence = _make_pcm_silence(duration_ms=20)
    for _ in range(6):
        res = vad.process_frame(silence)
        assert res.signal_source == SIGNAL_SOURCE_SILERO
        assert res.silero_available is True
        assert res.is_speech is False
        assert 0.0 <= res.speech_probability <= 1.0
    vad.reset()


def test_completeness_holds_open_subordinate_clauses_and_whisper_period_fragments() -> None:
    """Subordinate openers, trailing auxiliaries, and short Whisper partials stay incomplete."""
    for unfinished in (
        "While I'm finishing my sentence",
        "Because my money was deducted",
        "Jab maine app check kiya",
        "First of all my EMI",
        "The thing is",
        "I want to",
        "My May EMI.",
    ):
        res = assess_transcript_completeness(unfinished)
        assert res.is_complete is False, f"Expected incomplete for {unfinished!r}, got {res}"
        assert res.applied_threshold_ms == DEFAULT_UNFINISHED_SILENCE_MS

    # Resolved subordinate clause with main clause should be complete.
    resolved = assess_transcript_completeness(
        "Because my money was deducted, please check my May EMI status."
    )
    assert resolved.is_complete is True
    assert resolved.applied_threshold_ms == DEFAULT_COMPLETE_SILENCE_MS


@pytest.mark.asyncio
async def test_shared_vad_gates_turn_start_on_speech_and_flushes_preroll() -> None:
    """Silent frames in shared_vad must NOT start turns or stream silence to STT;
    speech onset starts one turn and flushes the pre-speech ring buffer."""
    pushed_frames: list[tuple[bytes, int]] = []

    class _RecordingSTT:
        provider_id = "recording-stt"
        supports_partials = False

        async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
            pass

        async def push_audio(self, pcm_bytes: bytes, sample_offset: int):
            pushed_frames.append((pcm_bytes, sample_offset))
            return []

        async def end_turn(self):
            from app.adapters.protocols import TranscriptResult

            return TranscriptResult(text=None, is_final=True, provider=self.provider_id)

        async def cancel(self) -> None:
            pass

    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(
        clock=clock,
        stt_adapter=_RecordingSTT(),
        vad=SileroOrEnergyVAD(onset_smooth_frames=1, hangover_smooth_frames=0, force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad"),
        )
    )

    silence = _make_pcm_silence(duration_ms=20)
    tone = _make_pcm_tone(duration_ms=20, amplitude=12_000)

    # 5 silent frames -> ZERO turn.started, ZERO STT audio pushes.
    for idx in range(5):
        res = await orch.push_inbound_audio(
            AudioFrame(
                direction=AudioDirection.INBOUND,
                sequence=idx + 1,
                playback_generation=0,
                sample_offset=idx * 320,
                payload=silence,
                flags=AudioFrameFlags.SYNTHETIC,
            )
        )
        assert res.accepted is True
        assert res.turn_id is None
        assert res.events == ()
        clock.advance_ms(20)

    assert orch.active_turn_id is None
    assert pushed_frames == []
    assert not any(e.type == "turn.started" for e in orch.event_bus.history)

    # First speech frame starts turn_0001 and flushes all 5 pre-roll frames + current frame (6 total).
    res_speech = await orch.push_inbound_audio(
        AudioFrame(
            direction=AudioDirection.INBOUND,
            sequence=6,
            playback_generation=0,
            sample_offset=5 * 320,
            payload=tone,
            flags=AudioFrameFlags.SYNTHETIC,
        )
    )
    assert res_speech.turn_id == "turn_0001"
    assert any(e.type == "turn.started" for e in res_speech.events)
    assert len(pushed_frames) == 6
    await orch.end_session()


@pytest.mark.asyncio
async def test_shared_vad_empty_transcript_does_not_trigger_llm_or_tts() -> None:
    """Noise/cough turns whose final STT transcript is empty must not trigger dialogue or TTS."""
    llm_calls = 0

    class _CountingDialogue:
        provider_id = "counting-llm"
        supports_tools = False
        external_egress = False

        async def respond(self, context: DialogueTurnContext) -> DialogueReply:
            nonlocal llm_calls
            llm_calls += 1
            return DialogueReply(text="Unexpected reply", language="en-IN", provider=self.provider_id, prompt_version="v1")

    class _EmptySTT:
        provider_id = "empty-stt"
        supports_partials = False

        async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
            pass

        async def push_audio(self, pcm_bytes: bytes, sample_offset: int):
            return []

        async def end_turn(self):
            from app.adapters.protocols import TranscriptResult

            return TranscriptResult(text=None, is_final=True, provider=self.provider_id)

        async def cancel(self) -> None:
            pass

    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(
        clock=clock,
        stt_adapter=_EmptySTT(),
        dialogue_adapter=_CountingDialogue(),
        vad=SileroOrEnergyVAD(onset_smooth_frames=1, hangover_smooth_frames=0, force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad", complete_silence_ms=300, unfinished_silence_ms=500),
        )
    )
    await orch.push_inbound_audio(
        AudioFrame(AudioDirection.INBOUND, 1, 0, 0, _make_pcm_tone(), AudioFrameFlags.SYNTHETIC)
    )
    clock.advance_ms(20)
    await orch.push_inbound_audio(
        AudioFrame(AudioDirection.INBOUND, 2, 0, 320, _make_pcm_silence(), AudioFrameFlags.SYNTHETIC)
    )
    clock.advance_ms(600)
    await orch.push_inbound_audio(
        AudioFrame(AudioDirection.INBOUND, 3, 0, 640, _make_pcm_silence(), AudioFrameFlags.SYNTHETIC)
    )
    assert llm_calls == 0
    assert not any(e.type == "llm.reply_text" for e in orch.event_bus.history)
    await orch.end_session()


@pytest.mark.asyncio
async def test_continuation_stitching_merges_resumed_speech_before_first_audio() -> None:
    """When caller pauses (turn commits, LLM still running) and resumes before first audio,
    cancel speculative LLM and stitch sentence 1 + sentence 2 into one coherent turn."""
    received_inputs: list[str] = []
    first_call_started = asyncio.Event()
    release_first = asyncio.Event()

    class _GatedDialogue:
        provider_id = "gated-llm"
        supports_tools = False
        external_egress = False

        async def respond(self, context: DialogueTurnContext) -> DialogueReply:
            received_inputs.append(context.user_text or "")
            if len(received_inputs) == 1:
                first_call_started.set()
                await release_first.wait()
            return DialogueReply(
                text="Got both parts of your May EMI question.",
                language="en-IN",
                provider=self.provider_id,
                prompt_version="v1",
            )

    class _TwoPartSTT:
        provider_id = "two-part-stt"
        supports_partials = True

        def __init__(self) -> None:
            self._parts = iter(["I paid my May installment", "and it still shows overdue"])
            self._current = ""

        async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
            self._current = next(self._parts)

        async def push_audio(self, pcm_bytes: bytes, sample_offset: int):
            from app.adapters.protocols import TranscriptResult

            return [TranscriptResult(text=self._current, is_final=False, provider=self.provider_id)]

        async def end_turn(self):
            from app.adapters.protocols import TranscriptResult

            return TranscriptResult(text=self._current, is_final=True, provider=self.provider_id)

        async def cancel(self) -> None:
            pass

    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(
        clock=clock,
        stt_adapter=_TwoPartSTT(),
        dialogue_adapter=_GatedDialogue(),
        vad=SileroOrEnergyVAD(onset_smooth_frames=1, hangover_smooth_frames=0, force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad", complete_silence_ms=300, unfinished_silence_ms=600),
        )
    )
    tone = _make_pcm_tone()
    silence = _make_pcm_silence()

    # Sentence 1 commits, launching gated LLM asynchronously.
    await orch.push_inbound_audio(AudioFrame(AudioDirection.INBOUND, 1, 0, 0, tone, AudioFrameFlags.SYNTHETIC))
    clock.advance_ms(20)
    await orch.push_inbound_audio(AudioFrame(AudioDirection.INBOUND, 2, 0, 320, silence, AudioFrameFlags.SYNTHETIC))
    clock.advance_ms(350)
    commit1_task = asyncio.create_task(
        orch.push_inbound_audio(AudioFrame(AudioDirection.INBOUND, 3, 0, 640, silence, AudioFrameFlags.SYNTHETIC))
    )
    await asyncio.wait_for(first_call_started.wait(), timeout=2.0)

    # Caller resumes sentence 2 BEFORE any assistant audio is rendered!
    clock.advance_ms(40)
    res_resume = await orch.push_inbound_audio(
        AudioFrame(AudioDirection.INBOUND, 4, 0, 960, tone, AudioFrameFlags.SYNTHETIC)
    )
    await commit1_task
    assert any(e.type == "turntaking.continuation_merged" for e in res_resume.events)

    # Sentence 2 finishes and commits -> dialogue receives BOTH sentences stitched together!
    clock.advance_ms(20)
    await orch.push_inbound_audio(AudioFrame(AudioDirection.INBOUND, 5, 0, 1280, silence, AudioFrameFlags.SYNTHETIC))
    clock.advance_ms(350)
    await orch.push_inbound_audio(AudioFrame(AudioDirection.INBOUND, 6, 0, 1600, silence, AudioFrameFlags.SYNTHETIC))

    assert received_inputs[-1] == "I paid my May installment and it still shows overdue"
    await orch.end_session()
