"""End-to-end Sprint 1 demo & Ticket #10 integration gap regression tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app.contracts.events import CallEvent
from app.fixtures.sprint_demo_runner import EXPECTED_DEMO_REF, run_sprint_1_demo
from app.observability.otlp_builder import build_trace_model
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore


def test_otlp_builder_fixes_tool_kind_dedup_labels_and_intervals(tmp_path: Path) -> None:
    """Verify Ticket #10 fixes: TOOL kind for source='llm', no duplicate TOOL spans, lookup/reply intervals."""
    events = [
        {
            "event_id": "e1",
            "session_id": "sess_gap",
            "sequence": 1,
            "turn_id": "turn_0003",
            "parent_event_id": None,
            "monotonic_offset_ms": 100.0,
            "wall_time_iso": "2026-12-24T00:00:00.100Z",
            "source": "orchestrator",
            "type": "lookup.started",
            "evidence_type": "observed",
            "config_generation": 1,
            "playback_generation": 0,
            "language": "en-IN",
            "payload": {"lookup_generation": 2, "month": "2026-05"},
        },
        {
            "event_id": "e2",
            "session_id": "sess_gap",
            "sequence": 2,
            "turn_id": "turn_0003",
            "parent_event_id": "e1",
            "monotonic_offset_ms": 180.0,
            "wall_time_iso": "2026-12-24T00:00:00.180Z",
            "source": "orchestrator",
            "type": "turntaking.decision",
            "evidence_type": "inferred",
            "config_generation": 1,
            "playback_generation": 0,
            "language": "en-IN",
            "payload": {"decision": "commit_turn"},
        },
        {
            "event_id": "e3",
            "session_id": "sess_gap",
            "sequence": 3,
            "turn_id": "turn_0003",
            "parent_event_id": "e1",
            "monotonic_offset_ms": 500.0,
            "wall_time_iso": "2026-12-24T00:00:00.500Z",
            "source": "orchestrator",
            "type": "lookup.completed",
            "evidence_type": "observed",
            "config_generation": 1,
            "playback_generation": 0,
            "language": "en-IN",
            "payload": {"lookup_generation": 2, "month": "2026-05"},
        },
        {
            "event_id": "e4",
            "session_id": "sess_gap",
            "sequence": 4,
            "turn_id": "turn_0003",
            "parent_event_id": "e3",
            "monotonic_offset_ms": 510.0,
            "wall_time_iso": "2026-12-24T00:00:00.510Z",
            "source": "llm",
            "type": "tool.outcome",
            "evidence_type": "observed",
            "config_generation": 1,
            "playback_generation": 0,
            "language": "en-IN",
            "payload": {"tool_name": "lookup_emi_record", "status": "ok"},
        },
        {
            "event_id": "e5",
            "session_id": "sess_gap",
            "sequence": 5,
            "turn_id": "turn_0003",
            "parent_event_id": "e3",
            "monotonic_offset_ms": 540.0,
            "wall_time_iso": "2026-12-24T00:00:00.540Z",
            "source": "llm",
            "type": "llm.reply_text",
            "evidence_type": "observed",
            "config_generation": 1,
            "playback_generation": 0,
            "language": "en-IN",
            "payload": {
                "text": "May 2026 shows a reported debit.",
                "provider": "scripted-emi-local",
                "tool_events": [{"tool_name": "lookup_emi_record", "status": "ok"}],
            },
        },
        {
            "event_id": "e6",
            "session_id": "sess_gap",
            "sequence": 6,
            "turn_id": "turn_0003",
            "parent_event_id": "e5",
            "monotonic_offset_ms": 560.0,
            "wall_time_iso": "2026-12-24T00:00:00.560Z",
            "source": "orchestrator",
            "type": "interruption.takeover",
            "evidence_type": "observed",
            "config_generation": 1,
            "playback_generation": 1,
            "language": "en-IN",
            "payload": {"decision": "takeover_stop"},
        },
        {
            "event_id": "e7",
            "session_id": "sess_gap",
            "sequence": 7,
            "turn_id": "turn_0003",
            "parent_event_id": "e5",
            "monotonic_offset_ms": 570.0,
            "wall_time_iso": "2026-12-24T00:00:00.570Z",
            "source": "stt",
            "type": "stt.partials_unavailable",
            "evidence_type": "unavailable",
            "config_generation": 1,
            "playback_generation": 0,
            "language": "en-IN",
            "payload": {},
        },
    ]
    model = build_trace_model(session_id="sess_gap", turn_id="turn_0003", events=events)
    tool_spans = [s for s in model["spans"] if s["type"] == "tool.outcome"]
    assert len(tool_spans) == 1, "Standalone tool.outcome must not duplicate embedded tool_events"
    assert tool_spans[0]["openinference_kind"] == "TOOL"
    assert tool_spans[0]["label"] == "Tool: lookup_emi_record (ok)"
    assert tool_spans[0]["attributes"]["tool.name"] == "lookup_emi_record"

    lookup_span = next(s for s in model["spans"] if s["type"] == "lookup.started")
    assert lookup_span["start_ms"] == 100.0
    assert lookup_span["end_ms"] == 500.0
    assert lookup_span["duration_ms"] == 400.0

    llm_span = next(s for s in model["spans"] if s["type"] == "llm.reply_text")
    assert llm_span["start_ms"] == 500.0
    assert llm_span["end_ms"] == 540.0

    tt_span = next(s for s in model["spans"] if s["type"] == "turntaking.decision")
    assert tt_span["label"] == "Turn-taking: commit_turn"
    takeover_span = next(s for s in model["spans"] if s["type"] == "interruption.takeover")
    assert takeover_span["label"] == "Takeover interruption (playback stopped)"
    unavail_span = next(s for s in model["spans"] if s["type"] == "stt.partials_unavailable")
    assert unavail_span["label"] == "STT partials unavailable"

    # Confirm policy-sourced tool.outcome also maps to TOOL.
    store = SQLiteEventStore(":memory:")
    try:
        store.record_event(
            CallEvent(
                event_id="p1",
                session_id="sess_pol",
                sequence=1,
                turn_id="turn_0001",
                monotonic_offset_ms=10.0,
                wall_time_iso="2026-12-24T00:00:01.010Z",
                source="policy",
                type="tool.outcome",
                payload={"tool_name": "reply_policy_gate", "status": "blocked"},
            )
        )
        wf = store.get_turn_waterfall("sess_pol", "turn_0001")
        assert wf is not None
        pol_span = next(s for s in wf["spans"] if s["type"] == "tool.outcome")
        assert pol_span["openinference_kind"] == "TOOL"
        assert pol_span["label"] == "Tool: reply_policy_gate (blocked)"
    finally:
        store.close()


