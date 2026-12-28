"""Shared waterfall & OTLP/HTTP JSON (OpenInference) span builder (Ticket #5).

Both the local Inspector Waterfall API and the Arize Phoenix OTLP/HTTP JSON exporter derive
their spans from this single module so timings, overlaps, evidence labels, and IDs always match.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from app.observability.redaction_guard import sanitize_payload_deep, sanitize_text_deep
from app.observability.trace_ids import (
    derive_derived_span_id,
    derive_span_id,
    derive_trace_id,
    derive_turn_root_span_id,
)

INSTRUMENTATION_SCOPE_NAME = "caller-agent.observability"
INSTRUMENTATION_SCOPE_VERSION = "0.1.0"

# OpenTelemetry SpanKind integer enum values (OTLP/JSON proto3).
OTEL_SPAN_KIND_INTERNAL = 1
OTEL_SPAN_KIND_SERVER = 2
OTEL_SPAN_KIND_CLIENT = 3

# OpenTelemetry StatusCode integer enum values.
OTEL_STATUS_UNSET = 0
OTEL_STATUS_OK = 1
OTEL_STATUS_ERROR = 2


def parse_iso_to_unix_ns(wall_time_iso: str) -> int:
    """Parse an ISO-8601 UTC timestamp into integer epoch nanoseconds."""
    normalized = wall_time_iso.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1_000_000_000))
    except ValueError:
        return 0


def _span_kind_for_event(source: str, event_type: str) -> tuple[str, int]:
    """Map CallEvent source/type to (OpenInference span.kind, OTel SpanKind)."""
    if event_type == "turn.root":
        return "CHAIN", OTEL_SPAN_KIND_SERVER
    if event_type == "session.root":
        return "CHAIN", OTEL_SPAN_KIND_SERVER
    # Check tool.* before source=="llm" because standalone tool.outcome carries source="llm"/"policy".
    if source == "tool" or event_type.startswith("tool."):
        return "TOOL", OTEL_SPAN_KIND_CLIENT
    if source == "retrieval" or event_type.startswith("retrieval."):
        return "RETRIEVER", OTEL_SPAN_KIND_CLIENT
    if source == "llm" or event_type.startswith("llm."):
        return "LLM", OTEL_SPAN_KIND_CLIENT
    if source in {"stt", "tts"}:
        return "CHAIN", OTEL_SPAN_KIND_CLIENT
    return "CHAIN", OTEL_SPAN_KIND_INTERNAL


def _span_label(event: Mapping[str, Any]) -> str:
    event_type = str(event.get("type", "event"))
    source = str(event.get("source", "orchestrator"))
    payload = event.get("payload") or {}
    if event_type == "stt.partial":
        return "STT partial"
    if event_type == "stt.partials_unavailable":
        return "STT partials unavailable"
    if event_type == "stt.final":
        return "STT final (unavailable)" if event.get("evidence_type") == "unavailable" else "STT final"
    if event_type == "turn.audio_started":
        return "Inbound audio capture"
    if event_type == "turn.input_text":
        return "Caller text input"
    if event_type == "turntaking.config_updated":
        return "Turn-taking config updated"
    if event_type == "turntaking.decision":
        decision = payload.get("decision") or "evaluated"
        return f"Turn-taking: {decision}"
    if event_type == "interruption.evaluated":
        decision = payload.get("decision") or "evaluated"
        return f"Interruption evaluated ({decision})"
    if event_type == "interruption.backchannel":
        return "Backchannel acknowledged (playback kept)"
    if event_type == "interruption.takeover":
        return "Takeover interruption (playback stopped)"
    if event_type == "tool.outcome":
        tool_name = payload.get("tool_name") or payload.get("name") or "tool"
        status = payload.get("status")
        return f"Tool: {tool_name} ({status})" if status else f"Tool: {tool_name}"
    if event_type == "llm.reply_text":
        provider = payload.get("provider")
        return f"Dialogue reply ({provider})" if provider else "Dialogue reply"
    if event_type == "tts.requested":
        return "TTS request"
    if event_type == "tts.first_audio_received":
        return "TTS first audio received"
    if event_type == "tts.audio_started":
        return "TTS synthesis & stream"
    if event_type == "tts.audio_completed":
        return "TTS stream complete"
    if event_type == "playback.started":
        return "Playback (first rendered sample)"
    if event_type == "playback.progress":
        return "Playback progress"
    if event_type == "playback.completed":
        return "Playback complete"
    if event_type == "playback.cancelled":
        return "Playback cancelled"
    if event_type == "turn.started":
        return "Turn started"
    if event_type == "turn.ended":
        return "Caller turn ended"
    if event_type == "lookup.config_updated":
        return "Lookup config updated"
    if event_type == "lookup.started":
        return f"Lookup started ({payload.get('month', '?')} gen {payload.get('lookup_generation', '?')})"
    if event_type == "lookup.update_sent":
        return f"Lookup 2s update ({payload.get('month', '?')})"
    if event_type == "lookup.update_suppressed":
        return f"Lookup update suppressed ({payload.get('reason', 'unknown')})"
    if event_type == "lookup.superseded":
        return f"Lookup superseded ({payload.get('superseded_month', '?')} -> {payload.get('new_month', '?')})"
    if event_type == "lookup.stale_result_discarded":
        return f"Stale lookup discarded ({payload.get('month', '?')})"
    if event_type == "lookup.completed":
        return f"Lookup completed ({payload.get('month', '?')})"
    return f"{source}: {event_type}"


def _compute_session_origin_ns(events: list[dict[str, Any]], session_started_iso: str | None) -> int:
    if session_started_iso:
        parsed = parse_iso_to_unix_ns(session_started_iso)
        if parsed > 0:
            return parsed
    if not events:
        return 0
    first = events[0]
    first_ns = parse_iso_to_unix_ns(str(first.get("wall_time_iso", "")))
    first_offset_ns = int(round(float(first.get("monotonic_offset_ms", 0.0)) * 1_000_000))
    return max(0, first_ns - first_offset_ns)


def _compute_event_intervals(events: list[dict[str, Any]]) -> dict[str, tuple[float, float]]:
    """Derive realistic overlapping [start_ms, end_ms] intervals from ordered turn events."""
    by_type_first: dict[str, float] = {}
    by_type_last: dict[str, float] = {}
    for ev in events:
        et = str(ev["type"])
        off = float(ev["monotonic_offset_ms"])
        by_type_first.setdefault(et, off)
        by_type_last[et] = off

    # Index partial transcripts in order so each partial spans until the next partial or stt.final.
    partials = [ev for ev in events if ev["type"] == "stt.partial"]
    partial_ends: dict[str, float] = {}
    for idx, p in enumerate(partials):
        p_start = float(p["monotonic_offset_ms"])
        if idx + 1 < len(partials):
            p_end = float(partials[idx + 1]["monotonic_offset_ms"])
        else:
            p_end = by_type_last.get("stt.final", by_type_last.get("turn.ended", p_start))
        partial_ends[str(p["event_id"])] = max(p_start, p_end)

    lookup_terminal_by_gen: dict[Any, float] = {}
    for ev in events:
        et = str(ev["type"])
        off = float(ev["monotonic_offset_ms"])
        payload = ev.get("payload") or {}
        if et in {"lookup.completed", "lookup.stale_result_discarded"}:
            gen = payload.get("lookup_generation")
            if gen is not None:
                lookup_terminal_by_gen[gen] = max(lookup_terminal_by_gen.get(gen, off), off)
        elif et == "lookup.superseded":
            gen = payload.get("superseded_generation")
            if gen is not None:
                lookup_terminal_by_gen[gen] = max(lookup_terminal_by_gen.get(gen, off), off)

    intervals: dict[str, tuple[float, float]] = {}
    for ev in events:
        eid = str(ev["event_id"])
        et = str(ev["type"])
        off = float(ev["monotonic_offset_ms"])
        payload = ev.get("payload") or {}
        end = off

        if et == "turn.audio_started":
            end = by_type_last.get("turn.ended", off)
        elif et == "stt.partial":
            end = partial_ends.get(eid, off)
        elif et == "stt.final":
            start = by_type_first.get("turn.audio_started", by_type_first.get("turn.started", off))
            intervals[eid] = (min(start, off), max(start, off))
            continue
        elif et == "lookup.started":
            gen = payload.get("lookup_generation")
            end = lookup_terminal_by_gen.get(gen, off) if gen is not None else off
        elif et == "llm.reply_text":
            start = by_type_last.get(
                "lookup.completed",
                by_type_last.get(
                    "stt.final",
                    by_type_last.get("turn.input_text", by_type_last.get("turn.ended", off)),
                ),
            )
            intervals[eid] = (min(start, off), max(start, off))
            continue
        elif et == "tts.requested":
            end = by_type_first.get(
                "tts.first_audio_received",
                by_type_first.get("tts.audio_started", off),
            )
        elif et == "tts.audio_started":
            end = by_type_last.get("tts.audio_completed", by_type_last.get("playback.cancelled", off))
        elif et == "playback.started":
            end = by_type_last.get("playback.completed", by_type_last.get("playback.cancelled", off))
        intervals[eid] = (off, max(off, end))
    return intervals


def _detect_unavailable_reasons(turn_id: str | None, events: list[dict[str, Any]]) -> list[str]:
    if not turn_id:
        return []
    reasons: list[str] = []
    types = {str(ev["type"]) for ev in events}
    for ev in events:
        if ev.get("evidence_type") == "unavailable":
            reason = f"{ev['type']}_unavailable"
            if reason not in reasons:
                reasons.append(reason)
    if "stt.final" not in types:
        reasons.append("stt.final_missing")
    if "stt.partial" not in types:
        # Check if stt.final explicitly notes partials_available=False.
        for ev in events:
            if ev["type"] == "stt.final":
                payload = ev.get("payload") or {}
                if payload.get("partials_available") is False:
                    if "stt_partials_unavailable" not in reasons:
                        reasons.append("stt_partials_unavailable")
    if "llm.reply_text" not in types:
        reasons.append("llm.reply_text_missing")
    if "playback.started" not in types:
        reasons.append("playback.started_missing")
    return reasons


def build_trace_model(
    *,
    session_id: str,
    turn_id: str | None,
    events: list[dict[str, Any]],
    session_started_iso: str | None = None,
    cross_turn_parents: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build normalized redacted waterfall spans and trace metadata for one turn (or session)."""
    ordered = sorted(events, key=lambda e: int(e["sequence"]))
    if not ordered:
        trace_id = derive_trace_id(session_id, turn_id)
        return {
            "session_id": session_id,
            "turn_id": turn_id,
            "trace_id": trace_id,
            "first_offset_ms": 0.0,
            "last_offset_ms": 0.0,
            "total_duration_ms": 0.0,
            "first_rendered_offset_ms": None,
            "evidence_counts": {"observed": 0, "inferred": 0, "unavailable": 0},
            "unavailable_reasons": [],
            "spans": [],
        }

    trace_id = str(ordered[0].get("trace_id") or derive_trace_id(session_id, turn_id))
    root_span_id = derive_turn_root_span_id(session_id, turn_id)
    origin_ns = _compute_session_origin_ns(ordered, session_started_iso)
    intervals = _compute_event_intervals(ordered)

    first_offset = min(float(ev["monotonic_offset_ms"]) for ev in ordered)
    last_offset = max(float(ev["monotonic_offset_ms"]) for ev in ordered)
    for start_ms, end_ms in intervals.values():
        first_offset = min(first_offset, start_ms)
        last_offset = max(last_offset, end_ms)

    event_ids_in_trace = {str(ev["event_id"]): ev for ev in ordered}
    has_standalone_tool_outcome = any(str(ev["type"]) == "tool.outcome" for ev in ordered)
    evidence_counts = {"observed": 0, "inferred": 0, "unavailable": 0}
    first_rendered_offset_ms: float | None = None
    for ev in ordered:
        ev_type = str(ev.get("evidence_type", "observed"))
        if ev_type in evidence_counts:
            evidence_counts[ev_type] += 1
        if ev["type"] == "playback.started" and first_rendered_offset_ms is None:
            first_rendered_offset_ms = float(ev["monotonic_offset_ms"])

    unavailable_reasons = _detect_unavailable_reasons(turn_id, ordered)
    root_kind_oi, root_kind_otel = _span_kind_for_event(
        "orchestrator", "turn.root" if turn_id else "session.root"
    )
    spans: list[dict[str, Any]] = [
        {
            "span_id": root_span_id,
            "parent_span_id": None,
            "trace_id": trace_id,
            "event_id": None,
            "parent_event_id": None,
            "sequence": int(ordered[0]["sequence"]),
            "source": "orchestrator",
            "type": "turn.root" if turn_id else "session.root",
            "label": f"Turn {turn_id}" if turn_id else f"Session {session_id}",
            "openinference_kind": root_kind_oi,
            "otel_kind": root_kind_otel,
            "evidence_type": "observed",
            "start_ms": round(first_offset, 3),
            "end_ms": round(last_offset, 3),
            "duration_ms": round(max(0.0, last_offset - first_offset), 3),
            "start_time_unix_ns": origin_ns + int(round(first_offset * 1_000_000)),
            "end_time_unix_ns": origin_ns + int(round(last_offset * 1_000_000)),
            "playback_generation": max(int(ev.get("playback_generation", 0)) for ev in ordered),
            "language": next((ev.get("language") for ev in ordered if ev.get("language")), None),
            "is_root": True,
            "is_first_rendered_marker": False,
            "is_error": any(ev["type"] == "error" for ev in ordered),
            "links": [],
            "attributes": sanitize_payload_deep(
                {
                    "session.id": session_id,
                    "caller_agent.session_id": session_id,
                    "caller_agent.turn_id": turn_id or "__session__",
                    "caller_agent.event_count": len(ordered),
                    "caller_agent.first_rendered_offset_ms": first_rendered_offset_ms,
                    "caller_agent.unavailable_reasons": unavailable_reasons,
                }
            ),
        }
    ]

    # Collect redacted input/output hints for the turn root span (OpenInference convention).
    input_value = None
    output_value = None
    for ev in ordered:
        payload = ev.get("payload") or {}
        if ev["type"] in {"stt.final", "turn.input_text"} and payload.get("text"):
            input_value = sanitize_text_deep(str(payload["text"]))
        if ev["type"] == "llm.reply_text" and payload.get("text"):
            output_value = sanitize_text_deep(str(payload["text"]))
    if input_value is not None:
        spans[0]["attributes"]["input.value"] = input_value
    if output_value is not None:
        spans[0]["attributes"]["output.value"] = output_value

    for ev in ordered:
        eid = str(ev["event_id"])
        span_id = str(ev.get("span_id") or derive_span_id(session_id, eid))
        parent_event_id = ev.get("parent_event_id")
        links: list[dict[str, Any]] = []

        if parent_event_id and str(parent_event_id) in event_ids_in_trace:
            parent_ev = event_ids_in_trace[str(parent_event_id)]
            parent_span_id = str(parent_ev.get("span_id") or derive_span_id(session_id, str(parent_event_id)))
        else:
            parent_span_id = root_span_id
            if parent_event_id and cross_turn_parents and str(parent_event_id) in cross_turn_parents:
                linked = cross_turn_parents[str(parent_event_id)]
                links.append(
                    {
                        "traceId": linked["trace_id"],
                        "spanId": linked["span_id"],
                        "attributes": [
                            {
                                "key": "caller_agent.link_kind",
                                "value": {"stringValue": "cross_turn_parent"},
                            },
                            {
                                "key": "caller_agent.parent_event_id",
                                "value": {"stringValue": str(parent_event_id)},
                            },
                        ],
                    }
                )

        start_ms, end_ms = intervals[eid]
        source = str(ev["source"])
        event_type = str(ev["type"])
        evidence_type = str(ev.get("evidence_type", "observed"))
        oi_kind, otel_kind = _span_kind_for_event(source, event_type)
        redacted_payload = sanitize_payload_deep(ev.get("payload") or {})

        attrs: dict[str, Any] = {
            "session.id": session_id,
            "openinference.span.kind": oi_kind,
            "caller_agent.session_id": session_id,
            "caller_agent.turn_id": turn_id or "__session__",
            "caller_agent.event_id": eid,
            "caller_agent.parent_event_id": parent_event_id,
            "caller_agent.sequence": int(ev["sequence"]),
            "caller_agent.source": source,
            "caller_agent.event_type": event_type,
            "caller_agent.evidence_type": evidence_type,
            "caller_agent.config_generation": int(ev.get("config_generation", 1)),
            "caller_agent.playback_generation": int(ev.get("playback_generation", 0)),
            "caller_agent.monotonic_offset_ms": round(float(ev["monotonic_offset_ms"]), 3),
            "caller_agent.wall_time_iso": ev.get("wall_time_iso"),
            "caller_agent.language": ev.get("language"),
            "caller_agent.payload": redacted_payload,
        }
        if isinstance(redacted_payload, Mapping):
            if event_type in {"stt.final", "stt.partial", "turn.input_text"} and "text" in redacted_payload:
                attrs["output.value" if source == "stt" else "input.value"] = redacted_payload["text"]
            if event_type == "llm.reply_text":
                if "text" in redacted_payload:
                    attrs["output.value"] = redacted_payload["text"]
                if redacted_payload.get("provider"):
                    attrs["llm.model_name"] = str(redacted_payload["provider"])
                if redacted_payload.get("prompt_version"):
                    attrs["caller_agent.prompt_version"] = str(redacted_payload["prompt_version"])
            if event_type == "tool.outcome":
                tool_name = redacted_payload.get("tool_name") or redacted_payload.get("name")
                if tool_name:
                    attrs["tool.name"] = str(tool_name)
                if redacted_payload.get("status"):
                    attrs["caller_agent.tool_status"] = str(redacted_payload["status"])
            if event_type == "playback.started":
                attrs["caller_agent.first_rendered_sample"] = True

        spans.append(
            {
                "span_id": span_id,
                "parent_span_id": parent_span_id,
                "trace_id": trace_id,
                "event_id": eid,
                "parent_event_id": parent_event_id,
                "sequence": int(ev["sequence"]),
                "source": source,
                "type": event_type,
                "label": _span_label(ev),
                "openinference_kind": oi_kind,
                "otel_kind": otel_kind,
                "evidence_type": evidence_type,
                "start_ms": round(start_ms, 3),
                "end_ms": round(end_ms, 3),
                "duration_ms": round(max(0.0, end_ms - start_ms), 3),
                "start_time_unix_ns": origin_ns + int(round(start_ms * 1_000_000)),
                "end_time_unix_ns": origin_ns + int(round(end_ms * 1_000_000)),
                "playback_generation": int(ev.get("playback_generation", 0)),
                "language": ev.get("language"),
                "is_root": False,
                "is_first_rendered_marker": event_type == "playback.started",
                "is_error": event_type == "error",
                "links": links,
                "attributes": attrs,
            }
        )

        # Synthesize child TOOL spans from embedded tool_events only when standalone tool.outcome
        # events were not emitted in this turn (preserves backward compatibility without duplicating).
        if (
            not has_standalone_tool_outcome
            and event_type == "llm.reply_text"
            and isinstance(redacted_payload, Mapping)
        ):
            tool_events = redacted_payload.get("tool_events")
            if isinstance(tool_events, list):
                for idx, tool_evt in enumerate(tool_events):
                    tool_dict = sanitize_payload_deep(tool_evt) if isinstance(tool_evt, Mapping) else {"raw": tool_evt}
                    tool_name = str(
                        (tool_dict.get("name") or tool_dict.get("tool") or f"tool_{idx + 1}")
                        if isinstance(tool_dict, Mapping)
                        else f"tool_{idx + 1}"
                    )
                    tool_span_id = derive_derived_span_id(session_id, turn_id, f"{eid}:tool:{idx}")
                    spans.append(
                        {
                            "span_id": tool_span_id,
                            "parent_span_id": span_id,
                            "trace_id": trace_id,
                            "event_id": eid,
                            "parent_event_id": eid,
                            "sequence": int(ev["sequence"]),
                            "source": "tool",
                            "type": "tool.outcome",
                            "label": f"Tool: {tool_name}",
                            "openinference_kind": "TOOL",
                            "otel_kind": OTEL_SPAN_KIND_CLIENT,
                            "evidence_type": "observed",
                            "start_ms": round(start_ms, 3),
                            "end_ms": round(end_ms, 3),
                            "duration_ms": round(max(0.0, end_ms - start_ms), 3),
                            "start_time_unix_ns": origin_ns + int(round(start_ms * 1_000_000)),
                            "end_time_unix_ns": origin_ns + int(round(end_ms * 1_000_000)),
                            "playback_generation": int(ev.get("playback_generation", 0)),
                            "language": ev.get("language"),
                            "is_root": False,
                            "is_first_rendered_marker": False,
                            "is_error": bool(
                                isinstance(tool_dict, Mapping)
                                and str(tool_dict.get("status", "")).lower() in {"error", "failed"}
                            ),
                            "links": [],
                            "attributes": {
                                "session.id": session_id,
                                "openinference.span.kind": "TOOL",
                                "tool.name": tool_name,
                                "caller_agent.tool_event": tool_dict,
                            },
                        }
                    )

    return {
        "session_id": session_id,
        "turn_id": turn_id,
        "trace_id": trace_id,
        "first_offset_ms": round(first_offset, 3),
        "last_offset_ms": round(last_offset, 3),
        "total_duration_ms": round(max(0.0, last_offset - first_offset), 3),
        "first_rendered_offset_ms": first_rendered_offset_ms,
        "evidence_counts": evidence_counts,
        "unavailable_reasons": unavailable_reasons,
        "spans": spans,
    }


