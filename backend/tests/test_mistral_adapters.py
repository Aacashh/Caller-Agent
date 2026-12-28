"""Synthetic provider protocol coverage for the Mistral voice route."""

import asyncio
import base64
import io
import json
import struct
import wave
from email import policy
from email.parser import BytesParser

import httpx
import pytest

from app.adapters.dialogue.mistral import MistralAPIError, MistralDialogueAdapter
from app.adapters.dialogue.prompts.emi_support import PROMPT_VERSION
from app.adapters.protocols import DialogueTurnContext
from app.adapters.stt.saaras_v4 import STTStreamError
from app.adapters.stt.voxtral import VoxtralRealtimeSTTAdapter, VoxtralSTTAdapter
from app.adapters.tts.models import TTSSynthesisError
from app.adapters.tts.voxtral import VoxtralTTSAdapter
from app.clock import ManualClock
from app.contracts.session import AudioFormat


@pytest.mark.parametrize(
    ("model", "caller", "spoken", "language", "effort"),
    [
        ("mistral-small-2603", "Check my May EMI.", "I can help check that EMI.", "en-IN", "none"),
        ("mistral-large-4-0", "मेरी मई की किस्त देखिए।", "मैं आपकी किस्त देख सकती हूँ।", "hi-IN", "low"),
        ("mistral-5-0-nano", "Meri May ki EMI check karo.", "मैं आपकी May की EMI check कर सकती हूँ।", "hi-Latn", "low"),
        ("mistral-5-0-flash", "May ki payment check karo.", "मैं आपकी May की payment check कर सकती हूँ।", "hi-Latn", "low"),
    ],
)
async def test_mistral_dialogue_language_prompt_and_tool_usage(model, caller, spoken, language, effort):
    requests = []

    async def post(url, headers, payload, timeout):
        assert url == "https://api.mistral.ai/v1/chat/completions"
        assert headers == {"Authorization": "Bearer test-key", "Content-Type": "application/json"}
        assert payload["model"] == model
        assert payload["parallel_tool_calls"] is False
        assert payload.get("reasoning_effort") == effort
        requests.append(list(payload["messages"]))
        message = {"role": "assistant"}
        if len(requests) == 1:
            message["tool_calls"] = [{
                "id": "abcdef123",
                "type": "function",
                "function": {"name": "lookup_emi_record", "arguments": '{"month":"2026-05"}'},
            }]
        else:
            assert requests[-1][-1]["tool_call_id"] == "abcdef123"
            result = json.loads(requests[-1][-1]["content"])
            assert result["status"] == "denied"
            message["content"] = [
                {"type": "thinking", "thinking": [{"type": "text", "text": "Hidden fixture text."}]},
                {"type": "text", "text": spoken},
            ]
        return {"choices": [{"message": message}], "usage": {
            "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 25},
        }}

    adapter = MistralDialogueAdapter(api_key="test-key", model_id=model, http_post=post)
    response = await adapter.respond(DialogueTurnContext("synthetic-session", "turn-one", caller))
    assert response.text == spoken
    assert response.language == language
    assert response.prompt_version == PROMPT_VERSION == "emi-support-v10"
    assert response.tool_events[0]["reason"] == "verification_required"
    assert response.metadata["usage"] == {
        "prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240,
        "cached_tokens": 50, "complete": True,
    }
    prompt = requests[0][0]["content"]
    assert all(f"[{branch}] Trigger:" in prompt for branch in ("english", "hindi", "hinglish"))
    assert requests[0][-1]["content"] == caller


