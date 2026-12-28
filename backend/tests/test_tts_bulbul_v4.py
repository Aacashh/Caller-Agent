"""Unit and integration tests for Ticket #3 (Bulbul v4 Flash TTS, fixture, timing & cancellation)."""

from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from app.adapters.tts.bulbul_v4 import BulbulV4TTSAdapter
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter, synthesize_fixture_speech_pcm
from app.adapters.tts.models import (
    DEFAULT_BULBUL_VOICE,
    TTS_MODEL_BULBUL_V4,
    TTS_PROVIDER_BULBUL,
    TTS_PROVIDER_FIXTURE,
    TTS_SAMPLE_REPLIES,
    MissingTTSCredentialsError,
    TTSSynthesisError,
    get_sample_reply,
)
from app.clock import ManualClock
from app.config import Settings
from app.contracts.audio_frame import AudioDirection, AudioFrame, AudioFrameFlags, decode_audio_frame
from app.contracts.events import PlaybackAckRequest, SessionStartRequest
from app.contracts.session import AudioFormat, AudioFormatRequest
from app.main import create_app
from app.orchestrator.session_manager import CallOrchestrator

ALLOWED_ORIGIN = "http://127.0.0.1:5173"
FAKE_SARVAM_SECRET = "sarvam_test_secret_VALUE_987654321"
FAKE_MISTRAL_SECRET = "mistral_test_secret_VALUE_123456789"


class _CapturingTransport:
    def __init__(self) -> None:
        self.events = []
        self.frames: list[AudioFrame] = []

    async def send_event(self, event) -> None:
        self.events.append(event)

    async def send_audio_frame(self, raw_frame: bytes) -> None:
        self.frames.append(decode_audio_frame(raw_frame))


class _ChunkedByteStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], gate: asyncio.Event | None = None) -> None:
        self._chunks = chunks
        self._gate = gate
        self.closed = False

    async def __aiter__(self):
        for index, chunk in enumerate(self._chunks):
            if index > 0 and self._gate is not None:
                await self._gate.wait()
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def _receive_until(ws, target_type: str):
    events: list[dict] = []
    frames: list[AudioFrame] = []
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            frames.append(decode_audio_frame(msg["bytes"]))
        elif msg.get("text") is not None:
            parsed = json.loads(msg["text"])
            events.append(parsed)
            if parsed["type"] == target_type:
                return events, frames


@pytest.mark.asyncio
async def test_bulbul_v4_streaming_request_contract_and_odd_chunk_alignment() -> None:
    captured_requests: list[tuple[str, dict[str, str], dict]] = []
    pcm = synthesize_fixture_speech_pcm("May EMI ₹4,500", sample_rate_hz=16000, duration_ms=60)
    # Deliberately slice at odd byte offsets and append a dangling half-sample byte.
    raw_stream_bytes = pcm + b"\x7f"
    sliced_chunks = [
        raw_stream_bytes[0:5],
        raw_stream_bytes[5:642],
        raw_stream_bytes[642:1285],
        raw_stream_bytes[1285:],
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(
            (str(request.url), dict(request.headers), json.loads(request.content.decode("utf-8")))
        )
        return httpx.Response(200, stream=_ChunkedByteStream(sliced_chunks))

    adapter = BulbulV4TTSAdapter(
        api_key=FAKE_SARVAM_SECRET,
        voice_id=DEFAULT_BULBUL_VOICE,
        transport=httpx.MockTransport(handler),
    )
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)
    sample_hx = get_sample_reply("hx-IN")
    chunks = [chunk async for chunk in adapter.synthesize(sample_hx.text, fmt, language="hx-IN")]

    assert len(captured_requests) == 1
    url, headers, body = captured_requests[0]
    assert url == "https://api.sarvam.ai/text-to-speech/stream"
    assert headers["api-subscription-key"] == FAKE_SARVAM_SECRET
    assert body["model"] == TTS_MODEL_BULBUL_V4
    assert body["speaker"] == DEFAULT_BULBUL_VOICE
    assert body["language_code"] == "hi-IN"
    assert body["speech_sample_rate"] == 16000
    assert body["output_audio_codec"] == "linear16"
    assert body["text"] == sample_hx.text

    # Reassembled PCM matches original bytes exactly (dangling byte dropped), 3 x 20ms frames.
    assert b"".join(c.pcm_bytes for c in chunks) == pcm
    assert len(chunks) == 3
    assert [c.is_final for c in chunks] == [False, False, True]
    assert all(len(c.pcm_bytes) % 2 == 0 for c in chunks)
    assert all(c.is_synthetic is False for c in chunks)
    assert chunks[0].metadata["model"] == TTS_MODEL_BULBUL_V4
    assert chunks[0].metadata["voice"] == DEFAULT_BULBUL_VOICE
    assert chunks[0].metadata["char_count"] == len(sample_hx.text)
    assert chunks[0].metadata["sample_format"] == "pcm_s16le / 1ch / 16000 Hz"


