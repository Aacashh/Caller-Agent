"""Tests for Ticket #8: mid-lookup June -> May correction, 2s slow update, and stale-result discard."""

from __future__ import annotations

import asyncio
import json
import socket
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.dialogue.emi_domain import validate_reply_policy
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.protocols import DialogueReply, DialogueTurnContext
from app.adapters.stt.fixture_stt import FixtureClip, generate_synthetic_clip_pcm
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter
from app.clock import ManualClock, SystemClock
from app.config import Settings
from app.contracts.audio_frame import AudioDirection, AudioFrame, AudioFrameFlags
from app.contracts.events import SessionStartRequest
from app.contracts.session import AudioFormatRequest, ProviderSelection
from app.fixtures.emi_cases import FIXTURE_ID_DEFAULT, FIXTURE_ID_LOST_ACK
from app.fixtures.june_to_may_demo import run_june_to_may_voice_demo
from app.fixtures.voice_call_driver import MultiTurnFixtureSaarasV4STTAdapter
from app.main import create_app
from app.observability.event_bus import EventBus
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore
from app.orchestrator.lookup_coordinator import (
    LookupCoordinator,
    LookupSettings,
    build_contextual_update_text,
    should_intercept_lookup_month,
)
from app.orchestrator.presets import PRESET_IN_FIXTURE_OFFLINE
from app.orchestrator.session_manager import CallOrchestrator

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


class _UnsafeAdviceDialogueAdapter:
    """Stub dialogue adapter attempting prohibited duplicate-payment and refund promises."""

    provider_id = "unsafe-stub"
    supports_tools = False
    external_egress = False

    async def respond(self, context: DialogueTurnContext) -> DialogueReply:
        _ = context
        return DialogueReply(
            text="Please pay again now. A refund is guaranteed within 2 days.",
            language="en-IN",
            provider=self.provider_id,
            prompt_version="stub-v1",
            active_month="2026-05",
        )


def test_should_intercept_lookup_month_respects_corrections_and_guards() -> None:
    # Verified month requests and corrections (including Hinglish "nahi") are intercepted.
    assert (
        should_intercept_lookup_month(
            "Check my June EMI record.",
            verification_status="verified",
        )
        == "2026-06"
    )
    assert (
        should_intercept_lookup_month(
            "Nahi, May wali EMI, June nahi.",
            verification_status="verified",
            consent_status="not_asked",
        )
        == "2026-05"
    )
    assert (
        should_intercept_lookup_month(
            "मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।",
            verification_status="verified",
        )
        == "2026-05"
    )
    # Unverified, OTP, out-of-scope, complaint creation, and retries stay out of lookup interception.
    assert (
        should_intercept_lookup_month("Check June EMI", verification_status="unverified") is None
    )
    assert (
        should_intercept_lookup_month(
            "My OTP is 482910 check June EMI", verification_status="verified"
        )
        is None
    )
    assert (
        should_intercept_lookup_month(
            "How do I apply for a new loan in May?", verification_status="verified"
        )
        is None
    )
    assert (
        should_intercept_lookup_month(
            "Yes, please file the May complaint.",
            verification_status="verified",
            consent_status="pending",
        )
        is None
    )
    assert (
        should_intercept_lookup_month(
            "Retry my May complaint status.",
            verification_status="verified",
            consent_status="granted",
            pending_action_id="act_123_202605_01",
        )
        is None
    )


