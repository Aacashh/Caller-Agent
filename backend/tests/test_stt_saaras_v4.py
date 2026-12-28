"""Comprehensive offline tests for Sarvam Saaras v4 STT adapter, fixtures, and orchestrator (Ticket #2)."""

from __future__ import annotations

import asyncio
import json
import math
import socket
import struct
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.adapters.stt.audio_convert import (
    Pcm16MonoResampler,
    STTFormatError,
    validate_saaras_audio_format,
)
from app.adapters.stt.fixture_stt import (
    SAARAS_V4_FIXTURES,
    FixtureSaarasV4STTAdapter,
    generate_synthetic_clip_pcm,
)
from app.adapters.stt.saaras_v4 import (
    SAARAS_V4_MODEL,
    STTConfigurationError,
    STTStreamError,
    SaarasV4STTAdapter,
    build_saaras_ws_url,
    detect_script,
)
from app.clock import ManualClock
from app.config import ProviderAvailability, Settings
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    decode_audio_frame,
    encode_audio_frame,
)
from app.contracts.events import SessionStartRequest
from app.contracts.session import AudioFormat, ProviderSelection
from app.main import create_app
from app.observability.event_bus import EventBus
from app.orchestrator.session_manager import CallOrchestrator, UnsupportedSettingError

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


class FakeSarvamWebSocket:
    """In-memory async fake implementing WebSocketLike for offline streaming tests."""

    def __init__(self, scripted_events: list[dict[str, Any]] | None = None, *, fail_on_recv: Exception | None = None) -> None:
        self.sent_messages: list[str | bytes] = []
        self.closed = False
        self._incoming: asyncio.Queue[str | bytes | Exception] = asyncio.Queue()
        self._fail_on_recv = fail_on_recv
        self._scripted_events = list(scripted_events or [])
        self._script_emitted = False

    def enqueue(self, payload: dict[str, Any]) -> None:
        self._incoming.put_nowait(json.dumps(payload))

    def enqueue_error(self, exc: Exception) -> None:
        self._incoming.put_nowait(exc)

    async def send(self, message: str | bytes) -> Any:
        self.sent_messages.append(message)
        if isinstance(message, str):
            parsed = json.loads(message)
            if parsed.get("event") == "speech_end" and not self._script_emitted:
                self._script_emitted = True
                for ev in self._scripted_events:
                    self._incoming.put_nowait(json.dumps(ev))
                if self._fail_on_recv is not None:
                    self._incoming.put_nowait(self._fail_on_recv)

    async def recv(self) -> str | bytes:
        item = await self._incoming.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> Any:
        self.closed = True


def _make_sine_pcm(sample_rate_hz: int, duration_ms: int, freq_hz: float = 300.0) -> bytes:
    samples = max(1, (sample_rate_hz * duration_ms) // 1000)
    buf = bytearray(samples * 2)
    for i in range(samples):
        val = int(round(math.sin(2.0 * math.pi * freq_hz * (i / sample_rate_hz)) * 6000))
        struct.pack_into("<h", buf, i * 2, val)
    return bytes(buf)


def _receive_until(ws, target_event_type: str):
    events: list[dict[str, Any]] = []
    audio_frames = []
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            audio_frames.append(decode_audio_frame(msg["bytes"]))
        elif msg.get("text") is not None:
            parsed = json.loads(msg["text"])
            events.append(parsed)
            if parsed["type"] == target_event_type:
                return events, audio_frames


def test_audio_format_validation_and_single_pass_resample_24k_to_16k() -> None:
    fmt_16 = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)
    assert validate_saaras_audio_format(fmt_16) == (16000, False)

    fmt_24 = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=24000, frame_ms=20)
    assert validate_saaras_audio_format(fmt_24) == (16000, True)

    bad_channels = AudioFormat(encoding="pcm_s16le", channels=2, sample_rate_hz=16000, frame_ms=20)
    with pytest.raises(STTFormatError, match="channel"):
        validate_saaras_audio_format(bad_channels)

    bad_rate = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=48000, frame_ms=20)
    with pytest.raises(STTFormatError, match="sample_rate_hz"):
        validate_saaras_audio_format(bad_rate)

    # 2 chunks x 20 ms @ 24 kHz = 960 input samples -> exactly 640 output samples @ 16 kHz.
    resampler = Pcm16MonoResampler(24000, 16000)
    chunk1 = _make_sine_pcm(24000, 20)
    chunk2 = _make_sine_pcm(24000, 20)
    out1 = resampler.convert(chunk1)
    out2 = resampler.convert(chunk2)
    assert resampler.input_samples == 960
    assert resampler.output_samples == 640
    assert len(out1) == 320 * 2
    assert len(out2) == 320 * 2
    assert resampler.conversion_count == 2

    # Passthrough makes zero resampling passes.
    passthrough = Pcm16MonoResampler(16000, 16000)
    src = _make_sine_pcm(16000, 20)
    assert passthrough.convert(src) == src
    assert passthrough.conversion_count == 0