@pytest.mark.asyncio
async def test_bulbul_v4_validates_credentials_voice_and_redacts_errors() -> None:
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)

    # Missing key fails explicitly and mentions MISTRAL_KEY cannot authenticate Sarvam.
    missing = BulbulV4TTSAdapter(api_key="", voice_id=DEFAULT_BULBUL_VOICE)
    with pytest.raises(MissingTTSCredentialsError, match="MISTRAL_KEY cannot authenticate Sarvam"):
        _ = [c async for c in missing.synthesize("May EMI ₹4,500", fmt, language="en-IN")]

    # Legacy Bulbul v3 flat speaker name rejected explicitly.
    with pytest.raises(ValueError, match="legacy Bulbul v3"):
        BulbulV4TTSAdapter(api_key=FAKE_SARVAM_SECRET, voice_id="shubh")

    # HTTP 401 and 500 never leak API keys or raw provider bodies.
    def auth_error_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text=f"raw_secret_echo={FAKE_SARVAM_SECRET} internal stack trace",
        )

    auth_adapter = BulbulV4TTSAdapter(
        api_key=FAKE_SARVAM_SECRET,
        transport=httpx.MockTransport(auth_error_handler),
    )
    with pytest.raises(TTSSynthesisError) as exc_info:
        _ = [c async for c in auth_adapter.synthesize("May EMI ₹4,500", fmt, language="en-IN")]
    assert exc_info.value.code == "tts_auth_failed"
    assert FAKE_SARVAM_SECRET not in str(exc_info.value)
    assert "internal stack trace" not in str(exc_info.value)

    def server_error_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text=f"upstream boom {FAKE_SARVAM_SECRET}")

    srv_adapter = BulbulV4TTSAdapter(
        api_key=FAKE_SARVAM_SECRET,
        transport=httpx.MockTransport(server_error_handler),
    )
    with pytest.raises(TTSSynthesisError) as srv_exc:
        _ = [c async for c in srv_adapter.synthesize("May EMI ₹4,500", fmt, language="en-IN")]
    assert srv_exc.value.status_code == 503
    assert FAKE_SARVAM_SECRET not in str(srv_exc.value)
    assert "upstream boom" not in str(srv_exc.value)


@pytest.mark.asyncio
async def test_bulbul_v4_cancel_closes_active_stream_and_allows_next_reply() -> None:
    gate = asyncio.Event()
    stream1 = _ChunkedByteStream([b"\x01\x00" * 320, b"\x02\x00" * 320], gate=gate)
    stream2 = _ChunkedByteStream([b"\x03\x00" * 320])
    call_count = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(200, stream=(stream1 if call_count == 1 else stream2))

    adapter = BulbulV4TTSAdapter(
        api_key=FAKE_SARVAM_SECRET,
        transport=httpx.MockTransport(handler),
    )
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)

    received_first: list[bytes] = []

    async def consume_first():
        async for chunk in adapter.synthesize("First reply", fmt, language="en-IN"):
            received_first.append(chunk.pcm_bytes)

    # First frame is held in lookahead pending_frame; cancel while waiting on chunk 2.
    task = asyncio.create_task(consume_first())
    await asyncio.sleep(0.05)
    await adapter.cancel()
    gate.set()
    await task

    assert stream1.closed is True
    assert received_first == []

    # Second synthesis starts cleanly without inheriting cancellation state.
    chunks2 = [c async for c in adapter.synthesize("Second reply", fmt, language="en-IN")]
    assert len(chunks2) == 1
    assert chunks2[0].is_final is True


