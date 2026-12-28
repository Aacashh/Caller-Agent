"""Tests for loopback validation, browser Origin rejection, and single live session guard."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.main import create_app

ALLOWED_ORIGIN = "http://127.0.0.1:5173"
DISALLOWED_ORIGIN = "https://evil.example.com"


def test_rejects_non_loopback_host_and_origin_in_settings() -> None:
    with pytest.raises(ValueError, match="non-loopback host"):
        Settings(host="0.0.0.0").validate_loopback()
    with pytest.raises(ValueError, match="non-loopback allowed origin"):
        Settings(allowed_origins=("https://example.com",)).validate_loopback()


def test_http_health_and_origin_guard() -> None:
    app = create_app(settings=Settings())
    with TestClient(app) as client:
        ok = client.get("/api/health", headers={"Origin": ALLOWED_ORIGIN})
        assert ok.status_code == 200
        body = ok.json()
        assert body["status"] == "ok"
        assert body["audio_transient"] is True
        assert body["active_session"] is False
        assert body["providers"]["external_calls_enabled"] is False
        assert body["providers"]["mistral_authorizes_sarvam"] is False

        bad = client.get("/api/health", headers={"Origin": DISALLOWED_ORIGIN})
        assert bad.status_code == 403
        assert bad.json()["error"] == "origin_not_allowed"


def test_websocket_rejects_disallowed_and_missing_origin() -> None:
    app = create_app(settings=Settings())
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/call", headers={"Origin": DISALLOWED_ORIGIN}):
                pass
        assert exc_info.value.code == 1008

        with pytest.raises(WebSocketDisconnect) as exc_missing:
            with client.websocket_connect("/ws/call"):
                pass
        assert exc_missing.value.code == 1008


def test_second_live_session_is_refused_cleanly() -> None:
    app = create_app(settings=Settings(chunk_pacing_ms=0, canned_reply_duration_ms=80))
    start_msg = {
        "type": "session.start",
        "request_id": "s1",
        "audio": {"encoding": "pcm_s16le", "channels": 1, "sample_rate_hz": 16000, "frame_ms": 20},
    }
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws1:
            ws1.send_text(json.dumps(start_msg))
            started = json.loads(ws1.receive_text())
            assert started["type"] == "session.started"

            # Second concurrent live session must be refused with session.rejected + 4409.
            with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws2:
                ws2.send_text(json.dumps({**start_msg, "request_id": "s2"}))
                rejected = json.loads(ws2.receive_text())
                assert rejected["type"] == "session.rejected"
                assert rejected["code"] == "session_already_active"
                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws2.receive_text()
                assert exc_info.value.code == 4409

            # Original session remains healthy and can end cleanly.
            ws1.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
            ended = json.loads(ws1.receive_text())
            assert ended["type"] == "session.ended"
            assert ended["session_id"] == started["session_id"]

        # After hang-up, a new session succeeds without server restart.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws3:
            ws3.send_text(json.dumps({**start_msg, "request_id": "s3"}))
            started_again = json.loads(ws3.receive_text())
            assert started_again["type"] == "session.started"
            assert started_again["session_id"] != started["session_id"]
            ws3.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
            ended_again = json.loads(ws3.receive_text())
            assert ended_again["type"] == "session.ended"


def test_recording_consent_and_bad_format_rejected_explicitly() -> None:
    app = create_app(settings=Settings())
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "recording_consent": True,
                        "audio": {"encoding": "pcm_s16le", "channels": 1, "sample_rate_hz": 16000},
                    }
                )
            )
            err = json.loads(ws.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "session_start_rejected"
            assert err["fatal"] is True

        # Session lock must have been released after the failed start.
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws2:
            ws2.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "audio": {"encoding": "opus", "channels": 1, "sample_rate_hz": 16000},
                    }
                )
            )
            err2 = json.loads(ws2.receive_text())
            assert err2["type"] == "error"
            assert err2["code"] == "unsupported_audio_format"
            assert err2["fatal"] is True

        assert client.get("/api/health").json()["active_session"] is False


def test_unconfigured_provider_and_unsupported_turn_mode_rejected_explicitly() -> None:
    app = create_app(settings=Settings())
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        # Ticket #2: saaras-v4 is now registered; test an unconfigured ID here.
                        "providers": {"stt": "unconfigured-stt-provider"},
                    }
                )
            )
            err = json.loads(ws.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "unsupported_provider"
            assert err["fatal"] is True

        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws2:
            ws2.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        # Ticket #7: shared_vad is now supported; provider_native remains rejected.
                        "providers": {"turn_mode": "provider_native"},
                    }
                )
            )
            err2 = json.loads(ws2.receive_text())
            assert err2["type"] == "error"
            assert err2["code"] == "unsupported_turn_mode"
            assert err2["fatal"] is True

        assert client.get("/api/health").json()["active_session"] is False