def test_lookup_coordinator_generation_and_single_update_invariants() -> None:
    coord = LookupCoordinator(settings=LookupSettings(lookup_delay_ms=4000, slow_update_ms=2000))
    r1, sup1 = coord.begin_lookup(
        month="2026-06",
        turn_id="turn_0002",
        parent_event_id="evt_2",
        user_text="June EMI",
        language="en-IN",
        now_ms=0.0,
        is_manual_clock=True,
    )
    assert r1.lookup_generation == 1
    assert sup1 is None
    assert coord.active_generation == 1
    assert coord.active_month == "2026-06"

    # Before 2s: no update.
    assert coord.evaluate_due_update(lookup_generation=1, now_ms=1999.0, caller_speaking=False) is None
    # At 2s: single update fires once.
    first_update = coord.evaluate_due_update(
        lookup_generation=1, now_ms=2000.0, caller_speaking=False
    )
    assert first_update is not None
    assert first_update[0] == "send"
    assert "June" in first_update[2]
    # Repeated poll never emits duplicate filler.
    assert coord.evaluate_due_update(lookup_generation=1, now_ms=3000.0, caller_speaking=False) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arrival_order",
    ["before_active_completed", "after_active_completed"],
)
async def test_june_to_may_voice_demo_both_arrival_orders_and_idempotent_complaint(
    monkeypatch: pytest.MonkeyPatch,
    arrival_order: str,
) -> None:
    store = SQLiteEventStore(":memory:")
    try:
        # Scope socket blocking to driver execution so Windows asyncio teardown self-pipe stays intact.
        with monkeypatch.context() as mp:
            def _deny(*_args: Any, **_kwargs: Any) -> Any:
                raise AssertionError("External network access forbidden in Ticket #8 fixture tests.")

            mp.setattr(socket, "create_connection", _deny)
            mp.setattr(socket.socket, "connect", _deny)
            result = await run_june_to_may_voice_demo(
                arrival_order=arrival_order,  # type: ignore[arg-type]
                lookup_delay_ms=4000,
                slow_update_ms=2000,
                interrupt_at_ms=800.0,
                sqlite_store=store,
            )

        # 1. Pre-2s update suppression: June update NEVER sent/synthesized!
        update_sent = [ev for ev in result.events if ev.type == "lookup.update_sent"]
        assert update_sent == []
        update_suppressed = [ev for ev in result.events if ev.type == "lookup.update_suppressed"]
        assert any(
            ev.payload.get("lookup_generation") == 1
            and ev.payload.get("month") == "2026-06"
            and ev.payload.get("reason") == "superseded_before_update"
            for ev in update_suppressed
        )

        # 2. Ordered lifecycle events present for June superseded, May started/completed, stale June discarded.
        superseded = [ev for ev in result.events if ev.type == "lookup.superseded"]
        assert len(superseded) == 1
        assert superseded[0].payload["superseded_generation"] == 1
        assert superseded[0].payload["superseded_month"] == "2026-06"
        assert superseded[0].payload["new_generation"] == 2
        assert superseded[0].payload["new_month"] == "2026-05"

        stale = [ev for ev in result.events if ev.type == "lookup.stale_result_discarded"]
        assert len(stale) == 1
        assert stale[0].payload["lookup_generation"] == 1
        assert stale[0].payload["month"] == "2026-06"
        assert stale[0].payload["active_generation"] == 2
        assert stale[0].payload["active_month"] == "2026-05"
        assert stale[0].payload["arrival_order"] == arrival_order
        assert stale[0].payload["discarded_before_dialogue_state"] is True

        completed = [ev for ev in result.events if ev.type == "lookup.completed"]
        assert len(completed) == 1
        assert completed[0].payload["lookup_generation"] == 2
        assert completed[0].payload["month"] == "2026-05"

        # 3. Verify relative ordering matches the chosen arrival order.
        stale_seq = stale[0].sequence
        comp_seq = completed[0].sequence
        if arrival_order == "before_active_completed":
            assert stale_seq < comp_seq
        else:
            assert stale_seq > comp_seq

        # 4. Zero stale June overdue leakage in dialogue state, tool outcomes, replies, or TTS!
        # Superseded month metadata stays aligned in both LookupCoordinator and DialogueState.
        assert result.active_month == "2026-05"
        assert result.looked_up_months == ("2026-05",)
        assert "2026-06" in result.superseded_months
        assert "2026-06" in result.lookup_summary["superseded_months"]
        for turn in result.delivered_turns:
            if turn["role"] == "assistant":
                assert "june 2026" not in turn["text"].lower()
                assert "no debit reported" not in turn["text"].lower()
                assert "koi debit reported nahi" not in turn["text"].lower()
        for spoken in result.spoken_texts:
            assert "june 2026" not in spoken.lower()
            assert "no debit reported" not in spoken.lower()
            assert "checking your june" not in spoken.lower()
            assert validate_reply_policy(spoken, confirmed_reference=result.confirmed_demo_reference) == []
        for ev in result.events:
            if ev.type == "tool.outcome" and ev.payload.get("tool_name") == "lookup_emi_record":
                assert ev.payload.get("active_month") == "2026-05"
            if ev.type == "tool.outcome" and ev.payload.get("tool_name") == "reconcile_or_create_complaint":
                assert ev.payload.get("active_month") == "2026-05"
                assert ev.payload["arguments"]["month"] == "2026-05"

        # 5. Double confirmation under simulated lost_ack -> exactly ONE complaint & stable ref!
        assert result.complaint_count == 1
        assert result.complaint_write_count == 1
        assert result.confirmed_demo_reference == "DEMO-EMI-202605-001"
        assert any("DEMO-EMI-202605-001" in s for s in result.spoken_texts)

        # Turn 4 (lost_ack pending) must NOT surface demo reference prematurely!
        t4_replies = [
            ev for ev in result.events if ev.type == "llm.reply_text" and ev.turn_id == "turn_0004"
        ]
        assert len(t4_replies) == 1
        assert "DEMO-EMI-202605-001" not in t4_replies[0].payload["spoken_text"]
        assert t4_replies[0].payload["confirmed_demo_reference"] is None

        # 6. SQLite + Phoenix trace correlation persisted cleanly for lookup.* events.
        persisted = store.get_session_detail(result.session_id)
        assert persisted is not None
        persisted_types = [e["type"] for e in persisted["events"]]
        assert "lookup.started" in persisted_types
        assert "lookup.update_suppressed" in persisted_types
        assert "lookup.superseded" in persisted_types
        assert "lookup.stale_result_discarded" in persisted_types
        assert "lookup.completed" in persisted_types
        for ev in result.events:
            if ev.type.startswith("lookup."):
                assert ev.trace_id is not None
                assert ev.span_id is not None
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language_code", "expected_snippet"),
    [
        ("en-IN", "Checking your June EMI record, one moment."),
        ("hi-IN", "मैं आपका जून का EMI रिकॉर्ड देख रहा हूँ, एक पल रुकिए।"),
        ("hi-Latn", "Main aapka June EMI record check kar raha hoon, ek second."),
    ],
)
async def test_slow_lookup_4s_speaks_exact_one_update_at_2s_across_languages(
    language_code: str,
    expected_snippet: str,
) -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    bus = EventBus()
    dialogue = ScriptedEMIDialogueAdapter(session_id="sess_slow", fixture_id=FIXTURE_ID_DEFAULT)
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=clock,
        event_bus=bus,
        dialogue_adapter=dialogue,
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=100),
        session_id_factory=lambda: "sess_slow",
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(
                llm="scripted-emi-local",
                turn_mode="shared_vad",
                lookup_delay_ms=4000,
                slow_update_ms=2000,
            ),
        )
    )
    await orch.submit_text_turn(text="synth-aarav-01 kavach pass", wait_for_audio=True)

    query_by_lang = {
        "en-IN": "Check my June EMI record.",
        "hi-IN": "मेरा जून का EMI रिकॉर्ड देखिए।",
        "hi-Latn": "Mera June EMI record check karo.",
    }
    await orch.submit_text_turn(text=query_by_lang[language_code], wait_for_audio=False)

    # Mic remains open while lookup is pending.
    assert orch.lookup_coordinator.has_active_lookup is True
    assert orch.active_turn_id is None

    # Before 2 s: no update.
    clock.advance_ms(1999.0)
    await orch.poll_lookups(wait_for_audio=True)
    assert [e for e in bus.history if e.type == "lookup.update_sent"] == []

    # At 2 s: exactly ONE language-appropriate update.
    clock.advance_ms(1.0)
    await orch.poll_lookups(wait_for_audio=True)
    updates = [e for e in bus.history if e.type == "lookup.update_sent"]
    assert len(updates) == 1
    assert updates[0].payload["text"] == expected_snippet
    assert updates[0].payload["text"] == build_contextual_update_text("2026-06", language_code)

    # Repeated polls between 2s and 4s NEVER emit repeated filler.
    for delta in (500.0, 500.0, 500.0, 499.0):
        clock.advance_ms(delta)
        await orch.poll_lookups(wait_for_audio=True)
    assert len([e for e in bus.history if e.type == "lookup.update_sent"]) == 1

    # At 4 s: lookup completes and speaks substantive reply (update never polluted dialogue history).
    clock.advance_ms(1.0)
    await orch.poll_lookups(wait_for_audio=True)
    assert len([e for e in bus.history if e.type == "lookup.completed"]) == 1
    for turn in dialogue.state.delivered_turns:
        assert expected_snippet not in turn["text"]

    await orch.end_session()