def test_sprint_1_multilingual_demo_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run EN, HI, HX + repeat isolation over real /ws/call, stale-arrival check, OTLP & replay."""
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_KEY", raising=False)
    monkeypatch.setenv("MISTRAL_KEY", "mistral-synthetic-sentinel-987654")

    report = run_sprint_1_demo(
        lookup_delay_ms=2400,
        slow_update_ms=2000,
        interrupt_sleep_s=0.15,
    )

    assert report["run_kind"] == "fixture"
    assert report["live_qualification_status"] == "Blocked"
    assert "SARVAM_API_KEY" in report["live_blocker"]
    assert report["readiness"]["mistral_authorizes_sarvam"] is False
    assert report["readiness"]["in_fixture_offline_ready"] is True
    assert report["readiness"]["in_sarvam_live_ready"] is False
    assert report["language_review"] == "Pending fluent human review of live audio"

    # EN, HI, HX, and repeat EN isolation run all pass cleanly.
    ws_runs = report["ws_fixture_runs"]
    assert [r["run_label"] for r in ws_runs] == [
        "en_cold",
        "hi_warm",
        "hx_warm",
        "en_repeat_isolation",
    ]
    for run in ws_runs:
        assert run["fixture_status"] == "Pass", f"{run['run_label']} failed: {run['assertions']}"
        assert run["active_month"] == "2026-05"
        assert run["superseded_months"] == ["2026-06"]
        assert run["final_complaint_count"] == 1
        assert run["complaint_write_count"] == 1
        assert run["confirmed_demo_reference"] == EXPECTED_DEMO_REF
        assert run["displayed_reference_matches"] == [EXPECTED_DEMO_REF]
        assert run["spoken_reference_matches"] == [EXPECTED_DEMO_REF]
        assert run["stale_june_violations"] == []
        assert run["policy_violations"] == []
        assert run["speech_end_to_first_rendered_audio_ms"]["count"] >= 4
        assert run["onset_to_stop_ms"]["count"] == 0

    assert all(report["state_isolation"].values())
    assert report["latency_summary"]["cold"]["count"] >= 1
    assert report["latency_summary"]["warm"]["count"] >= 1

    # ManualClock late-arrival verification confirms stale June discarded before dialogue state.
    stale_runs = report["manual_clock_stale_arrival_runs"]
    assert len(stale_runs) == 4
    for sr in stale_runs:
        assert sr["stale_discarded_count"] == 1
        assert sr["stale_discarded_before_state"] is True
        assert sr["stale_month"] == "2026-06"
        assert sr["stale_generation"] == 1
        assert sr["active_month"] == "2026-05"
        assert sr["complaint_count"] == 1

    # OTLP/Phoenix reconciliation: zero duplicates, zero span mismatches, zero secret leakage.
    tr = report["trace_reconciliation"]
    assert tr["observability_health_status"] == "healthy"
    assert tr["pending_count"] == 0
    assert tr["failed_count"] == 0
    assert tr["exported_count"] > 0
    assert tr["zero_duplicates_on_repeat_flush"] is True
    assert tr["span_id_mismatches"] == 0
    assert tr["duplicate_tool_spans"] == 0
    assert tr["tool_kind_mismatches"] == 0
    assert tr["leaked_forbidden_values"] == []

    # Two-prompt replay comparisons across EN/HI/HX + blocked live probe.
    comparisons = report["replay_comparisons"]["fixture_comparisons"]
    assert len(comparisons) == 6
    for cmp_res in comparisons:
        assert cmp_res["run_mode"] == "fixture"
        assert cmp_res["sample_count"] == 2
        assert cmp_res["order_reversal_invariant"] is True
        assert cmp_res["estimated_stage_usage_a"]["tts_char_count"] > 0
        assert cmp_res["estimated_stage_usage_a"]["llm_usage"]["usage_source"] == "unavailable_offline_fixture"
        if cmp_res["pair"] == "paraphrase":
            assert cmp_res["first_divergence_type"] == "wording_only"
            assert cmp_res["behavior_passed"] is True
        else:
            assert cmp_res["first_divergence_type"] == "tool_args_mismatch"
            assert cmp_res["behavior_passed"] is False

    live_probe = report["replay_comparisons"]["live_comparison_probe"]
    assert live_probe["http_status"] == 503
    assert live_probe["status"] == "blocked"
    assert live_probe["code"] == "missing_sarvam_api_key"
    assert live_probe["mistral_authorizes_sarvam"] is False
    assert "mistral-synthetic-sentinel-987654" not in json.dumps(report)


def test_otlp_exporter_preserves_all_digit_w3c_span_ids_while_scrubbing_secrets() -> None:
    """Regression: all-digit W3C spanId (0974008275614540) must not be redacted by 10-16 digit rule."""
    from app.observability.phoenix_exporter import _sanitize_otlp_json_preserving_ids
    from app.observability.trace_ids import derive_turn_root_span_id

    root_id = derive_turn_root_span_id("sess_t10_02_hi_warm", "turn_0004")
    assert root_id == "0974008275614540"
    assert root_id.isdigit()

    raw = json.dumps(
        {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": "caller-agent-local"}}
                        ]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": "42e949471d8fe4bb58247f89a8b493db",
                                    "spanId": root_id,
                                    "parentSpanId": root_id,
                                    "name": "Turn turn_0004 otp 482910",
                                    "attributes": [
                                        {
                                            "key": "input.value",
                                            "value": {
                                                "stringValue": "Account 123456789012 key sk-test-1234567890abcdef"
                                            },
                                        }
                                    ],
                                    "status": {"code": 2, "message": "Bearer secretToken12345"},
                                    "links": [
                                        {
                                            "traceId": "42e949471d8fe4bb58247f89a8b493db",
                                            "spanId": root_id,
                                            "attributes": [
                                                {
                                                    "key": "note",
                                                    "value": {"stringValue": "otp is 739154"},
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    )
    sanitized = _sanitize_otlp_json_preserving_ids(raw).decode("utf-8")
    parsed = json.loads(sanitized)
    span = parsed["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert span["spanId"] == root_id
    assert span["parentSpanId"] == root_id
    assert span["links"][0]["spanId"] == root_id
    for leaked in ("482910", "123456789012", "sk-test-1234567890abcdef", "secretToken12345", "739154"):
        assert leaked not in sanitized
