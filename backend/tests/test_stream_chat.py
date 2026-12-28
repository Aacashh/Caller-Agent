import asyncio
import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.dialogue import chat_stream
from app.config import Settings
from app.contracts.audio_frame import AudioFrameFlags, decode_audio_frame
from app.main import create_app


@pytest.mark.parametrize("hangup", [False, True])
def test_audio_while_model_blocked(monkeypatch, hangup):
    release = threading.Event()
    cancelled = threading.Event()

    async def installed():
        return {"qwen3:0.6b"}

    async def stream(self, url, headers, payload, timeout, on_text):
        await on_text("Hello")
        await on_text("Hello there.")
        try:
            async with asyncio.timeout(5):
                while not release.is_set():
                    await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return {"choices": [{"message": {"content": "Hello there. How can I help?"}}]}

    monkeypatch.setattr(chat_stream, "installed_models", installed)
    monkeypatch.setattr(chat_stream.OllamaDialogueAdapter, "_stream", stream)
    with TestClient(create_app(settings=Settings())) as client:
        health = client.get("/api/health").json()
        blockers = health["model_blockers"]
        assert next(p for p in health["dialogue_providers"] if p["id"] == "qwen3:0.6b")["ready"]
        presets = client.get("/api/voice/presets").json()["presets"]
        fast = next(p for p in presets if p["preset_id"] == "local-qwen-fast")
        assert fast["stages"][1]["ready"] and not fast["external_egress"]
        assert blockers["qwen3:0.6b"] is None
        assert "pull" in blockers["qwen3.5:4b"]
        with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
            ws.send_json({"type": "session.start", "providers": {"llm": "qwen3:0.6b"}})
            started = ws.receive_json()
            assert started["type"] == "session.started"
            assert not started["payload"]["capabilities"]["external_egress"]
            ws.send_json({"type": "turn.text", "text": "Hello"})
            frames, pieces, replies = [], [], []
            while True:
                packet = ws.receive()
                if "bytes" in packet:
                    frames.append(decode_audio_frame(packet["bytes"]))
                    if len(frames) == 1:
                        assert not replies
                        ws.send_json({"type": "clock.sync", "sync_id": "test", "client_monotonic_ms": 1})
                    continue
                event = json.loads(packet["text"])
                kind = event["type"]
                assert kind != "error", event
                if kind == "tts.requested":
                    pieces.append(event["payload"]["spoken_text"])
                elif kind == "clock.synced":
                    assert not replies
                    if hangup:
                        ws.send_json({"type": "session.end", "reason": "hangup"})
                    else:
                        release.set()
                elif kind == "llm.reply_text":
                    replies.append(event["payload"]["text"])
                elif kind == "tts.audio_completed":
                    assert not hangup
                    ws.send_json({"type": "session.end", "reason": "hangup"})
                elif kind == "session.ended":
                    break
            assert frames
            if hangup:
                assert cancelled.is_set() and not replies
                return
            assert pieces == ["Hello there.", "How can I help?"]
            assert replies == [" ".join(pieces)]
            assert len({frame.playback_generation for frame in frames}) == 1
            assert [f for f in frames if f.flags & AudioFrameFlags.END_OF_STREAM] == [frames[-1]]
            assert all(a.sample_offset + a.sample_count == b.sample_offset for a, b in zip(frames, frames[1:]))


@pytest.mark.asyncio
async def test_mistral_fragmented_tools(monkeypatch):
    chunks = [
        {"tool_calls": [{"index": 0, "id": "abc", "function": {"name": "lookup", "arguments": '{"x":'}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]},
    ]
    body = "".join("data: " + json.dumps({"choices": [{"delta": chunk, "finish_reason": None}]}) + "\n"
                   for chunk in chunks)
    body += 'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\ndata: [DONE]\n'
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body)))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client)
    result = await chat_stream.stream_chat("https://test.invalid", {}, {}, 2, pytest.fail)
    tool = result["choices"][0]["message"]["tool_calls"][0]
    assert tool["function"] == {"name": "lookup", "arguments": '{"x":1}'}


