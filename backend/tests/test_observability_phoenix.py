"""Tests for Ticket #5: SQLite persistence, redaction, OTLP/Phoenix export, outage retry, and APIs."""

from __future__ import annotations

import json
import socket
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.clock import ManualClock
from app.config import Settings
from app.contracts.events import CallEvent
from app.fixtures.deterministic_driver import DeterministicCallDriver
from app.main import create_app
from app.observability.event_bus import EventBus
from app.observability.phoenix_exporter import PhoenixExporter
from app.observability.phoenix_process import (
    PhoenixProcessManager,
    _sanitized_child_env,
    is_phoenix_installed,
)
from app.observability.redaction_guard import sanitize_error_message
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore
from app.observability.trace_ids import derive_span_id, derive_trace_id

ALLOWED_ORIGIN = "http://127.0.0.1:5173"
FAKE_API_KEY = "sk-fake-secret-9876543210abcdef"
FAKE_SARVAM_KEY = "srv_fake_secret_1122334455"
FAKE_BEARER = "eyFakeBearerToken.123456.abcdef"
FAKE_OTP = "482910"
FAKE_OTP_ALT = "739154"
FAKE_ACCOUNT = "123456789012"


def _get_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _LocalOTLPCollector:
    """Loopback-only OTLP/HTTP JSON stub mimicking Arize Phoenix /v1/traces and /healthz."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.received_payloads: list[dict[str, Any]] = []
        self.received_raw: list[str] = []
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/healthz":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"OK")
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/v1/traces":
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                with parent._lock:
                    parent.received_raw.append(raw)
                    parent.received_payloads.append(json.loads(raw))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def all_spans(self) -> list[dict[str, Any]]:
        spans: list[dict[str, Any]] = []
        for body in self.received_payloads:
            for rs in body.get("resourceSpans", []):
                for ss in rs.get("scopeSpans", []):
                    spans.extend(ss.get("spans", []))
        return spans


def _assert_no_secrets(blob: str) -> None:
    for secret in (
        FAKE_API_KEY,
        FAKE_SARVAM_KEY,
        FAKE_BEARER,
        FAKE_OTP,
        FAKE_OTP_ALT,
        FAKE_ACCOUNT,
        "SUPER_SECRET_RAW_AUDIO",
    ):
        assert secret not in blob, f"Sensitive fixture leaked: {secret}"


@pytest.mark.asyncio
async def test_sqlite_sink_persists_deterministic_driver_ordered_with_stable_trace_ids(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "obs.sqlite3"
    store = SQLiteEventStore(db_path, phoenix_base_url="http://127.0.0.1:6006")
    sink = SQLiteEventSink(store)

    try:
        driver = DeterministicCallDriver(clock=ManualClock(start_monotonic_ms=1000.0))
        result = await driver.run()
        # Feed every event (plus a duplicate replay of event 1) into SQLiteEventSink.
        for ev in result.events:
            await sink.handle_event(ev)
        await sink.handle_event(result.events[0])

        sessions = store.list_sessions()
        assert len(sessions) == 1
        assert sessions[0]["session_id"] == result.session_id
        assert sessions[0]["event_count"] == len(result.events)
        assert sessions[0]["turn_count"] == 1
        assert sessions[0]["status"] == "ended"

        persisted = store.get_session_events(result.session_id)
        assert len(persisted) == len(result.events)
        assert [e["sequence"] for e in persisted] == list(range(1, len(result.events) + 1))

        # Verify W3C trace/span IDs are valid hex and turn events share one trace_id.
        turn_events = [e for e in persisted if e["turn_id"] == "turn_0001"]
        expected_trace = derive_trace_id(result.session_id, "turn_0001")
        assert len(expected_trace) == 32
        assert all(e["trace_id"] == expected_trace for e in turn_events)
        assert all(len(e["span_id"]) == 16 for e in persisted)

        # Verify waterfall preserves overlapping intervals, first rendered marker, and Phoenix link.
        wf = store.get_turn_waterfall(result.session_id, "turn_0001")
        assert wf is not None
        assert wf["trace_id"] == expected_trace
        assert wf["phoenix_trace_url"] == f"http://127.0.0.1:6006/redirects/traces/{expected_trace}"
        assert wf["first_rendered_offset_ms"] == 205.0
        assert wf["evidence_counts"]["observed"] > 0
        assert wf["evidence_counts"]["inferred"] == 2  # two stt.partial events

        by_type = {s["type"]: s for s in wf["spans"]}
        assert by_type["turn.audio_started"]["start_ms"] == 50.0
        assert by_type["turn.audio_started"]["end_ms"] == 190.0
        # Partial STT overlaps audio capture.
        assert by_type["stt.partial"]["start_ms"] < by_type["turn.audio_started"]["end_ms"]
        assert by_type["playback.started"]["is_first_rendered_marker"] is True
        assert by_type["playback.started"]["end_ms"] == 305.0
    finally:
        store.close()


@pytest.mark.asyncio
async def test_secret_otp_and_raw_audio_redacted_across_sqlite_otlp_and_http_api(
    tmp_path: Path,
) -> None:
    port = _get_free_loopback_port()
    collector = _LocalOTLPCollector(port)
    collector.start()
    db_path = tmp_path / "secret_check.sqlite3"
    phoenix_url = f"http://127.0.0.1:{port}"
    settings = Settings(
        observability_db_path=str(db_path),
        phoenix_collector_url=phoenix_url,
        phoenix_export_enabled=True,
        trace_ids_enabled=True,
    )
    app = create_app(settings=settings)
    try:
        with TestClient(app) as client:
            bus: EventBus = app.state.event_bus
            sid = "sess_redact_001"
            events = [
                CallEvent(
                    event_id="evt_r1",
                    session_id=sid,
                    sequence=1,
                    monotonic_offset_ms=0.0,
                    wall_time_iso="2026-12-23T12:00:00.000Z",
                    source="orchestrator",
                    type="session.started",
                    payload={
                        "mode": "fixture",
                        "api_key": FAKE_API_KEY,
                        "audio_base64": "SUPER_SECRET_RAW_AUDIO",
                        "raw_audio": b"SUPER_SECRET_RAW_AUDIO",
                    },
                ),
                CallEvent(
                    event_id="evt_r2",
                    session_id=sid,
                    sequence=2,
                    turn_id="turn_0001",
                    monotonic_offset_ms=10.0,
                    wall_time_iso="2026-12-23T12:00:00.010Z",
                    source="client",
                    type="turn.input_text",
                    payload={
                        "text": f"My fake OTP is {FAKE_OTP}, Authorization Bearer {FAKE_BEARER}, account {FAKE_ACCOUNT}",
                        "authorization": f"Bearer {FAKE_BEARER}",
                    },
                ),
                CallEvent(
                    event_id="evt_r3",
                    session_id=sid,
                    sequence=3,
                    turn_id="turn_0001",
                    parent_event_id="evt_r2",
                    monotonic_offset_ms=25.0,
                    wall_time_iso="2026-12-23T12:00:00.025Z",
                    source="llm",
                    type="error",
                    payload={
                        "message": f"Auth failed with SARVAM_API_KEY={FAKE_SARVAM_KEY} and key {FAKE_API_KEY} otp: {FAKE_OTP_ALT}",
                        "otp": FAKE_OTP,
                    },
                ),
                CallEvent(
                    event_id="evt_r4",
                    session_id=sid,
                    sequence=4,
                    monotonic_offset_ms=40.0,
                    wall_time_iso="2026-12-23T12:00:00.040Z",
                    source="orchestrator",
                    type="session.ended",
                    payload={"reason": "done"},
                ),
            ]
            for ev in events:
                await bus.publish(ev)

            exporter: PhoenixExporter = app.state.phoenix_exporter
            await exporter.flush(ignore_backoff=True)

            # 1. Verify raw SQLite rows contain zero secrets/OTPs/raw audio.
            conn = sqlite3.connect(str(db_path))
            try:
                for table in ("sessions", "events", "export_queue"):
                    rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                    _assert_no_secrets(json.dumps(rows))
            finally:
                conn.close()

            # 2. Verify exported OTLP HTTP payloads contain zero secrets/OTPs/raw audio.
            assert len(collector.received_raw) >= 1
            for raw_otlp in collector.received_raw:
                _assert_no_secrets(raw_otlp)

            # 3. Verify every HTTP history/health API response contains zero secrets/OTPs.
            for path in (
                "/api/observability/health",
                "/api/observability/sessions",
                f"/api/observability/sessions/{sid}",
                f"/api/observability/sessions/{sid}/turns/turn_0001",
            ):
                resp = client.get(path, headers={"Origin": ALLOWED_ORIGIN})
                assert resp.status_code == 200
                _assert_no_secrets(resp.text)

            # 4. Also verify raw SQLite DB file bytes do not contain secrets.
            raw_db_bytes = db_path.read_bytes().decode("latin-1", errors="ignore")
            _assert_no_secrets(raw_db_bytes)

            # 5. Verify sanitize_error_message scrubs credentials too.
            cleaned_err = sanitize_error_message(
                f"HTTPError Bearer {FAKE_BEARER} api_key={FAKE_API_KEY} otp {FAKE_OTP}"
            )
            assert cleaned_err is not None
            _assert_no_secrets(cleaned_err)
    finally:
        collector.stop()


@pytest.mark.asyncio
async def test_phoenix_outage_resilience_and_exactly_once_export_on_recovery(
    tmp_path: Path,
) -> None:
    # Reserve a closed loopback port so Phoenix is strictly unavailable during the call.
    port = _get_free_loopback_port()
    phoenix_url = f"http://127.0.0.1:{port}"
    db_path = tmp_path / "outage.sqlite3"
    clock = ManualClock()
    settings = Settings(
        chunk_pacing_ms=0,
        canned_reply_duration_ms=40,
        observability_db_path=str(db_path),
        phoenix_collector_url=phoenix_url,
        phoenix_export_enabled=True,
        trace_ids_enabled=True,
    )
    app = create_app(settings=settings, clock=clock)
    collector: _LocalOTLPCollector | None = None

    try:
        with TestClient(app) as client:
            # Phoenix is offline during the entire live call and playback.
            with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
                ws.send_text(json.dumps({"type": "session.start"}))
                started = json.loads(ws.receive_text())
                sid = started["session_id"]
                assert started["payload"]["capabilities"]["phoenix_export"] is True
                assert started["trace_id"] is not None
                assert len(started["trace_id"]) == 32

                clock.advance_ms(20.0)
                ws.send_text(json.dumps({"type": "turn.text", "text": "May EMI status check"}))
                turn_events: list[dict[str, Any]] = []
                while True:
                    msg = ws.receive()
                    if msg.get("text"):
                        ev = json.loads(msg["text"])
                        turn_events.append(ev)
                        if ev["type"] == "tts.audio_completed":
                            break
                turn_id = turn_events[0]["turn_id"]
                ws_trace_id = turn_events[0]["trace_id"]
                assert ws_trace_id == derive_trace_id(sid, turn_id)

                clock.advance_ms(30.0)
                ws.send_text(
                    json.dumps(
                        {
                            "type": "playback.ack",
                            "turn_id": turn_id,
                            "playback_generation": 1,
                            "rendered_sample_offset": 640,
                            "total_rendered_samples": 640,
                            "first_rendered": True,
                            "is_complete": True,
                        }
                    )
                )
                pb1 = json.loads(ws.receive_text())
                pb2 = json.loads(ws.receive_text())
                assert {pb1["type"], pb2["type"]} == {"playback.started", "playback.completed"}

                clock.advance_ms(10.0)
                ws.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
                ended = json.loads(ws.receive_text())
                assert ended["type"] == "session.ended"

            exporter: PhoenixExporter = app.state.phoenix_exporter
            # Attempt export while Phoenix is DOWN -> stays pending, zero exceptions.
            outage_result = await exporter.flush(ignore_backoff=True)
            assert outage_result["exported"] == 0
            assert outage_result["failed"] >= 1

            health_down = client.get("/api/observability/health").json()
            assert health_down["status"] == "pending"
            assert health_down["collector_reachable"] is False
            assert health_down["pending_count"] == 2  # turn trace + session trace
            assert health_down["exported_count"] == 0

            # Now restore local OTLP collector/Phoenix endpoint on the SAME port.
            collector = _LocalOTLPCollector(port)
            collector.start()

            recovered = await exporter.flush(ignore_backoff=True)
            assert recovered["exported"] == 2
            assert recovered["failed"] == 0

            health_up = client.get("/api/observability/health").json()
            assert health_up["status"] == "healthy"
            assert health_up["collector_reachable"] is True
            assert health_up["pending_count"] == 0
            assert health_up["exported_count"] == 2

            first_batch_count = len(collector.received_payloads)
            assert first_batch_count == 2
            exported_spans = collector.all_spans()
            turn_spans = [s for s in exported_spans if s["traceId"] == ws_trace_id]
            assert turn_spans
            # Confirm OpenInference grouping attributes and stable span IDs.
            assert any(
                a["key"] == "session.id" and a["value"].get("stringValue") == sid
                for a in turn_spans[0]["attributes"]
            )
            assert any(
                a["key"] == "caller_agent.first_rendered_sample"
                for s in turn_spans
                for a in s["attributes"]
            )

            # Subsequent flush retries MUST export zero duplicates!
            repeat1 = await exporter.flush(ignore_backoff=True)
            repeat2 = await exporter.flush(ignore_backoff=True)
            assert repeat1 == {"attempted": 0, "exported": 0, "failed": 0}
            assert repeat2 == {"attempted": 0, "exported": 0, "failed": 0}
            assert len(collector.received_payloads) == first_batch_count

            # History API reports exported status and exact matching trace_id + span_id.
            wf = client.get(f"/api/observability/sessions/{sid}/turns/{turn_id}").json()
            assert wf["trace_id"] == ws_trace_id
            assert wf["export_status"] == "exported"
            api_span_ids = {s["span_id"] for s in wf["spans"]}
            otlp_span_ids = {s["spanId"] for s in turn_spans}
            assert api_span_ids == otlp_span_ids
    finally:
        if collector is not None:
            collector.stop()


@pytest.mark.asyncio
async def test_cross_turn_link_tool_spans_and_unavailable_evidence(tmp_path: Path) -> None:
    store = SQLiteEventStore(tmp_path / "links.sqlite3")
    sink = SQLiteEventSink(store)
    try:
        sid = "sess_links_001"
        events = [
            CallEvent(
                event_id="e1",
                session_id=sid,
                sequence=1,
                turn_id="turn_0001",
                monotonic_offset_ms=10.0,
                wall_time_iso="2026-12-23T12:00:00.010Z",
                source="stt",
                type="stt.final",
                evidence_type="unavailable",
                payload={"text": None, "partials_available": False},
            ),
            CallEvent(
                event_id="e2",
                session_id=sid,
                sequence=2,
                turn_id="turn_0002",
                parent_event_id="e1",
                monotonic_offset_ms=100.0,
                wall_time_iso="2026-12-23T12:00:00.100Z",
                source="llm",
                type="llm.reply_text",
                payload={
                    "text": "Checking May EMI.",
                    "provider": "scripted-emi",
                    "tool_events": [
                        {
                            "name": "lookup_emi",
                            "status": "ok",
                            "api_key": FAKE_API_KEY,
                        }
                    ],
                },
            ),
        ]
        for ev in events:
            await sink.handle_event(ev)

        t1_trace = derive_trace_id(sid, "turn_0001")
        t2_trace = derive_trace_id(sid, "turn_0002")
        assert t1_trace != t2_trace

        wf1 = store.get_turn_waterfall(sid, "turn_0001")
        assert wf1 is not None
        assert "stt.final_unavailable" in wf1["unavailable_reasons"]
        assert "stt_partials_unavailable" in wf1["unavailable_reasons"]
        assert "playback.started_missing" in wf1["unavailable_reasons"]

        wf2 = store.get_turn_waterfall(sid, "turn_0002")
        assert wf2 is not None
        llm_span = next(s for s in wf2["spans"] if s["type"] == "llm.reply_text")
        assert llm_span["links"][0]["traceId"] == t1_trace
        assert llm_span["links"][0]["spanId"] == derive_span_id(sid, "e1")

        tool_span = next(s for s in wf2["spans"] if s["type"] == "tool.outcome")
        assert tool_span["openinference_kind"] == "TOOL"
        _assert_no_secrets(json.dumps(tool_span))
    finally:
        store.close()


def test_ws_history_survives_backend_restart_and_origin_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "restart.sqlite3"
    settings = Settings(
        chunk_pacing_ms=0,
        canned_reply_duration_ms=20,
        observability_db_path=str(db_path),
        phoenix_export_enabled=False,
        trace_ids_enabled=True,
    )
    app1 = create_app(settings=settings, clock=ManualClock())
    with TestClient(app1) as client1:
        with client1.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(json.dumps({"type": "session.start"}))
            started = json.loads(ws.receive_text())
            sid = started["session_id"]
            ws.send_text(json.dumps({"type": "turn.text", "text": "Hello reload"}))
            while True:
                msg = ws.receive()
                if msg.get("text") and json.loads(msg["text"])["type"] == "tts.audio_completed":
                    break
            ws.send_text(json.dumps({"type": "session.end"}))
            json.loads(ws.receive_text())

    # Simulate fresh backend process reading the same SQLite DB.
    app2 = create_app(settings=settings)
    with TestClient(app2) as client2:
        bad = client2.get("/api/observability/sessions", headers={"Origin": "https://evil.example"})
        assert bad.status_code == 403

        sessions = client2.get("/api/observability/sessions").json()["sessions"]
        assert any(s["session_id"] == sid for s in sessions)
        detail = client2.get(f"/api/observability/sessions/{sid}").json()
        seqs = [e["sequence"] for e in detail["events"]]
        assert seqs == list(range(1, len(seqs) + 1))
        assert detail["turns"][0]["trace_id"] == derive_trace_id(sid, "turn_0001")
        assert client2.get(f"/api/observability/sessions/nonexistent").status_code == 404


def test_phoenix_process_guard_loopback_and_sanitized_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="non-loopback Phoenix"):
        Settings(phoenix_collector_url="https://remote.example.com").validate_loopback()

    store = SQLiteEventStore(tmp_path / "loopback.sqlite3")
    try:
        with pytest.raises(ValueError, match="non-loopback Phoenix"):
            PhoenixExporter(store, phoenix_base_url="https://remote.example.com")
    finally:
        store.close()

    monkeypatch.setenv("MISTRAL_KEY", "mstr_secret_should_not_leak")
    monkeypatch.setenv("SARVAM_API_KEY", "srv_secret_should_not_leak")
    child_env = _sanitized_child_env(host="127.0.0.1", port=6006, working_dir=tmp_path)
    assert "MISTRAL_KEY" not in child_env
    assert "SARVAM_API_KEY" not in child_env
    assert child_env["PHOENIX_HOST"] == "127.0.0.1"
    assert child_env["PHOENIX_TELEMETRY_ENABLED"] == "false"

    manager = PhoenixProcessManager(base_url=f"http://127.0.0.1:{_get_free_loopback_port()}")
    status = manager.get_status(probe=False)
    assert status["installed"] == is_phoenix_installed()
    assert status["managed_running"] is False


def test_multilingual_devanagari_and_hinglish_otp_redaction_in_sqlite_and_otlp(
    tmp_path: Path,
) -> None:
    """Verify #4 HI/HX/Devanagari OTP scrubbing flows through observability redaction_guard."""
    from app.observability.redaction_guard import sanitize_payload_deep, sanitize_text_deep

    samples = [
        ("मेरा ओटीपी 482910 है", "482910"),
        ("ओटीपी ४८२९१० दर्ज करें", "४८२९१०"),
        ("mera otp hai 739154 please check", "739154"),
        ("654321 is my otp", "654321"),
    ]
    for raw, secret in samples:
        cleaned = sanitize_text_deep(raw)
        assert secret not in cleaned, f"Multilingual OTP leaked: {cleaned!r}"
        assert "[REDACTED]" in cleaned

    store = SQLiteEventStore(tmp_path / "hi_otp.sqlite3")
    try:
        ev = CallEvent(
            event_id="evt_hi_otp",
            session_id="sess_hi_otp",
            sequence=1,
            turn_id="turn_0001",
            monotonic_offset_ms=10.0,
            wall_time_iso="2026-12-23T12:00:00.010Z",
            source="client",
            type="turn.input_text",
            payload={"text": "मेरा ओटीपी ४८२९१० और otp hai 739154"},
        )
        store.record_event(ev)
        persisted = store.get_session_events("sess_hi_otp")[0]
        assert "४८२९१०" not in json.dumps(persisted, ensure_ascii=False)
        assert "739154" not in json.dumps(persisted, ensure_ascii=False)
        assert "[REDACTED]" in persisted["payload"]["text"]
        # Sanity check deep dict sanitization preserves safe text while scrubbing OTPs.
        assert sanitize_payload_deep({"note": "May EMI disputed, otp hai 739154"})["note"] == (
            "May EMI disputed, otp hai [REDACTED]"
        )
    finally:
        store.close()
