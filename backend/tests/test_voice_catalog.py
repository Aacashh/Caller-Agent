"""Public routing, usage snapshots, redaction and mixed-currency history."""
import json
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, load_settings
from app.main import create_app
from app.observability.cost_tracker import compute_overall_summary, compute_session_usage_and_cost
from app.observability.redaction_guard import sanitize_payload_deep
from app.voice_catalog import MODELS, PIPELINES

ORIGIN = {"Origin": "http://127.0.0.1:5173"}


@pytest.mark.parametrize("preset", ["mistral-voice", "mistral-realtime"])
def test_live_preset_handshake_and_missing_key(preset, monkeypatch):
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("MISTRAL_KEY", raising=False)
    monkeypatch.setenv("SARVAM_API_KEY", "only-for-sarvam")
    start = {"type": "session.start", "providers": {"preset_id": preset, "simulation_acknowledged": True}}
    with TestClient(create_app(settings=Settings())) as client:
        with client.websocket_connect("/ws/call", headers=ORIGIN) as ws:
            ws.send_json(start)
            assert ws.receive_json()["code"] == "missing_mistral_api_key"
    monkeypatch.setenv("MISTRAL_KEY", "mock-mistral-key-not-a-secret")
    settings = Settings(provider_availability=load_settings().provider_availability)
    with TestClient(create_app(settings=settings)) as client:
        catalog = client.get("/api/voice/presets").json()
        assert "mock-mistral" not in json.dumps(catalog)
        assert next(p for p in catalog["presets"] if p["preset_id"] == preset)["ready"]
        with client.websocket_connect("/ws/call", headers=ORIGIN) as ws:
            ws.send_json(start)
            event = ws.receive_json()
            p = event["payload"]
            assert p["run_kind"] == "live"
            assert p["approved_providers"] == PIPELINES[preset][1:]
            assert p["capabilities"]["external_egress"] and p["capabilities"]["streaming_tts"]
            assert p["capabilities"]["partial_transcripts"] == (preset == "mistral-realtime")
            assert p["capabilities"]["tool_calling"]
            assert sanitize_payload_deep(p)["providers"] == p["providers"]
            ws.send_json({"type": "session.end", "reason": "hangup"})
            assert ws.receive_json()["type"] == "session.ended"


def test_unavailable_local_stage_is_blocked_before_microphone(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_KOKORO_DIR", str(tmp_path))
    with TestClient(create_app(settings=Settings())) as client:
        assert client.get("/api/health").json()["model_blockers"]["local-kokoro"]
        with client.websocket_connect("/ws/call", headers=ORIGIN) as ws:
            ws.send_json({"type": "session.start", "providers": {"tts": "local-kokoro"}})
            assert ws.receive_json()["code"] == "local_model_unavailable"


def test_redacted_mixed_call_uses_pinned_rates_and_mean_latency():
    events = [
        {"type": "session.started", "payload": {
            "providers": {"stt": "saaras-v4", "llm": "mistral-5-0-flash", "tts": "voxtral-mini-tts-3-1"},
            "pricing": {"tts": dict(MODELS["voxtral-mini-tts-3-1"], rate=0.014)},
        }},
        {"type": "stt.final", "payload": {"billable_audio_ms": 60000, "finalize_ms": 140}},
        {"type": "llm.reply_text", "payload": {
            "llm_usage": {"prompt": 1000000, "cached": 200000, "completion": 500000}, "dialogue_ms": 350}},
        {"type": "tts.requested", "payload": {"tts_char_count": 1000}},
        {"type": "tts.first_audio_received", "payload": {"ttfa_ms": 200}},
        *[{"type": "playback.started", "payload": {"speech_end_to_first_rendered_audio_ms": ms}}
          for ms in (780, 820)],
    ]
    usage = compute_session_usage_and_cost(sanitize_payload_deep(events))
    assert usage["cost_inr"]["total"] == .49
    assert usage["cost_usd"]["total"] == pytest.approx(.168 + .005 + .3 + .014)
    assert usage["latency_ms"] == {"stt": 140, "llm": 350, "tts": 200, "playback": 800}
    summary = compute_overall_summary([{"usage_summary": usage}])
    assert summary["total_cost_inr"] == .49 and summary["total_cost_usd"] == .487
    assert sanitize_payload_deep("mistral-live-secret-12345") == "[REDACTED]"