async def test_mistral_tool_round_outage_retains_prior_usage_and_otp_stays_local():
    attempts = 0

    async def post(url, headers, payload, timeout):
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            raise MistralAPIError("Mistral chat request failed with HTTP 429.")
        return {"choices": [{"message": {"tool_calls": [{
            "id": "abcdef123", "function": {"name": "lookup_emi_record", "arguments": "[]"},
        }]}}], "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}}

    adapter = MistralDialogueAdapter(api_key="test-key", http_post=post)
    sensitive = await adapter.respond(DialogueTurnContext("synth", "turn-one", "Mera OTP hai 482910."))
    assert attempts == 0
    assert "482910" not in repr(sensitive)
    assert "Demo naam aur code word" in sensitive.text
    assert sensitive.tool_events[0]["reason"] == "sensitive_credential_rejected"
    with pytest.raises(MistralAPIError, match="HTTP 429") as error:
        await adapter.respond(DialogueTurnContext("synth", "turn-two", "Check my May EMI."))
    assert error.value.usage["total_tokens"] == 17
    assert error.value.usage["complete"] is False


@pytest.mark.parametrize(("caller", "question"), [
    ("My May EMI still shows overdue.", "Could you share your demo name and code word?"),
    ("मेरी मई की किस्त देखिए।", "क्या आप अपना डेमो नाम और कोड वर्ड बता सकते हैं?"),
    ("Meri May ki EMI overdue hai.", "Aap apna demo naam aur code word bata sakte hain?"),
])
async def test_mistral_verification_fallback_introduces_demo_once(caller, question):
    async def post(url, headers, payload, timeout):
        system_prompt = payload["messages"][0]["content"]
        assert "On the first exchange only" in system_prompt
        assert "Ask for the caller's demo name and code word" in system_prompt
        assert "as reported by the caller until a tool confirms them" in system_prompt
        return {"choices": [{"message": {"content": ""}}]}

    adapter = MistralDialogueAdapter(api_key="test-key", http_post=post)
    initial = await adapter.respond(DialogueTurnContext("synth", "turn-one", caller))
    followup = await adapter.respond(DialogueTurnContext("synth", "turn-two", caller))
    assert "Velora Finserve" in initial.text
    assert initial.text.endswith(question)
    assert followup.text == question
    assert initial.tool_events == followup.tool_events == ()


@pytest.mark.parametrize("model", ["voxtral-mini-transcribe-3-1", "voxtral-small-transcribe-3-1"])
async def test_voxtral_batch_preserves_audio_and_uses_reported_duration(model):
    audio = b"\x01\x00" * 640
    clock = ManualClock()
    calls = 0

    async def transcribe(request):
        nonlocal calls
        calls += 1
        assert str(request.url) == "https://api.mistral.ai/v1/audio/transcriptions"
        assert request.headers["Authorization"] == "Bearer test-key"
        mime = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {request.headers['Content-Type']}\r\n\r\n".encode() + request.content,
        )
        parts = list(mime.iter_parts())
        wav_part = next(part for part in parts if part.get_filename() == "turn.wav")
        with wave.open(io.BytesIO(wav_part.get_payload(decode=True)), "rb") as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16_000)
            assert wav.readframes(wav.getnframes()) == audio
        model_part = next(part for part in parts if part.get_param("name", header="content-disposition") == "model")
        assert model_part.get_content() == model
        assert not any(part.get_param("name", header="content-disposition") == "language" for part in parts)
        clock.advance_ms(120)
        return httpx.Response(200, json={
            "text": "मेरी May की EMI", "language": "hi", "usage": {"prompt_audio_seconds": 1},
        })

    adapter = VoxtralSTTAdapter(api_key="test-key", model=model, clock=clock, transport=httpx.MockTransport(transcribe))
    await adapter.start_turn("synth", "turn-one", AudioFormat())
    result = await adapter.end_turn()
    assert result.billable_audio_ms == calls == 0
    await adapter.start_turn("synth", "turn-two", AudioFormat())
    assert await adapter.push_audio(audio[:640], 0) == []
    assert await adapter.push_audio(audio[640:], 320) == []
    result = await adapter.end_turn()
    assert result.provider == model
    assert result.text == "मेरी May की EMI"
    assert result.language == "hi-IN"
    assert result.billable_audio_ms == 1000
    assert result.metadata["billable_duration_source"] == "provider_reported"
    assert result.metadata["final_ms"] == 120
    assert not result.partials_available


async def test_batch_auth_error_omits_upstream_payload():
    adapter = VoxtralSTTAdapter(
        api_key="test-key", transport=httpx.MockTransport(lambda _: httpx.Response(401, text="secret")),
    )
    await adapter.start_turn("synth", "turn-one", AudioFormat())
    await adapter.push_audio(b"\x00\x00", 0)
    with pytest.raises(STTStreamError, match="HTTP 401") as error:
        await adapter.end_turn()
    assert error.value.code == "stt_auth_failed"
    assert "secret" not in str(error.value)


