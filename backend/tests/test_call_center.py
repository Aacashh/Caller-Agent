"""Public synthetic call direction and live recognition checks."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.adapters.stt import local_whisper
from app.config import Settings
from app.contracts.session import AudioFormat
from app.fixtures.emi_cases import FIXTURE_ID_PENDING
from app.main import create_app


def reply(ws):
    while True:
        msg = ws.receive()
        if "bytes" in msg:
            continue
        event = json.loads(msg["text"])
        assert event["type"] != "error", event
        if event["type"] == "llm.reply_text":
            return event["payload"]


@pytest.mark.parametrize("direction, accept", [("inbound", False), ("outbound", True), ("outbound", False)])
def test_call_center(direction, accept):
    providers = {"call_direction": direction, "llm": "scripted-emi-local", "simulation_acknowledged": True}
    if direction == "outbound":
        providers["dialogue_fixture_id"] = FIXTURE_ID_PENDING
    with TestClient(create_app(settings=Settings())) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
            ws.send_json({"type": "session.start", "providers": providers})
            assert ws.receive_json()["payload"]["call_direction"] == direction
            ws.send_json({"type": "call.ready"})
            ws.send_json({"type": "call.ready"})
            opening = reply(ws)
            assert "simulated" in opening["text"]

            def ask(text):
                ws.send_json({"type": "turn.text", "text": text})
                return reply(ws)

            if direction == "inbound":
                assert "How can I help" in opening["text"]
                assert ask("May I ask something?")["active_branch"] == "intake"
                assert "सवाल" in ask("नमस्ते")["text"]
                assert "code word" not in ask("How do I apply for a loan?")["text"]
                assert ask("What are the fees?")["tool_events"]
                assert ask("Can I speak to an agent?")["tool_events"]
                assert ask("When will I get my refund?")["tool_events"]
                assert "demo name" in ask("My May payment is missing")["text"]
                verified = ask("Aarav demo kavach")
                assert verified["verification_status"] == "verified"
                assert verified["active_month"] == "2026-05"
                assert "Have a good day" in ask("Thank you")["text"]
            else:
                assert "good time" in opening["text"]
                answer = ask("Yes" if accept else "Not now")
                assert ("demo name" if accept else "Goodbye") in answer["text"]
                assert answer["metadata"]["fixture_id"] == FIXTURE_ID_PENDING
            ws.send_json({"type": "session.end", "reason": "hangup"})


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [True, False])
async def test_partial_never_overrides_correction(monkeypatch, resume):
    monkeypatch.setattr(local_whisper, "local_whisper_blocker", lambda path: None)
    answers = iter(["June", "May"])
    monkeypatch.setattr(local_whisper, "_transcribe", lambda *args: (next(answers), "en", 1))
    stt = local_whisper.LocalWhisperSTTAdapter("base-en", ".")
    await stt.start_turn("s", "t", AudioFormat())
    await stt.push_audio(bytes(32000), 0)
    stt.observe_vad(False, 60)
    await asyncio.wait_for(asyncio.shield(stt._preview), 2)
    partial, = await stt.push_audio(bytes(640), 16000)
    assert not partial.is_final and partial.text == "June"
    if resume:
        stt.observe_vad(True, 0)
    final = await stt.end_turn()
    assert final.is_final and final.text == ("May" if resume else "June")
    assert bool(final.metadata.get("reused_pause")) != resume


@pytest.mark.asyncio
async def test_local_voice_sends_first_sentence_before_rendering_second():
    from app.adapters.tts.local_pcm import LocalPCMVoice

    class Voice(LocalPCMVoice):
        model_id = provider_id = voice_id = "test"

        def _render(self, text, language, stop):
            calls.append(text)
            return bytes(960), 16000, self.voice_id

    calls = []
    stream = Voice().synthesize("Welcome. What can I do?", AudioFormat())
    first = await anext(stream)
    assert calls == ["Welcome."] and not first.is_final
    tail = [frame async for frame in stream]
    assert calls == ["Welcome.", "What can I do?"]
    assert [frame.is_final for frame in tail] == [False, True]
    assert all(len(frame.pcm_bytes) == 640 for frame in [first, *tail])


def test_linked_inbound_demo_requires_consent_but_no_spoken_challenge():
    from app.adapters.dialogue.prompts.emi_support import build_emi_system_prompt
    prompt = build_emi_system_prompt(state_summary={"verification_status": "verified"})
    assert "code word" not in prompt and "account is linked" in prompt
    with TestClient(create_app(settings=Settings(chunk_pacing_ms=0, canned_reply_duration_ms=20))) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
            ws.send_json({"type": "session.start", "providers": {
                "call_direction": "inbound", "llm": "scripted-emi-local",
                "linked_demo_account": True, "simulation_acknowledged": True}})
            assert ws.receive_json()["type"] == "session.started"
            ws.send_json({"type": "call.ready"})
            reply(ws)
            ws.send_json({"type": "turn.text", "text": "My May EMI was debited but still shows overdue."})
            first = reply(ws)
            assert first["verification_status"] == "verified"
            assert first["active_month"] == "2026-05"
            assert not first["confirmed_demo_reference"]
            assert "code word" not in first["text"]
            ws.send_json({"type": "turn.text", "text": "Yes, please file the complaint."})
            assert reply(ws)["confirmed_demo_reference"].startswith("DEMO-EMI-202605-")


@pytest.mark.asyncio
async def test_final_transport_disconnect_does_not_reopen_session():
    from app.contracts.events import SessionStartRequest
    from app.orchestrator.session_manager import CallOrchestrator

    class DisconnectOnEnd:
        async def send_event(self, event):
            if event.type == "session.ended":
                raise ConnectionError("disconnected")

    call = CallOrchestrator(transport=DisconnectOnEnd())
    await call.start_session(SessionStartRequest(type="session.start"))
    with pytest.raises(ConnectionError):
        await call.end_session()
    assert call.state == "ended"
    assert sum(e.type == "session.ended" for e in call.event_bus.history) == 1
