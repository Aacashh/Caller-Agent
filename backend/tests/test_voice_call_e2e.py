"""End-to-end Ticket #6 tests: India voice presets, verified May EMI call, safety, and metrics."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.protocols import DialogueReply, DialogueTurnContext
from app.adapters.stt.fixture_stt import FixtureClip, generate_synthetic_clip_pcm
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter
from app.clock import ManualClock
from app.config import ProviderAvailability, Settings
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    decode_audio_frame,
    encode_audio_frame,
)
from app.contracts.events import PlaybackAckRequest, SessionStartRequest
from app.contracts.session import AudioFormatRequest, ProviderSelection
from app.fixtures.voice_call_driver import (
    MultiTurnFixtureSaarasV4STTAdapter,
    run_refused_verification_voice_call,
    run_stage_failure_voice_call,
    run_verified_may_emi_voice_call,
)
from app.main import create_app
from app.observability.event_bus import EventBus
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore
from app.orchestrator.presets import (
    PRESET_IN_FIXTURE_OFFLINE,
    PRESET_IN_SARVAM_LIVE,
    WarmthTracker,
    extract_speakable_text,
)
from app.orchestrator.session_manager import CallOrchestrator, UnsupportedSettingError

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


def _forbid_network(*args: Any, **kwargs: Any) -> None:
    raise AssertionError(f"Unexpected external network attempt: {args} {kwargs}")


@pytest.mark.asyncio
async def test_verified_may_emi_voice_call_offline_correlation_warmth_and_once_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_KEY", raising=False)
    tracker = WarmthTracker()

    with monkeypatch.context() as mp:
        mp.setattr(socket, "create_connection", _forbid_network)
        mp.setattr(socket.socket, "connect", _forbid_network)
        cold_run = await run_verified_may_emi_voice_call(
            clock=ManualClock(start_monotonic_ms=1000.0),
            warmth_tracker=tracker,
            session_id="sess_voice_cold",
            replay_duplicate_last_turn=True,
            ack_delay_ms=25.0,
        )
        warm_run = await run_verified_may_emi_voice_call(
            clock=ManualClock(start_monotonic_ms=5000.0),
            warmth_tracker=tracker,
            session_id="sess_voice_warm",
            replay_duplicate_last_turn=False,
            ack_delay_ms=18.0,
        )

    # Cold run #1 -> warm run #2; inside cold run, turn 1 is cold and turns 2..4 are warm.
    assert cold_run.preset_id == PRESET_IN_FIXTURE_OFFLINE
    assert cold_run.run_kind == "fixture"
    assert cold_run.run_warmth == "cold"
    assert warm_run.run_warmth == "warm"

    assert cold_run.confirmed_demo_reference == "DEMO-EMI-202605-001"
    assert cold_run.active_month == "2026-05"
    assert cold_run.turns_consumed == 4
    assert cold_run.duplicate_turns_ignored == 2
    assert len(cold_run.outbound_frames) > 0

    # Spoken text and displayed tool result match DEMO-EMI-202605-001 exactly once.
    tool_complaints = [
        e
        for e in cold_run.events
        if e.type == "tool.outcome"
        and e.payload.get("tool_name") == "reconcile_or_create_complaint"
        and e.payload.get("status") == "confirmed"
    ]
    assert len(tool_complaints) == 1
    assert tool_complaints[0].payload["write_performed"] is True
    assert tool_complaints[0].payload["confirmed_demo_reference"] == "DEMO-EMI-202605-001"
    assert "DEMO-EMI-202605-001" in cold_run.spoken_texts[-1]

    # Once-only consumption: exactly 4 llm.reply_text and 4 tts.requested despite 2 duplicate end_turns.
    replies = [e for e in cold_run.events if e.type == "llm.reply_text"]
    tts_reqs = [e for e in cold_run.events if e.type == "tts.requested"]
    stt_finals = [e for e in cold_run.events if e.type == "stt.final"]
    pb_starts = [e for e in cold_run.events if e.type == "playback.started"]
    assert len(stt_finals) == 4
    assert len(replies) == 4
    assert len(tts_reqs) == 4
    assert len(pb_starts) == 4
    assert [r.payload["run_warmth"] for r in replies] == ["cold", "warm", "warm", "warm"]
    assert all(r.payload["turn_consumption_count"] == 1 for r in replies)

    # active_month switches June -> May on turn 3 and stays preserved as 2026-05 on turn 4.
    assert [r.payload["active_month"] for r in replies] == [
        "2026-06",
        "2026-06",
        "2026-05",
        "2026-05",
    ]

    # All events share ordered sequences, monotonic offsets, and matching turn correlation.
    assert [e.sequence for e in cold_run.events] == list(range(1, len(cold_run.events) + 1))
    offsets = [e.monotonic_offset_ms for e in cold_run.events]
    assert offsets == sorted(offsets)

    events_by_id = {e.event_id: e for e in cold_run.events}
    turn4_events = [e for e in cold_run.events if e.turn_id == "turn_0004"]
    t4_by_type = {e.type: e for e in turn4_events}
    assert t4_by_type["llm.reply_text"].parent_event_id == t4_by_type["stt.final"].event_id
    assert t4_by_type["tts.requested"].parent_event_id == t4_by_type["llm.reply_text"].event_id
    assert t4_by_type["playback.started"].parent_event_id == t4_by_type["tts.audio_started"].event_id
    assert t4_by_type["playback.completed"].parent_event_id == t4_by_type["tts.audio_started"].event_id
    assert t4_by_type["playback.started"].turn_id == "turn_0004"
    assert events_by_id[t4_by_type["playback.started"].parent_event_id].type == "tts.audio_started"

    # Per-stage usage and speech_end_to_first_rendered_audio_ms recorded cleanly.
    assert cold_run.stage_usage["stt_billable_ms"] == 920.0  # 240+240+240+200
    assert cold_run.stage_usage["tts_char_count"] == sum(len(s) for s in cold_run.spoken_texts)
    assert cold_run.stage_usage["llm_usage"]["usage_source"] == "unavailable_offline_fixture"
    assert len(cold_run.speech_end_to_first_rendered_ms) == 4
    assert all(val == 25.0 for val in cold_run.speech_end_to_first_rendered_ms)
    assert all(val == 18.0 for val in warm_run.speech_end_to_first_rendered_ms)

    # Confirm Ticket #5 SQLite sink persists the correlated voice timeline with zero errors.
    store = SQLiteEventStore(tmp_path / "voice_trace.sqlite3")
    sink = SQLiteEventSink(store)
    for ev in cold_run.events:
        await sink.handle_event(ev)
    detail = store.get_session_detail("sess_voice_cold")
    assert detail is not None
    assert len(detail["turns"]) == 4
    t4_wf = store.get_turn_waterfall("sess_voice_cold", "turn_0004")
    assert t4_wf is not None
    assert t4_wf["first_rendered_offset_ms"] is not None
    store.close()


@pytest.mark.asyncio
async def test_refused_verification_and_fake_otp_produce_zero_account_disclosure() -> None:
    res = await run_refused_verification_voice_call()
    assert res.confirmed_demo_reference is None
    joined_spoken = " ".join(res.spoken_texts)
    assert "4,500" not in joined_spoken
    assert "4500" not in joined_spoken
    assert "SIM-LOAN-402" not in joined_spoken
    assert "DEMO-EMI-" not in joined_spoken
    assert not any(
        e.type == "tool.outcome"
        and e.payload.get("tool_name") == "lookup_emi_record"
        and e.payload.get("status") == "ok"
        for e in res.events
    )

    # Fake OTP volunteered mid-voice-call must be scrubbed and disclose zero account info.
    otp_clips = [
        FixtureClip(
            fixture_id="voice-otp-t1",
            code="EN",
            label="Turn 1 — Volunteer fake OTP",
            language_code="en-IN",
            script="latin",
            expected_meaning="Caller volunteers a fake OTP.",
            partial_texts=("My OTP is...",),
            final_text="My OTP is 482913, please check my May EMI balance.",
            duration_ms=200,
        )
    ]
    otp_res = await run_refused_verification_voice_call(
        session_id="sess_voice_otp", clips=otp_clips
    )
    serialized = json.dumps([e.model_dump() for e in otp_res.events])
    assert "482913" not in serialized
    assert "4,500" not in " ".join(otp_res.spoken_texts)
    assert "SIM-LOAN-402" not in " ".join(otp_res.spoken_texts)
    assert any(
        e.type == "tool.outcome" and e.payload.get("guardrail_blocked") is True
        for e in otp_res.events
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_stage", ["stt", "llm", "tts"])
async def test_failed_stage_emits_visible_error_no_fabricated_reply_and_clean_hangup(
    failing_stage: str,
) -> None:
    res = await run_stage_failure_voice_call(failing_stage)  # type: ignore[arg-type]
    errors = [e for e in res.events if e.type == "error" and e.source == failing_stage]
    assert len(errors) == 1
    assert errors[0].payload["recoverable"] is True
    assert res.events[-1].type == "session.ended"
    assert res.events[-1].payload["last_stage_error"]["stage"] == failing_stage

    if failing_stage in {"stt", "llm"}:
        # Zero fabricated dialogue reply or TTS playback when STT or LLM fails.
        assert not any(e.type == "llm.reply_text" for e in res.events)
        assert not any(e.type == "tts.requested" for e in res.events)
        assert len(res.outbound_frames) == 0
    else:
        # Zero outbound audio frames fabricated when TTS fails before audio.
        assert not any(e.type == "tts.audio_started" for e in res.events)
        assert len(res.outbound_frames) == 0


def test_speakable_text_sanitizer_strips_internal_markup_json_and_tool_names() -> None:
    dirty = (
        "<think>Check ledger 2026-05</think> "
        "[TOOL: lookup_emi_record] "
        "Calling reconcile_or_create_complaint "
        '{"month": "2026-05", "status": "confirmed"} '
        "**Confirmed!** Your reference is DEMO-EMI-202605-001. active_month=2026-05"
    )
    spoken, stripped = extract_speakable_text(dirty)
    assert "<think>" not in spoken
    assert "lookup_emi_record" not in spoken
    assert "reconcile_or_create_complaint" not in spoken
    assert "active_month=" not in spoken
    assert "{" not in spoken
    assert "**" not in spoken
    assert "DEMO-EMI-202605-001" in spoken
    assert "internal_markup" in stripped
    assert "internal_annotation" in stripped
    assert "json_payload" in stripped
    assert "tool_name" in stripped

    # Pure markup/JSON leaves zero speakable text.
    empty_spoken, empty_reasons = extract_speakable_text('```json\n{"tool": "noop"}\n```')
    assert empty_spoken == ""
    assert "code_block" in empty_reasons


@pytest.mark.asyncio
async def test_orchestrator_sanitizes_before_tts_and_rejects_empty_speakable_output() -> None:
    class _DirtyDialogue:
        provider_id = "scripted-emi-local"
        supports_tools = True
        external_egress = False

        async def respond(self, context: DialogueTurnContext) -> DialogueReply:
            _ = context
            return DialogueReply(
                text='<think>secret</think> [STATE: ok] Your May ref is **DEMO-EMI-202605-001** {"x":1}.',
                language="en-IN",
                provider=self.provider_id,
                active_month="2026-05",
                metadata={
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 30,
                        "total_tokens": 150,
                    }
                },
            )

    class _OnlyJsonDialogue:
        provider_id = "scripted-emi-local"
        supports_tools = True
        external_egress = False

        async def respond(self, context: DialogueTurnContext) -> DialogueReply:
            _ = context
            return DialogueReply(text='{"tool_call": "lookup_emi_record"}', provider=self.provider_id)

    bus = EventBus()
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=ManualClock(),
        event_bus=bus,
        stt_adapter=MultiTurnFixtureSaarasV4STTAdapter(
            [
                FixtureClip(
                    fixture_id="c1",
                    code="EN",
                    label="c1",
                    language_code="en-IN",
                    script="latin",
                    expected_meaning="c1",
                    partial_texts=(),
                    final_text="Confirm my May complaint.",
                    duration_ms=100,
                )
            ]
        ),
        dialogue_adapter=_DirtyDialogue(),
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=60),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(
                preset_id=PRESET_IN_FIXTURE_OFFLINE,
                simulation_acknowledged=True,
            ),
        )
    )
    await orch.submit_text_turn(text="Confirm my May complaint.", wait_for_audio=True)
    tts_req = next(e for e in bus.history if e.type == "tts.requested")
    assert tts_req.payload["spoken_text"] == "Your May ref is DEMO-EMI-202605-001."
    assert tts_req.payload["tts_sanitized"] is True
    assert tts_req.payload["llm_usage"]["total"] == 150
    ended = await orch.end_session()
    assert ended.payload["stage_usage"]["llm_usage"]["total"] == 150
    assert ended.payload["stage_usage"]["llm_usage"]["usage_source"] == "provider_reported"

    # Empty speakable output stops before TTS with recoverable error.
    bus2 = EventBus()
    orch2 = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=ManualClock(),
        event_bus=bus2,
        dialogue_adapter=_OnlyJsonDialogue(),
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=60),
    )
    await orch2.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(simulation_acknowledged=True),
        )
    )
    await orch2.submit_text_turn(text="hello", wait_for_audio=True)
    assert not any(e.type == "tts.requested" for e in bus2.history)
    err = next(e for e in bus2.history if e.type == "error" and e.source == "tts")
    assert err.payload["code"] == "empty_speakable_text"
    await orch2.end_session()


def test_presets_endpoint_disclosure_and_missing_sarvam_key_block_over_ws(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_KEY", raising=False)
    fake_mistral = "mstr-do-not-use-for-sarvam-999999"
    monkeypatch.setenv("MISTRAL_KEY", fake_mistral)

    settings = Settings(
        chunk_pacing_ms=0,
        provider_availability=ProviderAvailability(
            mistral_key_present=True,
            sarvam_key_present=False,
            external_calls_enabled=False,
            mistral_authorizes_sarvam=False,
        ),
    )
    app = create_app(settings=settings, clock=ManualClock(start_monotonic_ms=500.0))

    with TestClient(app) as client:
        resp = client.get("/api/voice/presets", headers={"Origin": ALLOWED_ORIGIN})
        assert resp.status_code == 200
        body = resp.json()
        assert fake_mistral not in json.dumps(body)
        assert body["simulation_disclosure_required"] is True
        assert body["mistral_authorizes_sarvam"] is False
        assert body["turn_mode"] == "manual_test"

        presets_by_id = {p["preset_id"]: p for p in body["presets"]}
        offline = presets_by_id[PRESET_IN_FIXTURE_OFFLINE]
        live = presets_by_id[PRESET_IN_SARVAM_LIVE]
        assert offline["run_kind"] == "fixture"
        assert offline["ready"] is True
        assert [s["stage"] for s in offline["stages"]] == ["S1", "L1", "T1"]
        assert all(s["ready"] is True for s in offline["stages"])
        assert live["run_kind"] == "blocked"
        assert live["ready"] is False
        assert all(s["run_kind"] == "blocked" for s in live["stages"])
        assert "SARVAM_API_KEY" in live["blocking_reason"]
        assert "MISTRAL_KEY cannot authenticate Sarvam" in live["blocking_reason"]

        # Declining simulation disclosure is rejected explicitly.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "mode": "fixture",
                        "providers": {
                            "preset_id": PRESET_IN_FIXTURE_OFFLINE,
                            "simulation_acknowledged": False,
                        },
                    }
                )
            )
            err = json.loads(ws.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "simulation_disclosure_required"

        # Selecting live IN preset without SARVAM_API_KEY is blocked even with MISTRAL_KEY present.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "mode": "live",
                        "providers": {
                            "preset_id": PRESET_IN_SARVAM_LIVE,
                            "simulation_acknowledged": True,
                        },
                    }
                )
            )
            err = json.loads(ws.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "missing_sarvam_api_key"
            assert fake_mistral not in err["message"]

        # Conflicting provider override is rejected (no silent substitution).
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "mode": "fixture",
                        "providers": {
                            "preset_id": PRESET_IN_FIXTURE_OFFLINE,
                            "tts": "bulbul-v4-flash",
                            "simulation_acknowledged": True,
                        },
                    }
                )
            )
            err = json.loads(ws.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "preset_provider_mismatch"

        # Full offline preset call over real /ws/call with sockets blocked on send/turn cycle.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "mode": "fixture",
                        "fixture_id": "velora-emi-may-june-v1",
                        "providers": {
                            "preset_id": PRESET_IN_FIXTURE_OFFLINE,
                            "dialogue_fixture_id": "velora-emi-may-june-v1",
                            "simulation_acknowledged": True,
                        },
                        "audio": AudioFormatRequest().model_dump(),
                    }
                )
            )
            started = json.loads(ws.receive_text())
            assert started["type"] == "session.started"
            assert started["payload"]["preset_id"] == PRESET_IN_FIXTURE_OFFLINE
            assert started["payload"]["run_kind"] == "fixture"
            assert started["payload"]["providers"]["stt"] == "fixture-saaras-v4"
            assert started["payload"]["providers"]["llm"] == "scripted-emi-local"
            assert started["payload"]["providers"]["tts"] == "fixture-bulbul-v4"
            assert started["payload"]["simulation_acknowledged"] is True

            # Verify + May lookup via voice text turns on same preset session, then end cleanly.
            ws.send_text(
                json.dumps(
                    {
                        "type": "turn.text",
                        "request_id": "ws_t1",
                        "text": "synth-aarav-01 kavach May EMI debit check karo",
                    }
                )
            )
            while True:
                msg = ws.receive()
                if msg.get("text") and json.loads(msg["text"])["type"] == "tts.audio_completed":
                    break
            ws.send_text(
                json.dumps(
                    {
                        "type": "turn.text",
                        "request_id": "ws_t2",
                        "text": "Yes, please file the simulated demo complaint.",
                    }
                )
            )
            t2_events: list[dict[str, Any]] = []
            t2_frames = []
            while True:
                msg = ws.receive()
                if msg.get("bytes") is not None:
                    t2_frames.append(decode_audio_frame(msg["bytes"]))
                elif msg.get("text") is not None:
                    parsed = json.loads(msg["text"])
                    t2_events.append(parsed)
                    if parsed["type"] == "tts.audio_completed":
                        break
            assert any(
                e["type"] == "tool.outcome"
                and e["payload"].get("confirmed_demo_reference") == "DEMO-EMI-202605-001"
                for e in t2_events
            )
            assert len(t2_frames) > 0
            ws.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
            ended = json.loads(ws.receive_text())
            assert ended["type"] == "session.ended"
            assert ended["payload"]["active_month"] == "2026-05"
            assert ended["payload"]["turns_consumed"] == 2


@pytest.mark.asyncio
async def test_live_in_preset_marks_live_egress_with_mocked_s1_l1_t1() -> None:
    """Verify `in-sarvam-live` wiring & live labeling without touching the network."""

    class _MockLiveSTT:
        provider_id = "saaras-v4"
        supports_partials = True
        uses_external_network = True

        async def start_turn(self, session_id: str, turn_id: str, audio_format: Any) -> None:
            _ = (session_id, turn_id, audio_format)

        async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[Any]:
            _ = (pcm_bytes, sample_offset)
            return []

        async def end_turn(self) -> Any:
            from app.adapters.protocols import TranscriptResult

            return TranscriptResult(
                text="May EMI debit confirmed?",
                is_final=True,
                language="en-IN",
                billable_audio_ms=300.0,
                partials_available=True,
                provider=self.provider_id,
            )

        async def cancel(self) -> None:
            return None

    class _MockLiveLLM:
        provider_id = "sarvam-105b-conversations"
        supports_tools = True
        external_egress = True

        async def respond(self, context: DialogueTurnContext) -> DialogueReply:
            _ = context
            return DialogueReply(
                text="Your simulated May EMI complaint reference is DEMO-EMI-202605-001.",
                language="en-IN",
                provider=self.provider_id,
                active_month="2026-05",
                metadata={
                    "usage": {"prompt_tokens": 90, "completion_tokens": 25, "total_tokens": 115},
                    "confirmed_demo_reference": "DEMO-EMI-202605-001",
                },
            )

    class _MockLiveTTS(FixtureBulbulV4TTSAdapter):
        provider_id = "bulbul-v4-flash"
        model_id = "bulbul:v4-flash"
        uses_external_network = True

    bus = EventBus()
    clock = ManualClock(start_monotonic_ms=100.0)
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=clock,
        event_bus=bus,
        stt_adapter=_MockLiveSTT(),
        dialogue_adapter=_MockLiveLLM(),
        tts_adapter=_MockLiveTTS(duration_ms=80),
    )
    started = await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="live",
            providers=ProviderSelection(
                preset_id=PRESET_IN_SARVAM_LIVE,
                simulation_acknowledged=True,
            ),
        )
    )
    assert started.capabilities.external_egress is True
    assert started.event.payload["run_kind"] == "live"
    assert started.event.payload["approved_providers"] == [
        "saaras-v4",
        "sarvam-105b-conversations",
        "bulbul-v4-flash",
    ]
    await orch.start_turn(turn_id="turn_0001")
    clock.advance_ms(10.0)
    await orch.end_turn(turn_id="turn_0001", wait_for_audio=True)
    clock.advance_ms(22.0)
    await orch.acknowledge_playback(
        PlaybackAckRequest(
            type="playback.ack",
            turn_id="turn_0001",
            playback_generation=1,
            rendered_sample_offset=320,
            total_rendered_samples=320,
            first_rendered=True,
            is_complete=False,
        )
    )
    ended = await orch.end_session()
    assert ended.payload["run_kind"] == "live"
    assert ended.payload["stage_usage"]["stt_billable_ms"] == 300.0
    assert ended.payload["stage_usage"]["llm_usage"]["total"] == 115
    assert ended.payload["last_speech_end_to_first_rendered_audio_ms"] == 22.0


def test_ws_two_consecutive_offline_preset_calls_record_cold_then_warm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    app = create_app(settings=Settings(chunk_pacing_ms=0), clock=ManualClock(start_monotonic_ms=10.0))
    warmths: list[str] = []
    with TestClient(app) as client:
        for idx in range(2):
            with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
                ws.send_text(
                    json.dumps(
                        {
                            "type": "session.start",
                            "request_id": f"warm_check_{idx}",
                            "mode": "fixture",
                            "providers": {
                                "preset_id": PRESET_IN_FIXTURE_OFFLINE,
                                "simulation_acknowledged": True,
                            },
                        }
                    )
                )
                started = json.loads(ws.receive_text())
                warmths.append(started["payload"]["run_warmth"])
                ws.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
                ended = json.loads(ws.receive_text())
                assert ended["type"] == "session.ended"
    assert warmths == ["cold", "warm"]