@pytest.mark.asyncio
async def test_guarded_prefix_and_unsafe_tail(monkeypatch):
    from app.adapters.protocols import DialogueTurnContext

    adapter = chat_stream.OllamaDialogueAdapter(session_id="synthetic", model_id="qwen3:0.6b")
    spoken = []

    async def stream(url, headers, payload, timeout, on_text):
        text = "Hello there. Please pay again now! Guaranteed refund in 2 days!"
        await on_text(text)
        return {"choices": [{"message": {"content": text}}]}

    async def speak(text, lang):
        spoken.append(text)

    monkeypatch.setattr(adapter, "_stream", stream)
    reply = await adapter.respond(
        DialogueTurnContext(session_id="synthetic", turn_id="t", user_text="Hello", language="en-IN"),
        on_sentence=speak,
    )
    assert spoken == ["Hello there."]
    assert reply.metadata["policy_replaced"]
    assert reply.text.startswith(spoken[0]) and "pay again" not in reply.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("initial", "tail", "early"), [
    ("Hello.", " How can I help?", "Hello."),
    ("Namaste.", " How can I help?", "Namaste."),
    ("नमस्ते।", " कैसे मदद करूँ?", "नमस्ते।"),
    ("I understand your concern, and", " I can help.", "I understand your concern,"),
    ("Please pay again, and", " wait.", None),
    ("It is 45.", "20 rupees.", None),
    ("The app shows Dr.", " Kumar.", None),
    ("Got it, May 2026.", " Your debit of ₹4,500 is pending.", None),
    ("Got it, **May 2026**. ", "Your debit of ₹4,500 is pending.", "Got it, May 2026."),
    ("जी हाँ बिल्कुल, मैं", " आपकी मई की किस्त देखती हूँ।", "जी हाँ बिल्कुल,"),
])
async def test_mistral_delta_boundaries(monkeypatch, initial, tail, early):
    from app.adapters.dialogue.mistral import MistralDialogueAdapter
    from app.adapters.protocols import DialogueTurnContext

    spoken = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            def packet(content, finish=None):
                choice = {"delta": {"content": content}, "finish_reason": finish}
                return ("data: " + json.dumps({"choices": [choice]}) + "\n\n").encode()
            yield packet([{"type": "thinking", "thinking": "Private."}, {"type": "text", "text": initial}])
            assert spoken == ([early] if early else [])
            yield packet(tail, "stop")
            yield b"data: [DONE]\n\n"

    def serve(request):
        payload = json.loads(request.content)
        assert payload["stream"] is True
        assert "standalone greeting" in payload["messages"][0]["content"]
        return httpx.Response(200, stream=Stream())

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client)

    async def speak(text, lang):
        spoken.append(text)

    adapter = MistralDialogueAdapter(api_key="synthetic")
    reply = await adapter.respond(
        DialogueTurnContext(session_id="test", turn_id="turn", user_text=initial, language="en-IN"),
        on_sentence=speak,
    )
    if early:
        assert reply.text == (initial + tail).replace("**", "")
    assert "Private" not in reply.text


