"""Targeted tests for SARVAM_KEY fallback, INR cost tracking, JSONL trace log, and /api/knowledge."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.dialogue.sarvam_105b import (
    MissingProviderCredentialError,
    Sarvam105BDialogueAdapter,
)
from app.adapters.dialogue.tools.emi_tools import EMI_TOOL_DEFINITIONS
from app.adapters.tts.registry import resolve_sarvam_api_key
from app.config import Settings, load_sarvam_api_key, load_settings
from app.contracts.events import CallEvent
from app.fixtures.emi_cases import (
    EMIFixtureStore,
    KNOWLEDGE_VERSION,
    get_public_knowledge_catalog,
    load_velora_knowledge_catalog,
)
from app.main import create_app
from app.observability.cost_tracker import (
    compute_overall_summary,
    compute_session_usage_and_cost,
)
from app.observability.phoenix_process import _sanitized_child_env
from app.observability.redaction_guard import sanitize_error_message
from app.observability.sqlite_sink import SQLiteEventStore

ALLOWED_ORIGIN = "http://127.0.0.1:5173"
FAKE_SARVAM_KEY = "srv_fallback_test_value_11223344"
FAKE_SARVAM_PRIMARY = "srv_primary_test_value_55667788"
FAKE_MISTRAL_KEY = "mstr_never_sarvam_99887766"


def test_sarvam_key_fallback_precedence_and_mistral_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_KEY", raising=False)
    monkeypatch.setenv("MISTRAL_KEY", FAKE_MISTRAL_KEY)

    # MISTRAL_KEY alone NEVER authorizes Sarvam.
    assert load_sarvam_api_key() is None
    assert resolve_sarvam_api_key() is None
    settings_mistral_only = load_settings()
    assert settings_mistral_only.provider_availability.sarvam_key_present is False
    assert settings_mistral_only.provider_availability.mistral_key_present is True
    assert settings_mistral_only.provider_availability.mistral_authorizes_sarvam is False
    with pytest.raises(MissingProviderCredentialError):
        Sarvam105BDialogueAdapter()

    # SARVAM_KEY fallback activates config, TTS registry, and Sarvam 105B adapter.
    monkeypatch.setenv("SARVAM_KEY", f"  {FAKE_SARVAM_KEY}  ")
    assert load_sarvam_api_key() == FAKE_SARVAM_KEY
    assert resolve_sarvam_api_key() == FAKE_SARVAM_KEY
    settings_fallback = load_settings()
    assert settings_fallback.provider_availability.sarvam_key_present is True
    assert settings_fallback.provider_availability.external_calls_enabled is True
    adapter = Sarvam105BDialogueAdapter()
    assert adapter._api_key == FAKE_SARVAM_KEY
    headers = adapter._headers("sess_hdr_test")
    assert headers["Authorization"] == f"Bearer {FAKE_SARVAM_KEY}"
    assert headers["api-subscription-key"] == FAKE_SARVAM_KEY

    # SARVAM_API_KEY takes precedence over SARVAM_KEY.
    monkeypatch.setenv("SARVAM_API_KEY", FAKE_SARVAM_PRIMARY)
    assert load_sarvam_api_key() == FAKE_SARVAM_PRIMARY
    assert resolve_sarvam_api_key() == FAKE_SARVAM_PRIMARY
    assert Sarvam105BDialogueAdapter()._api_key == FAKE_SARVAM_PRIMARY


def test_sarvam_key_never_leaks_in_public_apis_errors_or_phoenix_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("SARVAM_KEY", FAKE_SARVAM_KEY)
    monkeypatch.setenv("MISTRAL_KEY", FAKE_MISTRAL_KEY)
    monkeypatch.setenv("CUSTOM_VENDOR_KEY", "vendor_secret_should_be_stripped")

    child_env = _sanitized_child_env(host="127.0.0.1", port=6006, working_dir=tmp_path)
    assert "SARVAM_KEY" not in child_env
    assert "SARVAM_API_KEY" not in child_env
    assert "MISTRAL_KEY" not in child_env
    assert "CUSTOM_VENDOR_KEY" not in child_env

    scrubbed_err = sanitize_error_message(f"Upstream error SARVAM_KEY={FAKE_SARVAM_KEY}")
    assert scrubbed_err is not None
    assert FAKE_SARVAM_KEY not in scrubbed_err
    assert "[REDACTED]" in scrubbed_err

    # Non-secret Sarvam model ID must NOT be redacted (needed for cost tracking & trace display).
    assert sanitize_error_message("model=sarvam-105b-conversations") == "model=sarvam-105b-conversations"
    assert sanitize_error_message("model=sarvam-105b") == "model=sarvam-105b"
    assert "[REDACTED]" in (sanitize_error_message("key=sarvam_live_secret_123456") or "")

    settings = Settings(
        observability_db_path=str(tmp_path / "no_leak.sqlite3"),
        replay_db_path=":memory:",
        phoenix_export_enabled=False,
        provider_availability=load_settings().provider_availability,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        for path in ("/api/health", "/api/tts/status", "/api/stt/catalog", "/api/voice/presets"):
            resp = client.get(path, headers={"Origin": ALLOWED_ORIGIN})
            assert resp.status_code == 200
            raw = resp.text
            assert FAKE_SARVAM_KEY not in raw
            assert FAKE_MISTRAL_KEY not in raw


def test_cost_tracker_rate_card_live_mixed_and_fixture_sessions() -> None:
    # Fixture session is strictly zero-cost INR.
    fixture_events = [
        {
            "type": "session.started",
            "payload": {
                "mode": "fixture",
                "run_kind": "fixture",
                "preset_id": "in-fixture-offline",
                "providers": {
                    "stt": "fixture-saaras-v4",
                    "llm": "scripted-emi-local",
                    "tts": "fixture-bulbul-v4",
                },
            },
        },
        {
            "type": "session.ended",
            "payload": {
                "run_kind": "fixture",
                "stage_usage": {
                    "stt_billable_ms": 60_000.0,
                    "llm_usage": {"prompt": None, "completion": None, "total": None},
                    "tts_char_count": 500,
                },
            },
        },
    ]
    fix_usage = compute_session_usage_and_cost(fixture_events)
    assert fix_usage["run_kind"] == "fixture"
    assert fix_usage["is_fixture_zero_cost"] is True
    assert fix_usage["cost_inr"] == {"stt": 0.0, "llm": 0.0, "tts": 0.0, "total": 0.0}
    assert fix_usage["currency"] == "INR"

    # Live Sarvam session applies exact planning rate card.
    live_events = [
        {
            "type": "session.started",
            "payload": {
                "mode": "live",
                "run_kind": "live",
                "preset_id": "in-sarvam-live",
                "providers": {
                    "stt": "saaras-v4",
                    "llm": "sarvam-105b-conversations",
                    "tts": "bulbul-v4-flash",
                },
            },
        },
        {
            "type": "session.ended",
            "payload": {
                "run_kind": "live",
                "stage_usage": {
                    "stt_billable_ms": 60_000.0,  # 1 min -> INR 0.49
                    "llm_usage": {
                        "prompt": 100_000,  # 0.1M * 10 = INR 1.00
                        "completion": 20_000,  # 0.02M * 25 = INR 0.50
                        "total": 120_000,
                    },
                    "tts_char_count": 1_000,  # INR 2.00
                },
            },
        },
    ]
    live_usage = compute_session_usage_and_cost(live_events)
    assert live_usage["run_kind"] == "live"
    assert live_usage["is_fixture_zero_cost"] is False
    assert live_usage["is_estimated"] is True
    assert live_usage["cost_inr"]["stt"] == pytest.approx(0.49)
    assert live_usage["cost_inr"]["llm"] == pytest.approx(1.50)
    assert live_usage["cost_inr"]["tts"] == pytest.approx(2.00)
    assert live_usage["cost_inr"]["total"] == pytest.approx(3.99)

    # Mixed session bills only live STT stage.
    mixed_events = [
        {
            "type": "session.started",
            "payload": {
                "mode": "live",
                "providers": {
                    "stt": "saaras-v4",
                    "llm": "scripted-emi-local",
                    "tts": "fixture-bulbul-v4",
                },
            },
        },
        {
            "type": "stt.final",
            "payload": {"provider": "saaras-v4", "billable_audio_ms": 30_000.0},
        },
        {
            "type": "tts.requested",
            "payload": {"provider": "fixture-bulbul-v4", "tts_char_count": 1_000},
        },
    ]
    mixed_usage = compute_session_usage_and_cost(mixed_events)
    assert mixed_usage["cost_inr"]["stt"] == pytest.approx(0.245)
    assert mixed_usage["cost_inr"]["llm"] == 0.0
    assert mixed_usage["cost_inr"]["tts"] == 0.0
    assert mixed_usage["cost_inr"]["total"] == pytest.approx(0.245)

    # Top-level llm_usage + stt_billable_ms on active (non-ended) turn events are parsed cleanly.
    active_events = [
        {
            "type": "session.started",
            "payload": {
                "mode": "live",
                "run_kind": "live",
                "providers": {
                    "stt": "saaras-v4",
                    "llm": "sarvam-105b-conversations",
                    "tts": "bulbul-v4-flash",
                },
            },
        },
        {
            "type": "stt.final",
            "payload": {"provider": "saaras-v4", "stt_billable_ms": 60_000.0},
        },
        {
            "type": "llm.reply_text",
            "payload": {
                "provider": "sarvam-105b-conversations",
                "llm_usage": {"prompt": 50_000, "completion": 10_000, "total": 60_000},
            },
        },
    ]
    active_usage = compute_session_usage_and_cost(active_events)
    assert active_usage["stt_billable_ms"] == 60_000.0
    assert active_usage["llm_prompt_tokens"] == 50_000
    assert active_usage["llm_completion_tokens"] == 10_000
    assert active_usage["llm_total_tokens"] == 60_000
    assert active_usage["cost_inr"]["stt"] == pytest.approx(0.49)
    assert active_usage["cost_inr"]["llm"] == pytest.approx(0.75)
    assert active_usage["cost_inr"]["total"] == pytest.approx(1.24)

    overall = compute_overall_summary(
        [
            {"run_kind": "fixture", "turn_count": 2, "duration_ms": 1500.0, "usage_summary": fix_usage},
            {"run_kind": "live", "turn_count": 3, "duration_ms": 4500.0, "usage_summary": live_usage},
        ]
    )
    assert overall == {
        "total_calls": 2,
        "live_calls": 1,
        "fixture_calls": 1,
        "total_turns": 5,
        "total_duration_ms": 6000.0,
        "total_stt_billable_ms": 120000.0,
        "total_llm_tokens": 120000,
        "total_tts_chars": 1500,
        "total_cost_inr": 3.99,
        "currency": "INR",
    }


def test_sqlite_saves_call_traces_jsonl_and_history_export_api(tmp_path: Path) -> None:
    db_path = tmp_path / "obs.sqlite3"
    trace_log = tmp_path / "call_traces.jsonl"
    settings = Settings(
        observability_db_path=str(db_path),
        replay_db_path=":memory:",
        phoenix_export_enabled=False,
        trace_ids_enabled=True,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        store: SQLiteEventStore = app.state.sqlite_store
        assert store.trace_log_path == trace_log

        for ev in (
            CallEvent(
                event_id="e1",
                session_id="sess_cost_1",
                sequence=1,
                monotonic_offset_ms=0.0,
                wall_time_iso="2026-12-26T00:00:00.000Z",
                source="orchestrator",
                type="session.started",
                payload={
                    "mode": "live",
                    "run_kind": "live",
                    "preset_id": "in-sarvam-live",
                    "providers": {
                        "stt": "saaras-v4",
                        "llm": "sarvam-105b-conversations",
                        "tts": "bulbul-v4-flash",
                    },
                },
            ),
            CallEvent(
                event_id="e2",
                session_id="sess_cost_1",
                sequence=2,
                turn_id="turn_0001",
                monotonic_offset_ms=50.0,
                wall_time_iso="2026-12-26T00:00:00.050Z",
                source="stt",
                type="stt.final",
                payload={
                    "text": "My OTP is 482910 check May EMI",
                    "billable_audio_ms": 60_000.0,
                },
            ),
            CallEvent(
                event_id="e3",
                session_id="sess_cost_1",
                sequence=3,
                turn_id="turn_0001",
                monotonic_offset_ms=100.0,
                wall_time_iso="2026-12-26T00:00:00.100Z",
                source="policy",
                type="tool.outcome",
                payload={"tool_name": "lookup_emi_record", "status": "ok"},
            ),
            CallEvent(
                event_id="e4",
                session_id="sess_cost_1",
                sequence=4,
                monotonic_offset_ms=1200.0,
                wall_time_iso="2026-12-26T00:00:01.200Z",
                source="orchestrator",
                type="session.ended",
                payload={
                    "run_kind": "live",
                    "stage_usage": {
                        "stt_billable_ms": 60_000.0,
                        "llm_usage": {"prompt": 100_000, "completion": 20_000, "total": 120_000},
                        "tts_char_count": 500,
                    },
                },
            ),
        ):
            store.record_event(ev)

        assert trace_log.is_file()
        lines = trace_log.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        assert "482910" not in lines[0]
        saved = json.loads(lines[0])
        assert saved["session_id"] == "sess_cost_1"
        assert saved["run_kind"] == "live"
        assert saved["usage_summary"]["cost_inr"]["total"] == pytest.approx(2.99)
        assert saved["usage_summary"]["llm_total_tokens"] == 120_000
        assert saved["usage_summary"]["providers"]["llm"] == "sarvam-105b-conversations"
        assert saved["turns_summary"][0]["tool_names"] == ["lookup_emi_record"]

        # GET /api/observability/sessions exposes overall_summary and trace_log_path.
        list_resp = client.get("/api/observability/sessions", headers={"Origin": ALLOWED_ORIGIN})
        assert list_resp.status_code == 200
        list_data = list_resp.json()
        assert list_data["db_enabled"] is True
        assert list_data["trace_log_path"] is not None
        assert list_data["overall_summary"]["total_calls"] == 1
        assert list_data["overall_summary"]["live_calls"] == 1
        assert list_data["overall_summary"]["total_cost_inr"] == pytest.approx(2.99)
        assert list_data["sessions"][0]["usage_summary"]["cost_inr"]["total"] == pytest.approx(2.99)

        # GET /api/observability/export supports both session and all scopes.
        export_all = client.get("/api/observability/export", headers={"Origin": ALLOWED_ORIGIN})
        assert export_all.status_code == 200
        exp_all_data = export_all.json()
        assert exp_all_data["scope"] == "all"
        assert "482910" not in json.dumps(exp_all_data)
        assert len(exp_all_data["sessions"]) == 1
        assert exp_all_data["overall_summary"]["total_cost_inr"] == pytest.approx(2.99)

        export_one = client.get(
            "/api/observability/export?session_id=sess_cost_1",
            headers={"Origin": ALLOWED_ORIGIN},
        )
        assert export_one.status_code == 200
        assert export_one.json()["scope"] == "session"
        assert export_one.json()["overall_summary"]["total_llm_tokens"] == 120_000
        assert export_one.json()["sessions"][0]["session"]["session_id"] == "sess_cost_1"

        export_404 = client.get(
            "/api/observability/export?session_id=missing",
            headers={"Origin": ALLOWED_ORIGIN},
        )
        assert export_404.status_code == 404

    # In-memory store does NOT create call_traces.jsonl.
    mem_store = SQLiteEventStore(":memory:")
    try:
        assert mem_store.trace_log_path is None
    finally:
        mem_store.close()


def test_knowledge_catalog_loader_fallback_and_endpoint(tmp_path: Path) -> None:
    # Missing file falls back cleanly to built-in seed.
    missing_cat = load_velora_knowledge_catalog(tmp_path / "does_not_exist.json")
    assert missing_cat["loaded_from_file"] is False
    assert missing_cat["version"] == KNOWLEDGE_VERSION
    assert set(missing_cat["topics"]).issuperset(
        {"emi_reconciliation", "grievance_escalation", "loan_application", "charges_kfs", "refund_date"}
    )

    # Malformed file falls back cleanly to built-in seed.
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    bad_cat = load_velora_knowledge_catalog(bad_json)
    assert bad_cat["loaded_from_file"] is False

    # Valid JSON merges cleanly and preserves original topics.
    sample_json = tmp_path / "velora_knowledge.json"
    sample_json.write_text(
        json.dumps(
            {
                "version": "velora-demo-test-v1",
                "captured_date": "2026-12-26",
                "entity": {"legal_name": "Velora Finserve (fictional)"},
                "topics": {
                    "fair_practices_code": {
                        "source_id": "velora-fpc-test",
                        "topic": "fair_practices_code",
                        "category": "compliance",
                        "title": "Fair Practices Code",
                        "source_urls": ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/legal-and-compliance.md"],
                        "sections": ["section 1"],
                        "business_rules": ["Disclose KFS terms transparently."],
                        "guidance": {
                            "en-IN": "Follow RBI Fair Practices Code.",
                            "hi-IN": "RBI फेयर प्रैक्टिसेज कोड का पालन करें।",
                            "hi-Latn": "RBI Fair Practices Code follow karein.",
                        },
                    }
                },
                "conflicts": [],
                "sources": [],
            }
        ),
        encoding="utf-8",
    )
    loaded = get_public_knowledge_catalog(sample_json)
    assert loaded["loaded_from_file"] is True
    assert loaded["version"] == "velora-demo-test-v1"
    assert "fair_practices_code" in loaded["topics"]
    assert "emi_reconciliation" in loaded["topics"]
    assert len(loaded["guardrails"]) == 7

    # Tool schema includes original 5 + new demo compliance topics.
    lookup_tool = next(
        t for t in EMI_TOOL_DEFINITIONS if t["function"]["name"] == "lookup_policy_guidance"
    )
    enum_vals = set(lookup_tool["function"]["parameters"]["properties"]["topic"]["enum"])
    assert {
        "emi_reconciliation",
        "grievance_escalation",
        "loan_application",
        "charges_kfs",
        "refund_date",
        "fair_practices_code",
        "digital_lending_rbi",
        "foreclosure_and_repayment",
        "privacy_and_recovery",
    }.issubset(enum_vals)

    # GET /api/knowledge endpoint serves catalog + 7 guardrails.
    app = create_app(settings=Settings(replay_db_path=":memory:"))
    with TestClient(app) as client:
        resp = client.get("/api/knowledge", headers={"Origin": ALLOWED_ORIGIN})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["guardrails"]) == 7
        for g in data["guardrails"]:
            assert isinstance(g.get("mechanism"), str) and g["mechanism"].strip()
            assert isinstance(g.get("guarantee"), str) and g["guarantee"].strip()
        assert data["topic_count"] >= 5
        assert "emi_reconciliation" in data["topics"]

    # EMIFixtureStore.lookup_knowledge returns structured source fields.
    store = EMIFixtureStore()
    entry = store.lookup_knowledge("emi_reconciliation", "en-IN")
    assert entry["guidance_text"]
    assert "source_urls" in entry
    assert "business_rules" in entry