def test_model_mode_and_missing_sarvam_key_validation_never_uses_mistral(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)
    # Even if MISTRAL_KEY is set, it MUST NOT authenticate Sarvam or leak into error text.
    fake_mistral_secret = "mistral-fake-secret-value-999999"
    monkeypatch.setenv("MISTRAL_KEY", fake_mistral_secret)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)

    bad_model = SaarasV4STTAdapter(api_key="dummy-test-key", model="saaras:v3")
    with pytest.raises(STTConfigurationError) as exc_model:
        bad_model.validate_before_connect(fmt)
    assert exc_model.value.code == "invalid_stt_model"

    bad_mode = SaarasV4STTAdapter(api_key="dummy-test-key", mode="unsupported_mode")
    with pytest.raises(STTConfigurationError) as exc_mode:
        bad_mode.validate_before_connect(fmt)
    assert exc_mode.value.code == "invalid_stt_mode"

    missing_key = SaarasV4STTAdapter(api_key_loader=lambda: None)
    with pytest.raises(STTConfigurationError) as exc_key:
        missing_key.validate_before_connect(fmt)
    assert exc_key.value.code == "missing_sarvam_api_key"
    assert "MISTRAL_KEY cannot authenticate Sarvam" in exc_key.value.message
    assert fake_mistral_secret not in exc_key.value.message

    # WebSocket URL must never contain API credentials.
    url = build_saaras_ws_url(model=SAARAS_V4_MODEL, mode="codemix", language_code="auto", sample_rate_hz=16000)
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    assert parsed.scheme == "wss"
    assert parsed.netloc == "api.sarvam.ai"
    assert parsed.path == "/speech-to-text-realtime/ws"
    assert qs["model"] == ["saaras:v4"]
    assert qs["mode"] == ["codemix"]
    assert qs["endpointing"] == ["manual"]
    assert "key" not in url.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lang", "expected_script", "partial_text", "final_text"),
    [
        ("en-IN", "latin", "I meant May...", "I meant May, not June — my May EMI was debited."),
        ("hi-IN", "devanagari", "मैं जून...", "मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।"),
        ("hi-IN", "mixed", "Nahi, May wali...", "Nahi, May wali EMI, June nahi — मेरा debit हो गया है।"),
    ],
)
async def test_saaras_v4_streaming_preserves_scripts_timing_and_single_final(
    lang: str,
    expected_script: str,
    partial_text: str,
    final_text: str,
) -> None:
    clock = ManualClock(start_monotonic_ms=500.0)
    captured: dict[str, Any] = {}
    fake_ws = FakeSarvamWebSocket(
        scripted_events=[
            # First final (authoritative)
            {
                "event": "transcript.final",
                ("text" if lang == "hi-IN" else "transcript"): final_text,
                "language_code": lang,
                "audio_duration_s": 0.48,
            },
            # Duplicate final (MUST be ignored idempotently)
            {
                "event": "transcript.final",
                "transcript": "SHOULD BE IGNORED DUPLICATE",
                "language_code": lang,
                "audio_duration_s": 9.99,
            },
        ]
    )

    async def fake_connector(url: str, headers: dict[str, str]):
        captured["url"] = url
        captured["headers"] = headers
        return fake_ws

    adapter = SaarasV4STTAdapter(
        api_key="test-sarvam-placeholder-key",
        model="saaras:v4",
        mode="codemix",
        language_code="auto",
        ws_connector=fake_connector,
        clock=clock,
    )
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=24000, frame_ms=20)
    await adapter.start_turn("sess_1", "turn_0001", fmt)

    assert captured["headers"] == {"Api-Subscription-Key": "test-sarvam-placeholder-key"}
    assert "test-sarvam-placeholder-key" not in captured["url"]
    assert "sample_rate=16000" in captured["url"]
    assert "mode=codemix" in captured["url"]

    # Enqueue session.begin + partial before pushing audio chunks.
    fake_ws.enqueue({"event": "session.begin", "request_id": "req_1"})
    fake_ws.enqueue({"event": "transcript.partial", ("text" if lang == "hi-IN" else "transcript"): partial_text, "language_code": lang})
    clock.advance_ms(40.0)
    partials = await adapter.push_audio(_make_sine_pcm(24000, 20), 0)
    await asyncio.sleep(0)
    if not partials:
        partials = await adapter.push_audio(_make_sine_pcm(24000, 20), 480)

    assert len(partials) == 1
    assert partials[0].is_final is False
    assert partials[0].text == partial_text
    assert partials[0].metadata["first_partial_ms"] == 40.0
    assert partials[0].metadata["audio_converted"] is True
    assert partials[0].metadata["wire_sample_rate_hz"] == 16000

    clock.advance_ms(80.0)
    final = await adapter.end_turn()
    # Second end_turn call must return the exact same finalized result (idempotent).
    final_again = await adapter.end_turn()
    assert final_again == final

    assert final.is_final is True
    assert final.text == final_text
    assert "SHOULD BE IGNORED" not in (final.text or "")
    assert final.language == lang
    assert detect_script(final.text or "") == expected_script
    assert final.metadata["script"] == expected_script
    assert final.metadata["first_partial_ms"] == 40.0
    assert final.metadata["final_ms"] == 120.0
    assert final.billable_audio_ms == 480.0
    assert final.metadata["billable_duration_source"] == "provider_reported"
    assert final.metadata["input_sample_rate_hz"] == 24000
    assert final.metadata["wire_sample_rate_hz"] == 16000
    assert final.metadata["resampler_passes"] >= 1
    assert fake_ws.closed is True

    control_events = [json.loads(m)["event"] for m in fake_ws.sent_messages if isinstance(m, str)]
    assert control_events == ["speech_start", "speech_end", "flush"]
    binary_frames = [m for m in fake_ws.sent_messages if isinstance(m, bytes)]
    assert binary_frames
    # Each 20 ms @ 24 kHz chunk (480 samples) resamples to 320 samples (640 bytes) @ 16 kHz.
    assert len(binary_frames[0]) == 640