@pytest.mark.asyncio
async def test_sarvam_streams_sse_and_handles_json_fallback(monkeypatch):
    from app.adapters.dialogue.sarvam_105b import Sarvam105BDialogueAdapter
    from app.adapters.protocols import DialogueTurnContext

    spoken = []

    class SSEStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield 'data: {"choices":[{"delta":{"content":"नमस्ते। "},"finish_reason":null}]}\n\n'.encode("utf-8")
            assert spoken == ["नमस्ते।"]
            yield 'data: {"choices":[{"delta":{"content":"आपकी मई 2026 की किस्त देखती हूँ।"},"finish_reason":"stop"}]}\n\n'.encode("utf-8")
            yield b"data: [DONE]\n\n"

    real_async_client = httpx.AsyncClient
    client_sse = real_async_client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=SSEStream())
        )
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_sse)
    adapter = Sarvam105BDialogueAdapter(api_key="synthetic-sarvam-key")
    assert adapter.supports_streaming is True

    async def speak(text, lang):
        spoken.append(text)

    reply = await adapter.respond(
        DialogueTurnContext(session_id="test", turn_id="t1", user_text="नमस्ते", language="hi-IN"),
        on_sentence=speak,
    )
    assert spoken[0] == "नमस्ते।"
    assert "मई 2026" in reply.text

    # Non-SSE application/json fallback also succeeds cleanly.
    spoken_json = []
    json_transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"choices": [{"message": {"content": "Hello. How can I help?"}}]},
        )
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_async_client(transport=json_transport))
    reply_json = await adapter.respond(
        DialogueTurnContext(session_id="test", turn_id="t2", user_text="Hello", language="en-IN"),
        on_sentence=lambda t, _l: _append_async(spoken_json, t),
    )
    assert reply_json.text == "Hello. How can I help?"
    assert "Hello." in spoken_json


async def _append_async(target, value):
    target.append(value)


def test_preload_is_independent_and_selected(monkeypatch):
    from app.adapters.tts.local_kokoro import LocalKokoroTTSAdapter
    from app.adapters.stt.local_whisper import LocalWhisperSTTAdapter

    monkeypatch.setenv("LOCAL_OLLAMA_PRELOAD", "qwen3.5:4b")
    monkeypatch.setenv("LOCAL_TTS_PRELOAD", "local-kokoro")
    called = []

    async def installed():
        return {"qwen3.5:4b", "qwen3:0.6b"}

    async def preload(self):
        called.append(self.model_id)
        return True

    def fail(self):
        raise RuntimeError("synthetic error")

    monkeypatch.setattr(chat_stream, "installed_models", installed)
    monkeypatch.setattr(chat_stream.OllamaDialogueAdapter, "preload", preload)
    monkeypatch.setattr("app.main.model_blocker", lambda *args: None)
    monkeypatch.setattr(LocalWhisperSTTAdapter, "preload", fail)
    monkeypatch.setattr(LocalKokoroTTSAdapter, "preload", lambda self: None)
    with TestClient(create_app(settings=Settings(), preload_models=True)) as client:
        for _ in range(30):
            state = client.get("/api/health").json()["model_warmup"]
            if "warming" not in state.values():
                break
        assert state == {"qwen3.5:4b": "ready", "local-kokoro": "ready",
                         "local-whisper-small": "failed", "local-whisper-tiny": "failed"}
        assert called == ["qwen3.5:4b"]