@pytest.mark.asyncio
async def test_correction_during_2s_update_stops_obsolete_playback_and_discards_late_june() -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    bus = EventBus()
    dialogue = ScriptedEMIDialogueAdapter(session_id="sess_mid_upd", fixture_id=FIXTURE_ID_LOST_ACK)
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=clock,
        event_bus=bus,
        dialogue_adapter=dialogue,
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=200),
        session_id_factory=lambda: "sess_mid_upd",
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(
                llm="scripted-emi-local",
                turn_mode="shared_vad",
                lookup_delay_ms=4000,
                slow_update_ms=2000,
            ),
        )
    )
    await orch.submit_text_turn(text="synth-aarav-01 kavach pass", wait_for_audio=True)
    prior_turns_snapshot = list(dialogue.state.delivered_turns)

    await orch.submit_text_turn(text="Check my June EMI record.", wait_for_audio=False)
    # Trigger June's 2 s contextual update (leaves playback active).
    clock.advance_ms(2000.0)
    await orch.poll_lookups(wait_for_audio=False)
    update_events = [e for e in bus.history if e.type == "lookup.update_sent"]
    assert len(update_events) == 1
    update_pb_gen = int(update_events[0].payload["playback_generation"])

    # Caller interrupts 100ms into the 2s update playback with a correction to May.
    clock.advance_ms(100.0)
    barge_events = await orch.handle_interruption(
        text="Nahi, May wali EMI, June nahi.",
        speech_duration_ms=520.0,
        onset_ms=clock.monotonic_ms() - 1000.0,
    )
    assert any(e.type == "playback.cancelled" and e.playback_generation == update_pb_gen for e in barge_events)
    assert any(e.type == "interruption.takeover" for e in barge_events)
    # Cancelling the transient contextual update MUST NOT truncate prior real assistant replies!
    assert dialogue.state.delivered_turns == prior_turns_snapshot

    # Submit May correction turn -> supersedes June & starts May.
    await orch.submit_text_turn(text="Nahi, May wali EMI, June nahi.", wait_for_audio=False)
    assert orch.active_month == "2026-05"
    assert orch.lookup_coordinator.get_lookup(1).update_status == "stopped"  # type: ignore[union-attr]

    # Complete May, then deliver late June -> June discarded cleanly.
    await orch.deliver_lookup_result(lookup_generation=2, month="2026-05", wait_for_audio=True)
    await orch.deliver_lookup_result(lookup_generation=1, month="2026-06", wait_for_audio=True)

    discarded = [e for e in bus.history if e.type == "lookup.stale_result_discarded"]
    assert len(discarded) == 1
    assert discarded[0].payload["arrival_order"] == "after_active_completed"
    assert dialogue.state.looked_up_months == ["2026-05"]
    await orch.end_session()