@pytest.mark.asyncio
async def test_fixture_tts_en_hi_hx_samples_zero_external_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbid_network(*args, **kwargs):
        raise AssertionError(f"Unexpected network call: {args} {kwargs}")

    adapter = FixtureBulbulV4TTSAdapter(duration_ms=80)
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)
    outputs: dict[str, bytes] = {}

    with monkeypatch.context() as mp:
        mp.setattr(socket, "create_connection", forbid_network)
        mp.setattr(socket.socket, "connect", forbid_network)
        for sample in TTS_SAMPLE_REPLIES:
            assert sample.month_token in sample.text
            assert sample.amount_token in sample.text
            chunks = [c async for c in adapter.synthesize(sample.text, fmt, language=sample.language_mode)]
            assert len(chunks) == 4
            assert [c.is_final for c in chunks] == [False, False, False, True]
            assert chunks[0].metadata["fixture"] is True
            assert chunks[0].metadata["char_count"] == len(sample.text)
            assert chunks[0].metadata["language_code"] == sample.sarvam_language_code
            outputs[sample.language_mode] = b"".join(c.pcm_bytes for c in chunks)

    # Distinct pitch/cadence per language mode.
    assert outputs["en-IN"] != outputs["hi-IN"]
    assert outputs["hi-IN"] != outputs["hx-IN"]
    assert outputs["en-IN"] != outputs["hx-IN"]