@pytest.mark.asyncio
async def test_tool_call_speaks_status_before_round_two_and_skips_blocked_guardrails(monkeypatch):
    from app.adapters.dialogue.emi_chat import build_tool_status_phrase
    from app.adapters.dialogue.mistral import MistralDialogueAdapter
    from app.adapters.protocols import DialogueTurnContext

    calls = 0
    seen_statuses: list[tuple[str, str, str]] = []
    round_two_started = asyncio.Event()

    async def stream(url, headers, payload, timeout, on_text):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"choices": [{"message": {"content": "", "tool_calls": [{
                "id": "call_policy_1",
                "type": "function",
                "function": {"name": "lookup_policy_guidance", "arguments": '{"topic":"charges_kfs"}'},
            }]}}]}
        round_two_started.set()
        assert len(seen_statuses) == 1, "Status phrase must fire BEFORE round 2 starts"
        reply = "Charges are listed in your Key Fact Statement in the app."
        await on_text(reply)
        return {"choices": [{"message": {"content": reply}}]}

    async def on_tool(tool_name: str, status_text: str, lang: str) -> None:
        assert not round_two_started.is_set()
        seen_statuses.append((tool_name, status_text, lang))

    adapter = MistralDialogueAdapter(api_key="synthetic")
    monkeypatch.setattr(adapter, "_stream", stream)
    reply = await adapter.respond(
        DialogueTurnContext(session_id="test", turn_id="t1", user_text="What are the late charges?", language="en-IN"),
        on_tool_call=on_tool,
    )
    assert seen_statuses == [("lookup_policy_guidance", "Let me check our policy on that.", "en-IN")]
    assert "Key Fact Statement" in reply.text

    # Guardrail-blocked lookup_emi_record (unverified) must NOT emit a misleading status phrase.
    blocked_statuses: list[tuple[str, str, str]] = []
    calls_blocked = 0

    async def stream_blocked(url, headers, payload, timeout, on_text):
        nonlocal calls_blocked
        calls_blocked += 1
        if calls_blocked == 1:
            return {"choices": [{"message": {"content": "", "tool_calls": [{
                "id": "call_emi_1",
                "type": "function",
                "function": {"name": "lookup_emi_record", "arguments": '{"month":"2026-05"}'},
            }]}}]}
        return {"choices": [{"message": {"content": "Could you share your demo name and code word?"}}]}

    adapter2 = MistralDialogueAdapter(api_key="synthetic")
    monkeypatch.setattr(adapter2, "_stream", stream_blocked)
    await adapter2.respond(
        DialogueTurnContext(session_id="test", turn_id="t2", user_text="Check my May EMI", language="en-IN"),
        on_tool_call=lambda n, s, l: _append_async(blocked_statuses, (n, s, l)),
    )
    assert blocked_statuses == []

    # Verified lookup_emi_record returns month-specific phrase in EN/HI/HX.
    from app.adapters.dialogue.tools.emi_tools import ToolExecutionResult
    ok_res = ToolExecutionResult("lookup_emi_record", "ok", {"status": "ok"}, {"guardrail_blocked": False})
    assert build_tool_status_phrase("lookup_emi_record", {"month": "2026-05"}, ok_res, "en-IN") == "Let me check your May EMI record."
    assert "मई" in (build_tool_status_phrase("lookup_emi_record", {"month": "2026-05"}, ok_res, "hi-IN") or "")
    assert "May" in (build_tool_status_phrase("lookup_emi_record", {"month": "2026-05"}, ok_res, "hi-Latn") or "")


def test_backchannels_endpoint_skips_fixtures_and_caches_real_tts(monkeypatch):
    from app.adapters.protocols import SynthesizedAudioChunk
    from app.orchestrator import backchannel_cues

    backchannel_cues.clear_backchannel_cache()
    synth_calls = 0

    class _FakeTTS:
        provider_id = "voxtral-mini-tts-3-1"
        voice_id = "voice_3139"

        async def synthesize(self, text, audio_format, *, language=None):
            nonlocal synth_calls
            synth_calls += 1
            yield SynthesizedAudioChunk(
                pcm_bytes=b"\x01\x00" * 160,
                sample_rate_hz=audio_format.sample_rate_hz,
                is_final=True,
                voice=self.voice_id,
                provider=self.provider_id,
            )

    monkeypatch.setattr(backchannel_cues, "build_tts_adapter", lambda *a, **kw: _FakeTTS())
    with TestClient(create_app(settings=Settings())) as client:
        # Fixture provider returns empty bank without touching TTS.
        empty = client.post("/api/audio/backchannels", json={"provider": "fixture-bulbul-v4"}).json()
        assert empty["listening"] == [] and empty["thinking"] == []
        assert synth_calls == 0

        # Real provider synthesizes cues once, then serves from cache.
        first = client.post(
            "/api/audio/backchannels",
            json={"provider": "voxtral-mini-tts-3-1", "sample_rate_hz": 16000, "language": "en-IN"},
        ).json()
        assert len(first["listening"]) == 3
        assert len(first["thinking"]) == 3
        assert all(item["pcm_b64"] for item in first["listening"] + first["thinking"])
        first_count = synth_calls
        assert first_count == 6

        second = client.post(
            "/api/audio/backchannels",
            json={"provider": "voxtral-mini-tts-3-1", "sample_rate_hz": 16000, "language": "en-IN"},
        ).json()
        assert synth_calls == first_count
        assert second["listening"] == first["listening"]
    backchannel_cues.clear_backchannel_cache()