@pytest.mark.asyncio
async def test_slow_update_suppressed_when_caller_is_speaking_at_2s_threshold() -> None:
    clock = ManualClock(start_monotonic_ms=1000.0)
    bus = EventBus()
    clip = FixtureClip(
        fixture_id="t8-barge",
        code="EN",
        label="Barge-in clip",
        language_code="en-IN",
        script="latin",
        expected_meaning="Caller starts speaking before 2s update.",
        partial_texts=("Actually...",),
        final_text="Actually, I meant May not June.",
        duration_ms=100,
        frequency_hz=300.0,
    )
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=clock,
        event_bus=bus,
        stt_adapter=MultiTurnFixtureSaarasV4STTAdapter([clip], clock=clock),
        dialogue_adapter=ScriptedEMIDialogueAdapter(session_id="sess_quiet"),
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=100),
        session_id_factory=lambda: "sess_quiet",
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(
                llm="scripted-emi-local",
                turn_mode="shared_vad",
                lookup_delay_ms=4000,
                slow_update_ms=2000,
            ),
        )
    )
    await orch.submit_text_turn(text="synth-aarav-01 kavach pass", wait_for_audio=True)
    await orch.submit_text_turn(text="Check my June EMI record.", wait_for_audio=False)

    # Caller opens mic and begins speaking at 1800ms (before 2s threshold).
    clock.advance_ms(1800.0)
    await orch.start_turn(turn_id="turn_barge")
    pcm = generate_synthetic_clip_pcm(clip, 16_000)
    frame = AudioFrame(
        direction=AudioDirection.INBOUND,
        sequence=1,
        playback_generation=0,
        sample_offset=0,
        payload=pcm[:640],
        flags=AudioFrameFlags.SYNTHETIC,
    )
    await orch.push_inbound_audio(frame)

    # Cross 2000ms while caller is talking -> update MUST be suppressed!
    clock.advance_ms(200.0)
    await orch.poll_lookups(wait_for_audio=True)
    assert [e for e in bus.history if e.type == "lookup.update_sent"] == []
    suppressed = [e for e in bus.history if e.type == "lookup.update_suppressed"]
    assert any(e.payload.get("reason") == "caller_speaking" for e in suppressed)
    await orch.end_session()


