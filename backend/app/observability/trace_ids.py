"""Deterministic W3C trace/span ID helpers and Phoenix redirect URL builders (Ticket #5)."""

from __future__ import annotations

import hashlib
from urllib.parse import quote

ZERO_TRACE_ID = "0" * 32
ZERO_SPAN_ID = "0" * 16


def _sha256_hex(seed: str, length: int) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]
    # W3C Trace Context forbids all-zero IDs.
    if set(digest) == {"0"}:
        return "0" * (length - 1) + "1"
    return digest


def derive_trace_id(session_id: str, turn_id: str | None) -> str:
    """Return a stable 32-char lowercase hex OTel trace_id (one trace per turn, grouped by call)."""
    scope = turn_id if turn_id else "__session__"
    return _sha256_hex(f"caller-agent:trace:v1:{session_id}:{scope}", 32)


def derive_span_id(session_id: str, event_id: str) -> str:
    """Return a stable 16-char lowercase hex OTel span_id for a CallEvent."""
    return _sha256_hex(f"caller-agent:span:v1:{session_id}:{event_id}", 16)


def derive_turn_root_span_id(session_id: str, turn_id: str | None) -> str:
    """Return a stable 16-char lowercase hex OTel span_id for a turn (or session) root span."""
    scope = turn_id if turn_id else "__session__"
    return _sha256_hex(f"caller-agent:root-span:v1:{session_id}:{scope}", 16)


def derive_derived_span_id(session_id: str, turn_id: str | None, key: str) -> str:
    """Return a stable 16-char lowercase hex span_id for derived spans (e.g. tool sub-spans)."""
    scope = turn_id if turn_id else "__session__"
    return _sha256_hex(f"caller-agent:derived-span:v1:{session_id}:{scope}:{key}", 16)


def derive_export_id(session_id: str, trace_id: str) -> str:
    """Return a stable export queue ID so retries never create duplicate queue entries."""
    return f"exp_{_sha256_hex(f'caller-agent:export:v1:{session_id}:{trace_id}', 24)}"


def phoenix_trace_url(base_url: str, trace_id: str) -> str:
    """Build Arize Phoenix's official redirect URL for an OpenTelemetry trace_id."""
    normalized = base_url.strip().rstrip("/")
    return f"{normalized}/redirects/traces/{quote(trace_id, safe='')}"


def phoenix_session_url(base_url: str, session_id: str) -> str:
    """Build Arize Phoenix's official redirect URL for an OpenInference session.id."""
    normalized = base_url.strip().rstrip("/")
    return f"{normalized}/redirects/sessions/{quote(session_id, safe='')}"


def phoenix_project_url(base_url: str, project_name: str) -> str:
    """Build Arize Phoenix's official redirect URL for a project name."""
    normalized = base_url.strip().rstrip("/")
    return f"{normalized}/redirects/projects/{quote(project_name, safe='')}"