async def test_voxtral_realtime_emits_cumulative_partials_and_provider_usage():
    events = asyncio.Queue()

    class Socket:
        closed = False

        async def recv(self):
            return json.dumps(await events.get())

        async def send(self, raw):
            event = json.loads(raw)
            if event["type"] == "session.update":
                assert event["session"]["audio_format"] == {"sample_rate": 16_000, "encoding": "pcm_s16le"}
                assert "language" not in event["session"]
                await events.put({"type": "session.updated"})
            elif event["type"] == "input_audio.end":
                await events.put({
                    "type": "transcription.done", "text": "मेरी May की EMI", "language": "hi",
                    "usage": {"prompt_audio_seconds": 2},
                })

        async def close(self):
            self.closed = True

    socket = Socket()

    async def connect(url, headers):
        assert url.endswith("?model=voxtral-mini-transcribe-realtime-3-1")
        assert headers == {"Authorization": "Bearer test-key"}
        await events.put({"type": "session.created"})
        return socket

    adapter = VoxtralRealtimeSTTAdapter(api_key="test-key", ws_connector=connect)
    await adapter.start_turn("synth", "turn-one", AudioFormat())
    await adapter.push_audio(b"\x00\x00", 0)
    await events.put({"type": "transcription.text.delta", "text": "मेरी May"})
    await asyncio.sleep(0)
    partials = await adapter.push_audio(b"\x00\x00", 1)
    assert len(partials) == 1 and partials[0].text == "मेरी May" and not partials[0].is_final
    result = await adapter.end_turn()
    assert result.text == "मेरी May की EMI" and result.billable_audio_ms == 2000
    assert socket.closed


@pytest.mark.parametrize(("initial", "retry"), [("Bonjour merci", "en"), ("मेरी EMI", "hi")])
async def test_voxtral_batch_en_hi_retries_when_upstream_returns_french(initial, retry):
    audio = b"\x01\x00" * 640
    seen_languages: list[str | None] = []

    async def transcribe(request):
        mime = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {request.headers['Content-Type']}\r\n\r\n".encode() + request.content,
        )
        parts = list(mime.iter_parts())
        lang_part = next(
            (part for part in parts if part.get_param("name", header="content-disposition") == "language"),
            None,
        )
        lang_val = lang_part.get_content() if lang_part is not None else None
        seen_languages.append(lang_val)
        if lang_val is None:
            return httpx.Response(200, json={"text": initial, "language": "fr"})
        return httpx.Response(200, json={"text": "Check my May EMI", "language": "en"})

    adapter = VoxtralSTTAdapter(api_key="test-key", language="en-hi", transport=httpx.MockTransport(transcribe))
    await adapter.start_turn("synth", "turn-one", AudioFormat())
    await adapter.push_audio(audio, 0)
    result = await adapter.end_turn()
    assert seen_languages == [None, retry]
    assert result.text == "Check my May EMI"
    assert result.language == "en-IN"
    assert result.metadata["language_guard_retried"] is True
    assert result.metadata["rejected_language"] == "fr"


async def test_voxtral_realtime_pins_language_and_retries_if_server_rejects_field():
    events = asyncio.Queue()
    session_updates: list[dict] = []

    class Socket:
        closed = False

        async def recv(self):
            return json.dumps(await events.get())

        async def send(self, raw):
            event = json.loads(raw)
            if event["type"] == "session.update":
                session_updates.append(dict(event["session"]))
                if "language" in event["session"]:
                    await events.put({"type": "error", "message": "unsupported field"})
                else:
                    await events.put({"type": "session.updated"})
            elif event["type"] == "input_audio.end":
                await events.put({"type": "transcription.done", "text": "नमस्ते", "language": "hi"})

        async def close(self):
            self.closed = True

    async def connect(url, headers):
        await events.put({"type": "session.created"})
        return Socket()

    adapter = VoxtralRealtimeSTTAdapter(api_key="test-key", language="hi-IN", ws_connector=connect)
    await adapter.start_turn("synth", "turn-one", AudioFormat())
    await adapter.push_audio(b"\x01\x00" * 160, 0)
    result = await adapter.end_turn()
    assert session_updates[0]["language"] == "hi"
    assert "language" not in session_updates[1]
    assert result.text == "नमस्ते"