@pytest.mark.asyncio
async def test_saaras_v4_sanitizes_provider_errors_and_disconnects() -> None:
    secret_payload = "INTERNAL_PROVIDER_SECRET_TOKEN_XYZ"
    fake_ws = FakeSarvamWebSocket(
        scripted_events=[
            {"event": "error", "code": 401, "message": f"Invalid key {secret_payload}"}
        ]
    )

    async def fake_connector(url: str, headers: dict[str, str]):
        _ = (url, headers)
        return fake_ws

    adapter = SaarasV4STTAdapter(
        api_key="test-placeholder",
        ws_connector=fake_connector,
        clock=ManualClock(),
    )
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)
    await adapter.start_turn("sess_err", "turn_0001", fmt)
    with pytest.raises(STTStreamError) as exc_info:
        await adapter.end_turn()
    assert exc_info.value.code == "stt_auth_failed"
    assert secret_payload not in exc_info.value.message
    assert fake_ws.closed is True

    # Unexpected socket disconnect during push/end yields sanitized stt_disconnected error.
    drop_ws = FakeSarvamWebSocket(fail_on_recv=ConnectionResetError(f"boom {secret_payload}"))

    async def drop_connector(url: str, headers: dict[str, str]):
        _ = (url, headers)
        return drop_ws

    drop_adapter = SaarasV4STTAdapter(
        api_key="test-placeholder",
        ws_connector=drop_connector,
        clock=ManualClock(),
    )
    await drop_adapter.start_turn("sess_drop", "turn_0001", fmt)
    with pytest.raises(STTStreamError) as drop_exc:
        await drop_adapter.end_turn()
    assert drop_exc.value.code == "stt_disconnected"
    assert secret_payload not in drop_exc.value.message