@pytest.mark.asyncio
async def test_active_listening_backchannel_event_emits_once_on_long_pause():
    import math
    import struct
    from app.clock import ManualClock
    from app.contracts.audio_frame import AudioDirection, AudioFrame, AudioFrameFlags
    from app.contracts.events import SessionStartRequest
    from app.contracts.session import ProviderSelection
    from app.orchestrator.session_manager import CallOrchestrator
    from app.turntaking.vad import SileroOrEnergyVAD

    def tone(ms: int = 200):
        n = 16 * ms
        return struct.pack(f"<{n}h", *[int(12000 * math.sin(2 * math.pi * 300 * i / 16000)) for i in range(n)])

    def silence(ms: int = 100):
        return b"\x00\x00" * (16 * ms)

    class _PartialSTT:
        provider_id = "partial-test"
        supports_partials = True

        async def start_turn(self, s, t, fmt):
            pass

        async def push_audio(self, pcm, offset):
            from app.adapters.protocols import TranscriptResult
            return [TranscriptResult("My May EMI...", is_final=False, partials_available=True, provider=self.provider_id)]

        async def end_turn(self):
            from app.adapters.protocols import TranscriptResult
            return TranscriptResult("My May EMI", is_final=True, provider=self.provider_id)

        async def cancel(self):
            pass

    clock = ManualClock(start_monotonic_ms=1000.0)
    orch = CallOrchestrator(
        clock=clock,
        stt_adapter=_PartialSTT(),
        vad=SileroOrEnergyVAD(onset_smooth_frames=1, hangover_smooth_frames=0, force_fallback=True),
    )
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(turn_mode="shared_vad", complete_silence_ms=450, unfinished_silence_ms=1200),
        )
    )
    seq = 0
    offset = 0
    # Feed 2.4s of speech (12 x 200ms)
    for _ in range(12):
        seq += 1
        pcm = tone(200)
        await orch.push_inbound_audio(AudioFrame(AudioDirection.INBOUND, seq, 0, offset, pcm, AudioFrameFlags.SYNTHETIC))
        offset += len(pcm) // 2
        clock.advance_ms(200)

    # Brief 200ms pause mid-unfinished-phrase -> emits agent.backchannel once without committing turn.
    for _ in range(3):
        seq += 1
        pcm = silence(100)
        await orch.push_inbound_audio(AudioFrame(AudioDirection.INBOUND, seq, 0, offset, pcm, AudioFrameFlags.SYNTHETIC))
        offset += len(pcm) // 2
        clock.advance_ms(100)

    bc_events = [e for e in orch.event_bus.history if e.type == "agent.backchannel"]
    assert len(bc_events) == 1
    assert bc_events[0].payload["kind"] == "listening"
    assert orch.active_turn_id is not None
    await orch.end_session()


@pytest.mark.asyncio
async def test_repeated_policy_lookup_stops_with_grounded_answer():
    from app.adapters.dialogue.mistral import MistralDialogueAdapter
    from app.adapters.protocols import DialogueTurnContext

    rounds = []

    async def repeat(url, headers, payload, timeout):
        rounds.append(len(payload["messages"]))
        assert "app_access" in payload["messages"][0]["content"]
        return {"choices": [{"message": {"tool_calls": [{"id": "lookup", "function": {
            "name": "lookup_policy_guidance", "arguments": {"topic": "app_access", "language": "en-IN"}
        }}]}}]}

    adapter = MistralDialogueAdapter(api_key="synthetic", http_post=repeat)
    reply = await adapter.respond(DialogueTurnContext(
        session_id="demo", turn_id="a", user_text="I can't log in", language="en-IN"))
    assert len(rounds) == 2
    assert len(reply.tool_events) == 1
    assert "restart the demo app" in reply.text
