"""Synthetic voice tuning and streaming contracts."""
import asyncio
from threading import Event
import pytest
from fastapi.testclient import TestClient

from app.adapters.tts.controls import validate_controls
from app.adapters.tts import local_pocket
from app.adapters.tts.registry import build_tts_adapter
from app.config import Settings
from app.contracts.session import AudioFormat
from app.main import create_app


@pytest.mark.parametrize(("model", "options"), [
    ("local-kokoro", {"speed": 0}),
    ("local-dhvaani", {"steps": 4.5}),
    ("local-dhvaani", {"guidance": 5.0}),
    ("local-piper", {"temperature": .4}),
    ("local-pocket-indian-english", {"steps": 1.2}),
    ("local-kokoro", {"english_voice": "../voice"}),
    ("bulbul-v4-flash", {"pitch": .8}),
    ("voxtral-mini-tts-3-1", {"voice": "unknown"}),
])
def test_voice_rejects_invalid(model, options):
    with pytest.raises(ValueError):
        validate_controls(model, options)


def test_voice_handshake_and_options(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_PIPER_DIR", str(tmp_path))
    monkeypatch.setattr("app.adapters.tts.local_piper.local_piper_blocker", lambda path: None)
    with TestClient(create_app(settings=Settings())) as client:
        controls = client.get("/api/health").json()["voice_controls"]
        assert "temperature" in controls["local-pocket-indian-english"]
        assert "temperature" not in controls["local-piper"]
        for speed in (1.2, 100):
            with client.websocket_connect("/ws/call", headers={"Origin":"http://127.0.0.1:5173"}) as ws:
                ws.send_json({"type":"session.start","providers":{"tts":"local-piper","voice_settings":{"speed":speed}}})
                event = ws.receive_json()
                if speed == 100:
                    assert event["code"] == "unsupported_provider"
                else:
                    assert event["payload"]["voice_settings"] == {"speed":speed}
                    ws.send_json({"type":"session.end","reason":"hangup"})
                    assert ws.receive_json()["type"] == "session.ended"
    adapter = build_tts_adapter("local-piper", settings=Settings(), controls={"speed":1.2})
    assert adapter.options["length_scale"] == pytest.approx(1/1.2)


@pytest.mark.asyncio
async def test_pocket_native_stream_does_not_wait_for_end(monkeypatch, tmp_path):
    gate = Event()

    class Fake:
        sample_rate = 24000

        def generate_audio_stream(self, state, piece, *, stop):
            assert self.temp == .45 and self.sampler_decode_steps == 2
            yield object()
            assert gate.wait(3)
            yield object()

    monkeypatch.setattr(local_pocket, "_load_voice", lambda _: (Fake(), {}))
    monkeypatch.setattr(local_pocket, "local_pocket_blocker", lambda _: None)
    monkeypatch.setattr(local_pocket, "float_audio_to_pcm", lambda _: bytes(1920))
    adapter = local_pocket.LocalPocketTTSAdapter(str(tmp_path), temperature=.45, steps=2)
    stream = adapter.synthesize("Hello.", AudioFormat(sample_rate_hz=24000))
    assert not (await asyncio.wait_for(anext(stream), 2)).is_final
    gate.set()
    rest = [c async for c in stream]
    assert [c.is_final for c in rest] == [False, False, True]