@pytest.mark.asyncio
async def test_saaras_v4_cancels_cleanly_so_late_events_cannot_leak_into_next_turn() -> None:
    ws_turn_1 = FakeSarvamWebSocket()
    ws_turn_2 = FakeSarvamWebSocket(
        scripted_events=[
            {"event": "transcript.final", "transcript": "Second call May EMI", "language_code": "en-IN"}
        ]
    )
    sockets = [ws_turn_1, ws_turn_2]

    async def fake_connector(url: str, headers: dict[str, str]):
        _ = (url, headers)
        return sockets.pop(0)

    adapter = SaarasV4STTAdapter(api_key="test-placeholder", ws_connector=fake_connector, clock=ManualClock())
    fmt = AudioFormat(encoding="pcm_s16le", channels=1, sample_rate_hz=16000, frame_ms=20)

    await adapter.start_turn("sess_old", "turn_0001", fmt)
    await adapter.cancel()
    assert ws_turn_1.closed is True
    # Late message injected into closed/cancelled socket must never affect turn 2.
    ws_turn_1.enqueue({"event": "transcript.partial", "transcript": "STALE_FROM_OLD_SESSION"})
    ws_turn_1.enqueue({"event": "transcript.final", "transcript": "STALE_FINAL_FROM_OLD_SESSION"})

    await adapter.start_turn("sess_new", "turn_0001", fmt)
    result = await adapter.end_turn()
    assert result.text == "Second call May EMI"


@pytest.mark.asyncio
async def test_orchestrator_idempotent_final_and_unavailable_partials_and_disconnect() -> None:
    bus = EventBus()
    clock = ManualClock()
    adapter = FixtureSaarasV4STTAdapter.from_fixture_id(
        "emi-en", partials_enabled=False, clock=clock
    )
    orch = CallOrchestrator(clock=clock, event_bus=bus, stt_adapter=adapter)
    await orch.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(stt="fixture-saaras-v4", turn_mode="manual_test"),
            fixture_id="emi-en",
        )
    )
    await orch.start_turn(turn_id="turn_0001")
    pcm = generate_synthetic_clip_pcm(SAARAS_V4_FIXTURES["emi-en"], 16000)
    frame = AudioFrame(
        direction=AudioDirection.INBOUND,
        sequence=1,
        playback_generation=0,
        sample_offset=0,
        payload=pcm[:640],
        flags=AudioFrameFlags.SYNTHETIC,
    )
    await orch.push_inbound_audio(frame)
    await orch.end_turn(turn_id="turn_0001", wait_for_audio=True)
    # Repeated finalization for the same turn_id must emit zero additional stt.final events.
    dup = await orch.end_turn(turn_id="turn_0001", wait_for_audio=True)
    assert dup == []
    await orch.end_session()

    assert len([e for e in bus.history if e.type == "stt.partials_unavailable"]) == 1
    assert len([e for e in bus.history if e.type == "stt.partial"]) == 0
    finals = [e for e in bus.history if e.type == "stt.final"]
    assert len(finals) == 1
    assert finals[0].payload["partials_available"] is False
    assert finals[0].payload["metadata"]["partials_status"] == "unavailable"

    # Simulated disconnect mid-turn produces visible recoverable error without crashing session.
    bus2 = EventBus()
    drop_adapter = FixtureSaarasV4STTAdapter.from_fixture_id(
        "emi-hx", simulate_disconnect_after_chunks=1, clock=clock
    )
    orch2 = CallOrchestrator(clock=clock, event_bus=bus2, stt_adapter=drop_adapter)
    await orch2.start_session(
        SessionStartRequest(
            type="session.start",
            mode="fixture",
            providers=ProviderSelection(stt="fixture-saaras-v4"),
        )
    )
    await orch2.start_turn(turn_id="turn_0001")
    ingest = await orch2.push_inbound_audio(frame)
    assert ingest.accepted is True
    assert ingest.error_code == "stt_disconnected"
    await orch2.end_turn(turn_id="turn_0001", wait_for_audio=True)
    await orch2.end_session()

    stt_errors = [e for e in bus2.history if e.source == "stt" and e.type == "error"]
    assert len(stt_errors) == 1
    assert stt_errors[0].payload["recoverable"] is True
    final_after_err = next(e for e in bus2.history if e.type == "stt.final")
    assert final_after_err.evidence_type == "unavailable"
    assert final_after_err.payload["metadata"]["disconnected"] is True