@pytest.mark.asyncio
async def test_delayed_playback_fixture_separates_received_vs_rendered_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proves request_ms < first_audio_received_ms < first_rendered_ms < final_rendered_ms."""

    def forbid_network(*args, **kwargs):
        raise AssertionError(f"Unexpected network call: {args} {kwargs}")

    clock = ManualClock(start_monotonic_ms=1000.0)

    class _ClockAdvancingDelayedTTS(FixtureBulbulV4TTSAdapter):
        async def synthesize(self, text, audio_format, *, language=None):
            # Simulate 120 ms server synthesis latency before first audio bytes arrive.
            clock.advance_ms(120.0)
            async for chunk in super().synthesize(text, audio_format, language=language):
                yield chunk

    transport = _CapturingTransport()
    orchestrator = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        clock=clock,
        tts_adapter=_ClockAdvancingDelayedTTS(duration_ms=100),
        transport=transport,
    )

    with monkeypatch.context() as mp:
        mp.setattr(socket, "create_connection", forbid_network)
        mp.setattr(socket.socket, "connect", forbid_network)

        await orchestrator.start_session(
            SessionStartRequest(
                type="session.start",
                mode="fixture",
                recording_consent=False,
                audio=AudioFormatRequest(sample_rate_hz=16000, frame_ms=20),
            )
        )
        # Advance 50 ms before operator sends synthesis request.
        clock.advance_ms(50.0)
        sample_en = get_sample_reply("en-IN")
        await orchestrator.synthesize_reply(
            text=sample_en.text,
            language="en-IN",
            wait_for_audio=True,
        )

        # Simulate 250 ms browser buffering delay before AudioWorklet renders first sample.
        clock.advance_ms(250.0)
        gen = transport.frames[0].playback_generation
        turn_id = next(e.turn_id for e in transport.events if e.type == "tts.requested")
        await orchestrator.acknowledge_playback(
            PlaybackAckRequest(
                type="playback.ack",
                turn_id=turn_id,
                playback_generation=gen,
                rendered_sample_offset=320,
                total_rendered_samples=320,
                first_rendered=True,
                is_complete=False,
                client_monotonic_ms=clock.monotonic_ms(),
            )
        )

        # Simulate another 180 ms until final rendered sample completes.
        clock.advance_ms(180.0)
        total_samples = sum(f.sample_count for f in transport.frames)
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
        await orchestrator.end_session(reason="fixture_complete")

    by_type = {e.type: e for e in transport.events}
    req_evt = by_type["tts.requested"]
    recv_evt = by_type["tts.first_audio_received"]
    pb_start = by_type["playback.started"]
    pb_end = by_type["playback.completed"]

    assert req_evt.payload["request_ms"] == 50.0
    assert recv_evt.payload["first_audio_received_ms"] == 170.0
    assert recv_evt.payload["ttfa_ms"] == 120.0
    assert pb_start.payload["first_rendered_ms"] == 420.0
    assert pb_start.payload["receive_to_render_ms"] == 250.0
    assert pb_start.payload["request_to_render_ms"] == 370.0
    assert pb_end.payload["final_rendered_ms"] == 600.0
    assert req_evt.payload["request_ms"] < recv_evt.payload["first_audio_received_ms"]
    assert recv_evt.payload["first_audio_received_ms"] < pb_start.payload["first_rendered_ms"]
    assert pb_start.payload["first_rendered_ms"] < pb_end.payload["final_rendered_ms"]


@pytest.mark.asyncio
async def test_stop_midway_retires_generation_rejects_stale_chunk_and_plays_new_reply() -> None:
    released = asyncio.Event()
    cancelled_runs: list[str] = []

    class _SlowFirstReplyAdapter(FixtureBulbulV4TTSAdapter):
        async def synthesize(self, text, audio_format, *, language=None):
            if "FIRST" in text:
                pcm = synthesize_fixture_speech_pcm(text, sample_rate_hz=16000, duration_ms=100)
                yield (
                    await self._single_chunk(pcm[:640], audio_format, False, text, language)
                )
                try:
                    await asyncio.wait_for(released.wait(), timeout=2.0)
                except TimeoutError:
                    pass
                # Stale chunk emitted after wait — orchestrator must discard it!
                yield (
                    await self._single_chunk(pcm[640:1280], audio_format, True, text, language)
                )
            else:
                async for chunk in super().synthesize(text, audio_format, language=language):
                    yield chunk

        async def _single_chunk(self, pcm_bytes, audio_format, is_final, text, language):
            from app.adapters.protocols import SynthesizedAudioChunk

            return SynthesizedAudioChunk(
                pcm_bytes=pcm_bytes,
                sample_rate_hz=audio_format.sample_rate_hz,
                channels=audio_format.channels,
                encoding=audio_format.encoding,
                is_synthetic=True,
                is_final=is_final,
                voice=self.voice_id,
                provider=self.provider_id,
                metadata={"model": self.model_id, "voice": self.voice_id, "char_count": len(text)},
            )

        async def cancel(self) -> None:
            cancelled_runs.append("cancelled")
            await super().cancel()

    transport = _CapturingTransport()
    orchestrator = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0),
        tts_adapter=_SlowFirstReplyAdapter(duration_ms=40),
        transport=transport,
    )
    await orchestrator.start_session(SessionStartRequest(type="session.start", mode="fixture"))

    # Start Reply 1 (gen 1) and wait until its first frame is emitted.
    await orchestrator.synthesize_reply(text="FIRST slow reply", language="en-IN")
    for _ in range(50):
        if len(transport.frames) >= 1:
            break
        await asyncio.sleep(0.01)
    assert len(transport.frames) == 1
    assert transport.frames[0].playback_generation == 1

    turn1 = next(e.turn_id for e in transport.events if e.type == "tts.requested")
    await orchestrator.acknowledge_playback(
        PlaybackAckRequest(
            type="playback.ack",
            turn_id=turn1,
            playback_generation=1,
            rendered_sample_offset=320,
            total_rendered_samples=320,
            first_rendered=True,
            is_complete=False,
        )
    )

    # Stop midway; retire generation 1.
    cancelled_evt = await orchestrator.cancel_playback(playback_generation=1, reason="operator_stop")
    assert cancelled_evt.payload["cancelled_generation"] == 1
    assert cancelled_evt.payload["min_valid_generation"] == 2
    assert cancelled_evt.payload["final_rendered_sample_offset"] == 320
    assert cancelled_runs

    # Release the delayed stale chunk from gen 1 and send a stale ack for gen 1.
    released.set()
    await asyncio.sleep(0.02)
    stale_ack_events = await orchestrator.acknowledge_playback(
        PlaybackAckRequest(
            type="playback.ack",
            turn_id=turn1,
            playback_generation=1,
            rendered_sample_offset=640,
            total_rendered_samples=640,
            first_rendered=False,
            is_complete=True,
        )
    )
    assert stale_ack_events == []
    assert all(f.playback_generation == 1 for f in transport.frames)
    assert len(transport.frames) == 1  # Stale chunk was NOT forwarded!

    # Start Reply 2 (gen 2) — only gen 2 frames stream.
    await orchestrator.synthesize_reply(text="SECOND clean reply", language="hi-IN", wait_for_audio=True)
    gen2_frames = [f for f in transport.frames if f.playback_generation == 2]
    assert len(gen2_frames) == 2
    assert all(f.direction == AudioDirection.OUTBOUND for f in gen2_frames)
    assert gen2_frames[-1].flags & AudioFrameFlags.END_OF_STREAM

    # Hang-up clears active state cleanly.
    await orchestrator.end_session(reason="hangup")
    assert orchestrator.state == "ended"
    assert orchestrator.active_playback_generation is None


def test_ws_missing_sarvam_key_recoverable_and_mistral_never_substitutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MISTRAL_KEY", FAKE_MISTRAL_SECRET)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_KEY", raising=False)
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")

    app = create_app(settings=Settings(chunk_pacing_ms=0))
    with TestClient(app) as client:
        # /api/tts/status reports bulbul-v4-flash unavailable without leaking any key.
        status_resp = client.get("/api/tts/status", headers={"Origin": ALLOWED_ORIGIN})
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert FAKE_MISTRAL_SECRET not in json.dumps(status_body)
        bulbul_info = next(
            p for p in status_body["providers"] if p["provider_id"] == TTS_PROVIDER_BULBUL
        )
        assert bulbul_info["available"] is False
        assert "SARVAM_API_KEY" in bulbul_info["blocking_reason"]
        assert "MISTRAL_KEY" in bulbul_info["blocking_reason"]

        # session.start explicitly selecting bulbul-v4-flash fails cleanly and frees the lock.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws_fail:
            ws_fail.send_text(
                json.dumps({"type": "session.start", "providers": {"tts": TTS_PROVIDER_BULBUL}})
            )
            err = json.loads(ws_fail.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "missing_credentials"
            assert err["fatal"] is True
        assert client.get("/api/health").json()["active_session"] is False

        # Active local call requesting bulbul-v4-flash emits recoverable error, then fixture works.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(json.dumps({"type": "session.start"}))
            started = json.loads(ws.receive_text())
            assert started["type"] == "session.started"

            ws.send_text(
                json.dumps(
                    {
                        "type": "tts.synthesize",
                        "request_id": "req_missing_key",
                        "provider": TTS_PROVIDER_BULBUL,
                        "language": "en-IN",
                        "text": get_sample_reply("en-IN").text,
                    }
                )
            )
            err_evt = json.loads(ws.receive_text())
            assert err_evt["type"] == "error"
            assert err_evt["source"] == "tts"
            assert err_evt["payload"]["code"] == "missing_credentials"
            assert err_evt["payload"]["recoverable"] is True
            assert err_evt["payload"]["mistral_authorizes_sarvam"] is False
            assert FAKE_MISTRAL_SECRET not in json.dumps(err_evt)

            # Recover on the SAME live session using offline fixture-bulbul-v4!
            ws.send_text(
                json.dumps(
                    {
                        "type": "tts.synthesize",
                        "request_id": "req_fixture_ok",
                        "provider": TTS_PROVIDER_FIXTURE,
                        "language": "hi-IN",
                        "text": get_sample_reply("hi-IN").text,
                    }
                )
            )
            events, frames = _receive_until(ws, "tts.audio_completed")
            types = [e["type"] for e in events]
            assert "tts.requested" in types
            assert "tts.first_audio_received" in types
            assert "tts.audio_started" in types
            assert "tts.audio_completed" in types
            assert len(frames) > 0
            assert all(f.direction == AudioDirection.OUTBOUND for f in frames)

            ws.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
            ended = json.loads(ws.receive_text())
            assert ended["type"] == "session.ended"


def test_tts_status_never_leaks_sarvam_key_and_midstream_failure_is_recoverable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SARVAM_API_KEY", FAKE_SARVAM_SECRET)
    app = create_app(settings=Settings(chunk_pacing_ms=0))
    with TestClient(app) as client:
        status_resp = client.get("/api/tts/status", headers={"Origin": ALLOWED_ORIGIN})
        assert status_resp.status_code == 200
        raw_json = json.dumps(status_resp.json())
        assert FAKE_SARVAM_SECRET not in raw_json
        bulbul_info = next(
            p for p in status_resp.json()["providers"] if p["provider_id"] == TTS_PROVIDER_BULBUL
        )
        assert bulbul_info["available"] is True

    # Mid-stream synthesis failure emits recoverable error event with zero secret echo.
    def failing_factory() -> CallOrchestrator:
        return CallOrchestrator(
            settings=Settings(chunk_pacing_ms=0),
            tts_adapter=FixtureBulbulV4TTSAdapter(
                duration_ms=80,
                fail_after_chunks=1,
                mid_stream_error=TTSSynthesisError(
                    "Simulated upstream disconnect.",
                    code="tts_stream_error",
                    retryable=True,
                ),
            ),
        )

    app_fail = create_app(settings=Settings(chunk_pacing_ms=0), orchestrator_factory=failing_factory)
    with TestClient(app_fail) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(json.dumps({"type": "session.start"}))
            assert json.loads(ws.receive_text())["type"] == "session.started"
            ws.send_text(
                json.dumps(
                    {
                        "type": "tts.synthesize",
                        "text": "May EMI ₹4,500",
                        "language": "en-IN",
                    }
                )
            )
            events, frames = _receive_until(ws, "error")
            assert len(frames) == 1
            err_evt = events[-1]
            assert err_evt["source"] == "tts"
            assert err_evt["payload"]["code"] == "tts_stream_error"
            assert err_evt["payload"]["recoverable"] is True
            assert err_evt["payload"]["frames_sent_before_error"] == 1
            assert "tts.audio_completed" not in [e["type"] for e in events]

            ws.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
            assert json.loads(ws.receive_text())["type"] == "session.ended"
