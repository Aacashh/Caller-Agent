"""Read-only local history, turn waterfall, and Phoenix health APIs (Ticket #5)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.observability.cost_tracker import compute_overall_summary
from app.observability.phoenix_exporter import PhoenixExporter
from app.observability.phoenix_process import PhoenixProcessManager, is_phoenix_installed
from app.observability.redaction_guard import sanitize_payload_deep
from app.observability.sqlite_sink import SQLiteEventStore


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _display_trace_log_path(store: SQLiteEventStore | None) -> str | None:
    if store is None or store.trace_log_path is None:
        return None
    repo_root = Path(__file__).resolve().parents[3]
    try:
        return store.trace_log_path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return store.trace_log_path.as_posix()


def create_history_router(
    *,
    store: SQLiteEventStore | None,
    exporter: PhoenixExporter | None,
    process_manager: PhoenixProcessManager | None,
    phoenix_base_url: str,
) -> APIRouter:
    """Build strictly read-only GET endpoints powering the Inspector/Waterfall UI."""
    router = APIRouter(prefix="/api/observability", tags=["observability"])

    @router.get("/health")
    async def observability_health() -> dict[str, Any]:
        if exporter is not None:
            payload = await exporter.get_health()
        elif store is not None:
            summary = store.get_export_summary()
            status = "pending" if summary["pending_count"] > 0 else "unavailable"
            payload = {
                "status": status,
                "collector_reachable": False,
                **summary,
                "phoenix_ui_url": phoenix_base_url.rstrip("/"),
                "phoenix_project_url": phoenix_base_url.rstrip("/"),
                "otlp_endpoint": f"{phoenix_base_url.rstrip('/')}/v1/traces",
                "project_name": "caller-agent-local",
                "phoenix_installed": is_phoenix_installed(),
                "db_enabled": True,
            }
        else:
            payload = {
                "status": "unavailable",
                "collector_reachable": False,
                "pending_count": 0,
                "exported_count": 0,
                "failed_count": 0,
                "total_count": 0,
                "last_exported_at_iso": None,
                "last_error": "Local SQLite observability store is disabled.",
                "phoenix_ui_url": phoenix_base_url.rstrip("/"),
                "phoenix_project_url": phoenix_base_url.rstrip("/"),
                "otlp_endpoint": f"{phoenix_base_url.rstrip('/')}/v1/traces",
                "project_name": "caller-agent-local",
                "phoenix_installed": is_phoenix_installed(),
                "db_enabled": False,
            }
        if process_manager is not None:
            payload["phoenix_process"] = process_manager.get_status(probe=False)
        else:
            payload["phoenix_process"] = {
                "base_url": phoenix_base_url.rstrip("/"),
                "installed": is_phoenix_installed(),
                "reachable": bool(payload["collector_reachable"]),
                "managed_running": False,
                "message": (
                    "arize-phoenix package/CLI is not installed in this environment."
                    if not is_phoenix_installed()
                    else None
                ),
            }
        return payload

    @router.get("/sessions")
    async def list_persisted_sessions(
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        if store is None:
            return {
                "sessions": [],
                "overall_summary": compute_overall_summary([]),
                "db_enabled": False,
                "trace_log_path": None,
            }
        sessions = store.list_sessions(limit=limit)
        return {
            "sessions": sessions,
            "overall_summary": compute_overall_summary(sessions),
            "db_enabled": True,
            "trace_log_path": _display_trace_log_path(store),
        }

    @router.get("/export")
    async def export_traces(
        session_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=200),
    ) -> dict[str, Any]:
        if store is None:
            if session_id is not None:
                raise HTTPException(status_code=404, detail="Observability store is disabled.")
            return {
                "exported_at_iso": _utc_now_iso(),
                "scope": "all",
                "overall_summary": compute_overall_summary([]),
                "sessions": [],
            }
        if session_id is not None:
            detail = store.get_session_detail(session_id)
            if detail is None:
                raise HTTPException(status_code=404, detail="Session not found.")
            safe_detail = sanitize_payload_deep(detail)
            return {
                "exported_at_iso": _utc_now_iso(),
                "scope": "session",
                "overall_summary": compute_overall_summary([safe_detail["session"]]),
                "sessions": [safe_detail],
            }
        session_summaries = store.list_sessions(limit=limit)
        details: list[dict[str, Any]] = []
        for s in session_summaries:
            detail = store.get_session_detail(s["session_id"])
            if detail is not None:
                details.append(sanitize_payload_deep(detail))
        return {
            "exported_at_iso": _utc_now_iso(),
            "scope": "all",
            "overall_summary": compute_overall_summary(session_summaries),
            "sessions": details,
        }

    @router.get("/sessions/{session_id}")
    async def get_persisted_session(session_id: str) -> dict[str, Any]:
        if store is None:
            raise HTTPException(status_code=404, detail="Observability store is disabled.")
        detail = store.get_session_detail(session_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        return detail

    @router.get("/sessions/{session_id}/turns/{turn_id}")
    async def get_turn_waterfall(session_id: str, turn_id: str) -> dict[str, Any]:
        if store is None:
            raise HTTPException(status_code=404, detail="Observability store is disabled.")
        waterfall = store.get_turn_waterfall(session_id, turn_id)
        if waterfall is None:
            raise HTTPException(status_code=404, detail="Turn not found.")
        return waterfall

    return router