def test_websocket_fixture_saaras_v4_en_hi_hx_offline_and_missing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_KEY", raising=False)
    monkeypatch.setenv("MISTRAL_KEY", "mistral-should-not-auth-sarvam-123456")

    def forbid_network(*args, **kwargs):
        raise AssertionError(f"Unexpected external network attempt: {args} {kwargs}")

    settings = Settings(
        chunk_pacing_ms=0,
        canned_reply_duration_ms=40,
        provider_availability=ProviderAvailability(
            mistral_key_present=True,
            sarvam_key_present=False,
            external_calls_enabled=False,
            mistral_authorizes_sarvam=False,
        ),
    )
    app = create_app(settings=settings, clock=ManualClock())

    with TestClient(app) as client:
        catalog = client.get("/api/stt/catalog", headers={"Origin": ALLOWED_ORIGIN}).json()
        assert catalog["sarvam_key_present"] is False
        assert catalog["mistral_authorizes_sarvam"] is False
        assert len(catalog["fixtures"]) == 3
        assert "mistral-should-not-auth-sarvam" not in json.dumps(catalog)

        # Selecting live saaras-v4 without SARVAM_API_KEY returns explicit recoverable blocker.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "providers": {"stt": "saaras-v4", "turn_mode": "manual_test"},
                    }
                )
            )
            err = json.loads(ws.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "missing_sarvam_api_key"
            assert "MISTRAL_KEY cannot authenticate Sarvam" in err["message"]
            assert "mistral-should-not-auth-sarvam" not in err["message"]

        # Run all 3 offline fixture clips (EN, HI, HX) over /ws/call with sockets blocked.
        with monkeypatch.context() as mp:
            mp.setattr(socket, "create_connection", forbid_network)
            for fixture_id, clip in SAARAS_V4_FIXTURES.items():
                with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
                    ws.send_text(
                        json.dumps(
                            {
                                "type": "session.start",
                                "mode": "fixture",
                                "fixture_id": fixture_id,
                                "providers": {
                                    "stt": "fixture-saaras-v4",
                                    "stt_mode": "codemix",
                                    "turn_mode": "manual_test",
                                },
                                "audio": {
                                    "encoding": "pcm_s16le",
                                    "channels": 1,
                                    "sample_rate_hz": 16000,
                                    "frame_ms": 20,
                                },
                            }
                        )
                    )
                    started = json.loads(ws.receive_text())
                    assert started["type"] == "session.started"
                    assert started["payload"]["providers"]["stt"] == "fixture-saaras-v4"
                    assert started["payload"]["capabilities"]["partial_transcripts"] is True

                    pcm = generate_synthetic_clip_pcm(clip, 16000)
                    for idx in range(0, len(pcm), 640):
                        seq = (idx // 640) + 1
                        frame = AudioFrame(
                            direction=AudioDirection.INBOUND,
                            sequence=seq,
                            playback_generation=0,
                            sample_offset=(idx // 2),
                            payload=pcm[idx : idx + 640],
                            flags=AudioFrameFlags.SYNTHETIC,
                        )
                        ws.send_bytes(encode_audio_frame(frame))

                    ws.send_text(json.dumps({"type": "turn.end"}))
                    events, outbound = _receive_until(ws, "tts.audio_completed")
                    partials = [e for e in events if e["type"] == "stt.partial"]
                    finals = [e for e in events if e["type"] == "stt.final"]
                    replies = [e for e in events if e["type"] == "llm.reply_text"]
                    assert len(partials) == len(clip.partial_texts)
                    assert len(finals) == 1
                    assert finals[0]["payload"]["text"] == clip.final_text
                    assert finals[0]["language"] == clip.language_code
                    assert finals[0]["payload"]["metadata"]["fixture"] is True
                    assert finals[0]["payload"]["metadata"]["script"] == clip.script
                    assert finals[0]["payload"]["billable_audio_ms"] == float(clip.duration_ms)
                    # Canned reply from #1 stays intact.
                    assert len(replies) == 1
                    assert replies[0]["payload"]["provider"] == "canned-local"
                    assert len(outbound) == 2

                    ws.send_text(json.dumps({"type": "session.end", "reason": "fixture_complete"}))
                    ended = json.loads(ws.receive_text())
                    assert ended["type"] == "session.ended"