@pytest.mark.asyncio
async def test_reply_policy_gate_replaces_duplicate_payment_or_refund_promises() -> None:
    bus = EventBus()
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=ManualClock(start_monotonic_ms=1000.0),
        event_bus=bus,
        dialogue_adapter=_UnsafeAdviceDialogueAdapter(),
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=80),
        session_id_factory=lambda: "sess_policy",
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(llm="unsafe-stub", turn_mode="manual_test"),
        )
    )
    await orch.submit_text_turn(text="What should I do about my May debit?", wait_for_audio=True)
    policy_blocks = [
        e for e in bus.history if e.type == "tool.outcome" and e.source == "policy"
    ]
    assert len(policy_blocks) == 1
    assert policy_blocks[0].payload["guardrail_blocked"] is True
    replies = [e for e in bus.history if e.type == "llm.reply_text"]
    assert len(replies) == 1
    spoken = replies[0].payload["spoken_text"]
    assert validate_reply_policy(spoken, confirmed_reference=None) == []
    assert "pay again now" not in spoken.lower()
    await orch.end_session()


@pytest.mark.asyncio
async def test_multilingual_otps_redacted_across_lookup_events_and_sqlite() -> None:
    store = SQLiteEventStore(":memory:")
    try:
        bus = EventBus()
        bus.subscribe(SQLiteEventSink(store))
        clock = ManualClock(start_monotonic_ms=1000.0)
        orch = CallOrchestrator(
            settings=Settings(chunk_pacing_ms=0, trace_ids_enabled=True),
            clock=clock,
            event_bus=bus,
            dialogue_adapter=ScriptedEMIDialogueAdapter(session_id="sess_redact"),
            tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=80),
            session_id_factory=lambda: "sess_redact",
        )
        await orch.start_session(
            SessionStartRequest(
                type="session.start",
                mode="fixture",
                providers=ProviderSelection(
                    llm="scripted-emi-local",
                    turn_mode="shared_vad",
                    lookup_delay_ms=4000,
                    slow_update_ms=2000,
                ),
            )
        )
        await orch.submit_text_turn(text="My OTP is 482910 for June EMI", wait_for_audio=True)
        await orch.submit_text_turn(text="मेरा ओटीपी 654321 है", wait_for_audio=True)
        await orch.submit_text_turn(text="Mera otp hai 991122", wait_for_audio=True)
        await orch.end_session()

        serialized_events = json.dumps([e.model_dump() for e in bus.history])
        serialized_summary = json.dumps(orch.get_lookup_summary())
        persisted = json.dumps(store.get_session_detail("sess_redact"))
        for secret in ("482910", "654321", "991122"):
            assert secret not in serialized_events
            assert secret not in serialized_summary
            assert secret not in persisted
    finally:
        store.close()