def _to_otlp_any_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": sanitize_text_deep(value)}
    if value is None:
        return {"stringValue": ""}
    # Serialize redacted nested mappings/sequences cleanly as JSON strings for broad Phoenix compatibility.
    return {"stringValue": json.dumps(sanitize_payload_deep(value), sort_keys=True, ensure_ascii=False)}


def _to_otlp_attributes(mapping: Mapping[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for key, value in mapping.items():
        if value is None:
            continue
        result.append({"key": str(key), "value": _to_otlp_any_value(value)})
    return result


def build_otlp_trace_payload(
    *,
    trace_model: dict[str, Any],
    project_name: str = "caller-agent-local",
) -> tuple[dict[str, Any], str]:
    """Convert a trace model into an OTLP/HTTP JSON ExportTraceServiceRequest and SHA-256 digest."""
    otlp_spans: list[dict[str, Any]] = []
    for span in trace_model["spans"]:
        status_code = OTEL_STATUS_ERROR if span["is_error"] else OTEL_STATUS_OK
        status_obj: dict[str, Any] = {"code": status_code}
        if span["is_error"]:
            attrs = span.get("attributes") or {}
            payload = attrs.get("caller_agent.payload") if isinstance(attrs, Mapping) else None
            err_msg = ""
            if isinstance(payload, Mapping) and payload.get("message"):
                err_msg = sanitize_text_deep(str(payload["message"]))
            status_obj["message"] = err_msg or "Event reported error"

        otlp_span: dict[str, Any] = {
            "traceId": span["trace_id"],
            "spanId": span["span_id"],
            "name": span["label"],
            "kind": span["otel_kind"],
            "startTimeUnixNano": str(span["start_time_unix_ns"]),
            "endTimeUnixNano": str(max(span["start_time_unix_ns"], span["end_time_unix_ns"])),
            "attributes": _to_otlp_attributes(
                {
                    **span["attributes"],
                    "openinference.span.kind": span["openinference_kind"],
                }
            ),
            "status": status_obj,
        }
        if span["parent_span_id"]:
            otlp_span["parentSpanId"] = span["parent_span_id"]
        if span["links"]:
            otlp_span["links"] = span["links"]
        otlp_spans.append(otlp_span)

    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": _to_otlp_attributes(
                        {
                            "service.name": "caller-agent-local",
                            "openinference.project.name": project_name,
                            "session.id": trace_model["session_id"],
                            "caller_agent.redacted": True,
                        }
                    )
                },
                "scopeSpans": [
                    {
                        "scope": {
                            "name": INSTRUMENTATION_SCOPE_NAME,
                            "version": INSTRUMENTATION_SCOPE_VERSION,
                        },
                        "spans": otlp_spans,
                    }
                ],
            }
        ]
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return payload, digest