@pytest.mark.parametrize("rate", [16_000, 24_000])
async def test_voxtral_sse_audio_decodes_and_resamples(rate):
    text = "आपकी May की EMI app में दिख रही है।"
    source_pcm = struct.pack("<f", 1_000 / 32_768) * 2_400
    encoded = base64.b64encode(source_pcm).decode()

    def speech(request):
        assert str(request.url) == "https://api.mistral.ai/v1/audio/speech"
        assert request.headers["Authorization"] == "Bearer test-key"
        assert json.loads(request.content) == {
            "model": "voxtral-mini-tts-3-1", "voice_id": "voice_3139", "input": text,
            "response_format": "pcm", "stream": True,
        }
        return httpx.Response(200, text=(
            f'event: speech.audio.delta\ndata: {{"audio_data":"{encoded}"}}\n\n'
            'data: {"type":"speech.audio.done","usage":{}}\n\n'
        ))

    adapter = VoxtralTTSAdapter(api_key="test-key", transport=httpx.MockTransport(speech))
    frames = [frame async for frame in adapter.synthesize(text, AudioFormat(sample_rate_hz=rate), language="hi-Latn")]
    assert sum(frame.is_final for frame in frames) == 1 and frames[-1].is_final
    assert frames[0].metadata["char_count"] == len(text)
    assert frames[0].metadata["language_code"] == "auto"
    assert all(frame.sample_rate_hz == rate and not frame.is_synthetic for frame in frames)
    assert b"".join(frame.pcm_bytes for frame in frames) == b"\xe8\x03" * (rate // 10)


async def test_voxtral_sse_buffers_split_float_samples_and_clips_output():
    source = struct.pack("<3f", 1.1, -1.1, 0.5)
    events = [
        {"type": "speech.audio.delta", "audio_data": base64.b64encode(chunk).decode()}
        for chunk in (source[:7], source[7:])
    ]
    events.append({"type": "speech.audio.done"})
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    adapter = VoxtralTTSAdapter(
        api_key="test-key", transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body)),
    )
    frames = [frame async for frame in adapter.synthesize("Hello", AudioFormat(sample_rate_hz=24_000))]
    assert len(frames) == 1 and frames[0].is_final
    assert frames[0].pcm_bytes == struct.pack("<3h", 32_767, -32_768, 16_384)


async def test_voxtral_malformed_sse_payload_is_sanitized():
    adapter = VoxtralTTSAdapter(api_key="test-key", transport=httpx.MockTransport(lambda _: httpx.Response(
        200, text='data: {"type":"speech.audio.delta","audio_data":"<private>"}\n\n',
    )))
    with pytest.raises(TTSSynthesisError, match="Voxtral speech stream failed") as error:
        await anext(adapter.synthesize("Hello", AudioFormat()))
    assert "<private>" not in str(error.value)


@pytest.mark.parametrize(
    ("text", "language"),
    [("How can I help with your EMI?", "en"), ("अपनी मई की किस्त देखिए।", "hi")],
)
async def test_voxtral_pins_single_language(text, language):
    def speech(request):
        assert json.loads(request.content)["language"] == language
        return httpx.Response(429)

    adapter = VoxtralTTSAdapter(api_key="test-key", transport=httpx.MockTransport(speech))
    with pytest.raises(TTSSynthesisError, match="HTTP 429") as error:
        await anext(adapter.synthesize(text, AudioFormat()))
    assert error.value.retryable


async def test_voxtral_realtime_prewarm_uses_240ms_delay_and_reuses_standby_socket():
    connect_calls = 0
    seen_delays: list[int] = []
    events = asyncio.Queue()

    class Socket:
        closed = False

        async def recv(self):
            return json.dumps(await events.get())

        async def send(self, raw):
            event = json.loads(raw)
            if event["type"] == "session.update":
                seen_delays.append(event["session"]["target_streaming_delay_ms"])
                await events.put({"type": "session.updated"})
            elif event["type"] == "input_audio.end":
                await events.put({"type": "transcription.done", "text": "Hello", "language": "en"})

        async def close(self):
            self.closed = True

    sockets: list[Socket] = []

    async def connect(url, headers):
        nonlocal connect_calls
        connect_calls += 1
        sock = Socket()
        sockets.append(sock)
        await events.put({"type": "session.created"})
        return sock

    adapter = VoxtralRealtimeSTTAdapter(api_key="test-key", ws_connector=connect)
    fmt = AudioFormat()
    await adapter.prewarm(fmt)
    assert connect_calls == 1
    assert seen_delays == [240]

    # Starting a turn claims the pre-warmed socket with zero extra connections.
    await adapter.start_turn("synth", "turn-1", fmt)
    await adapter.push_audio(b"\x01\x00" * 160, 0)
    assert connect_calls == 1
    res = await adapter.end_turn()
    assert res.text == "Hello"
    assert sockets[0].closed

    # Pre-warm again and verify close() cleans up the unused standby socket.
    await adapter.prewarm(fmt)
    assert connect_calls == 2
    await adapter.close()
    assert sockets[1].closed