def test_ws_lookup_config_control_message_and_session_start_fields() -> None:
    app = create_app(
        settings=Settings(
            chunk_pacing_ms=0,
            observability_db_path=None,
            phoenix_export_enabled=False,
        )
    )
    client = TestClient(app)
    with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
        ws.send_text(
            json.dumps(
                {
                    "type": "session.start",
                    "request_id": "s1",
                    "mode": "fixture",
                    "recording_consent": False,
                    "providers": {
                        "preset_id": PRESET_IN_FIXTURE_OFFLINE,
                        "simulation_acknowledged": True,
                        "turn_mode": "shared_vad",
                        "lookup_delay_ms": 4000,
                        "slow_update_ms": 2000,
                    },
                }
            )
        )
        started = json.loads(ws.receive_text())
        assert started["type"] == "session.started"
        assert started["payload"]["lookup"]["lookup_delay_ms"] == 4000
        assert started["payload"]["lookup"]["slow_update_ms"] == 2000

        ws.send_text(
            json.dumps(
                {
                    "type": "lookup.config",
                    "request_id": "lc1",
                    "lookup_delay_ms": 5000,
                    "slow_update_ms": 1800,
                }
            )
        )
        updated = json.loads(ws.receive_text())
        assert updated["type"] == "lookup.config_updated"
        assert updated["config_generation"] == 2
        assert updated["payload"]["lookup"]["lookup_delay_ms"] == 5000
        assert updated["payload"]["lookup"]["slow_update_ms"] == 1800

        ws.send_text(json.dumps({"type": "session.end", "reason": "test_done"}))
        ended = json.loads(ws.receive_text())
        assert ended["type"] == "session.ended"
        assert ended["payload"]["lookup"]["lookup_delay_ms"] == 5000


@pytest.mark.asyncio
async def test_live_system_clock_timers_emit_update_and_completion_without_polling() -> None:
    bus = EventBus()
    dialogue = ScriptedEMIDialogueAdapter(session_id="sess_live_timer", fixture_id=FIXTURE_ID_DEFAULT)
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=SystemClock(),
        event_bus=bus,
        dialogue_adapter=dialogue,
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=40),
        session_id_factory=lambda: "sess_live_timer",
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(
                llm="scripted-emi-local",
                turn_mode="shared_vad",
                lookup_delay_ms=250,
                slow_update_ms=100,
            ),
        )
    )
    await orch.submit_text_turn(text="synth-aarav-01 kavach pass", wait_for_audio=True)
    await orch.submit_text_turn(text="Check my June EMI record.", wait_for_audio=False)

    # Wait on real asyncio timers without calling poll_lookups().
    deadline = asyncio.get_running_loop().time() + 2.0
    while asyncio.get_running_loop().time() < deadline:
        if any(e.type == "lookup.completed" for e in bus.history):
            break
        await asyncio.sleep(0.02)
    await orch.await_active_audio()

    updates = [e for e in bus.history if e.type == "lookup.update_sent"]
    completions = [e for e in bus.history if e.type == "lookup.completed"]
    assert len(updates) == 1
    assert len(completions) == 1
    assert updates[0].sequence < completions[0].sequence
    assert "June" in updates[0].payload["text"]
    assert completions[0].payload["month"] == "2026-06"
    await orch.end_session()
