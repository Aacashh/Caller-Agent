"""Durable local SQLite event store and EventSink implementation (Ticket #5).

Persists ordered, redacted CallEvents with stable session_id, turn_id, event_id, parent_event_id,
trace_id, and span_id, plus a durable OTLP export queue so Phoenix outages never stall live calls.
Raw audio and credentials are strictly excluded before persistence.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.contracts.events import CallEvent
from app.observability.cost_tracker import compute_session_usage_and_cost
from app.observability.otlp_builder import build_otlp_trace_payload, build_trace_model
from app.observability.redaction_guard import sanitize_error_message, sanitize_payload_deep
from app.observability.trace_ids import (
    derive_export_id,
    derive_span_id,
    derive_trace_id,
    phoenix_session_url,
    phoenix_trace_url,
)

TERMINAL_TURN_EVENT_TYPES = frozenset(
    {"playback.completed", "playback.cancelled", "error"}
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    mode TEXT,
    fixture_id TEXT,
    started_at_iso TEXT NOT NULL,
    ended_at_iso TEXT,
    duration_ms REAL NOT NULL DEFAULT 0.0,
    event_count INTEGER NOT NULL DEFAULT 0,
    turn_count INTEGER NOT NULL DEFAULT 0,
    last_sequence INTEGER NOT NULL DEFAULT 0,
    audio_transient INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    turn_mode TEXT,
    complete_silence_ms INTEGER,
    unfinished_silence_ms INTEGER,
    turntaking_config_json TEXT
);

CREATE TABLE IF NOT EXISTS events (
    session_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    turn_id TEXT,
    parent_event_id TEXT,
    monotonic_offset_ms REAL NOT NULL,
    wall_time_iso TEXT NOT NULL,
    source TEXT NOT NULL,
    type TEXT NOT NULL,
    evidence_type TEXT NOT NULL,
    config_generation INTEGER NOT NULL,
    playback_generation INTEGER NOT NULL,
    language TEXT,
    trace_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (session_id, event_id),
    UNIQUE (session_id, sequence)
);

CREATE INDEX IF NOT EXISTS idx_events_session_turn_seq
    ON events (session_id, turn_id, sequence);

CREATE INDEX IF NOT EXISTS idx_events_trace_seq
    ON events (trace_id, sequence);

CREATE TABLE IF NOT EXISTS demo_grievances (
    session_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    reference TEXT NOT NULL,
    issue TEXT NOT NULL,
    month TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, action_id)
);

CREATE TABLE IF NOT EXISTS export_queue (
    export_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    turn_id TEXT,
    trace_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    exported_digest TEXT,
    last_event_sequence INTEGER NOT NULL,
    span_count INTEGER NOT NULL,
    ready INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_retry_at REAL NOT NULL DEFAULT 0.0,
    created_at_iso TEXT NOT NULL,
    updated_at_iso TEXT NOT NULL,
    exported_at_iso TEXT
);

CREATE INDEX IF NOT EXISTS idx_export_queue_status_retry
    ON export_queue (status, ready, next_retry_at);
"""


def _row_to_event_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "event_id": row["event_id"],
        "session_id": row["session_id"],
        "sequence": int(row["sequence"]),
        "turn_id": row["turn_id"],
        "parent_event_id": row["parent_event_id"],
        "monotonic_offset_ms": float(row["monotonic_offset_ms"]),
        "wall_time_iso": row["wall_time_iso"],
        "source": row["source"],
        "type": row["type"],
        "evidence_type": row["evidence_type"],
        "config_generation": int(row["config_generation"]),
        "playback_generation": int(row["playback_generation"]),
        "language": row["language"],
        "trace_id": row["trace_id"],
        "span_id": row["span_id"],
        "payload": json.loads(row["payload_json"]),
    }


class SQLiteEventStore:
    """Thread-safe local SQLite store for redacted CallEvents and Phoenix export queue."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        phoenix_base_url: str = "http://127.0.0.1:6006",
        phoenix_project_name: str = "caller-agent-local",
    ) -> None:
        self.db_path = Path(db_path)
        self._is_file_db = str(db_path).strip() != "" and str(db_path).strip() != ":memory:"
        self.trace_log_path: Path | None = (
            self.db_path.parent / "call_traces.jsonl" if self._is_file_db else None
        )
        self.phoenix_base_url = phoenix_base_url.strip().rstrip("/")
        self.phoenix_project_name = phoenix_project_name
        self._lock = threading.RLock()
        if self._is_file_db:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(_SCHEMA_SQL)
            # Ticket #7: idempotent column migration for existing local SQLite databases.
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
            for col_name, col_type in (
                ("turn_mode", "TEXT"),
                ("complete_silence_ms", "INTEGER"),
                ("unfinished_silence_ms", "INTEGER"),
                ("turntaking_config_json", "TEXT"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_type};")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def record_event(self, event: CallEvent) -> tuple[bool, bool]:
        """Persist one redacted CallEvent and update its trace export entry.

        Returns (inserted, trace_ready_for_export).
        """
        trace_id = event.trace_id or derive_trace_id(event.session_id, event.turn_id)
        span_id = event.span_id or derive_span_id(event.session_id, event.event_id)
        safe_payload = sanitize_payload_deep(event.payload or {})
        safe_payload_json = json.dumps(safe_payload, ensure_ascii=False, sort_keys=True)
        safe_language = (
            str(sanitize_payload_deep(event.language)) if event.language is not None else None
        )

        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO events (
                    session_id, event_id, sequence, turn_id, parent_event_id,
                    monotonic_offset_ms, wall_time_iso, source, type, evidence_type,
                    config_generation, playback_generation, language,
                    trace_id, span_id, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.session_id,
                    event.event_id,
                    int(event.sequence),
                    event.turn_id,
                    event.parent_event_id,
                    float(event.monotonic_offset_ms),
                    event.wall_time_iso,
                    event.source,
                    event.type,
                    event.evidence_type,
                    int(event.config_generation),
                    int(event.playback_generation),
                    safe_language,
                    trace_id,
                    span_id,
                    safe_payload_json,
                ),
            )
            if cursor.rowcount == 0:
                return False, False

            if event.type == "tool.outcome":
                self._save_demo_grievance(event, safe_payload)
            self._upsert_session_locked(event, safe_payload)
            trace_ready = self._upsert_export_queue_locked(
                session_id=event.session_id,
                turn_id=event.turn_id,
                trace_id=trace_id,
                event_type=event.type,
                event_sequence=int(event.sequence),
            )
            if event.type == "session.ended":
                # Ensure every turn in a finished session becomes eligible for export.
                self._conn.execute(
                    """
                    UPDATE export_queue
                    SET ready = 1
                    WHERE session_id = ? AND status = 'pending'
                    """,
                    (event.session_id,),
                )
                trace_ready = True
            self._conn.commit()
            if event.type == "session.ended" and self.trace_log_path is not None:
                self._append_trace_log_locked(event.session_id)
            return True, trace_ready

    def _save_demo_grievance(self, event, payload):
        """Mirror the verified fixture write and receipt in the same transaction as the trace."""
        if (payload.get("tool_name") not in {"reconcile_or_create_complaint", "check_complaint_status"}
                or payload.get("guardrail_blocked") or payload.get("status") != "confirmed"):
            return
        ref, action = payload.get("confirmed_demo_reference"), payload.get("action_id")
        if not action or not isinstance(ref, str) or not ref.startswith("DEMO-"):
            return
        # Only the unposted EMI dispute is supported. Do not copy caller prose.
        issue = "EMI debited but still shown as overdue"
        try:
            result = self._conn.execute(
                "INSERT INTO demo_grievances VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(session_id, action_id) DO NOTHING",
                (event.session_id, action, ref, issue, payload.get("active_month"), event.wall_time_iso),
            )
            payload["grievance_save"] = "saved" if result.rowcount else "already saved"
            payload["grievance_issue"] = issue
        except sqlite3.Error:
            payload["grievance_save"] = "failed"
        self._conn.execute(
            "UPDATE events SET payload_json=? WHERE session_id=? AND event_id=?",
            (json.dumps(payload, ensure_ascii=False, sort_keys=True), event.session_id, event.event_id),
        )

    def _append_trace_log_locked(self, session_id: str) -> None:
        """Append one compact, deeply-redacted summary line to call_traces.jsonl on session end."""
        if self.trace_log_path is None:
            return
        detail = self._build_session_detail_locked(session_id)
        if detail is None:
            return
        sess = detail["session"]
        turns_summary = [
            {
                "turn_id": t["turn_id"],
                "trace_id": t["trace_id"],
                "duration_ms": t["duration_ms"],
                "tone": t["tone"],
                "intent": t["intent"],
                "stt_preview": t["stt_preview"],
                "reply_preview": t["reply_preview"],
                "event_count": t["event_count"],
                "tool_names": [
                    str((ev.get("payload") or {}).get("tool_name"))
                    for ev in detail["events"]
                    if ev.get("turn_id") == t["turn_id"]
                    and ev.get("type") == "tool.outcome"
                    and (ev.get("payload") or {}).get("tool_name")
                ],
            }
            for t in detail["turns"]
        ]
        record = sanitize_payload_deep(
            {
                "saved_at_iso": _utc_now_iso(),
                "session_id": sess["session_id"],
                "status": sess["status"],
                "mode": sess["mode"],
                "run_kind": sess["run_kind"],
                "providers": sess["providers"],
                "duration_ms": sess["duration_ms"],
                "turn_count": sess["turn_count"],
                "usage_summary": sess["usage_summary"],
                "turns_summary": turns_summary,
            }
        )
        try:
            self.trace_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.trace_log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            logging.getLogger(__name__).warning("Trace summary unavailable. Events retained in SQLite.")

    def _upsert_session_locked(self, event: CallEvent, safe_payload: dict[str, Any]) -> None:
        mode = safe_payload.get("mode") if event.type == "session.started" else None
        fixture_id = safe_payload.get("fixture_id") if event.type == "session.started" else None
        audio_transient = (
            1
            if (event.type != "session.started" or bool(safe_payload.get("audio_transient", True)))
            else 0
        )
        ended_at = event.wall_time_iso if event.type == "session.ended" else None
        status = "ended" if event.type == "session.ended" else "active"
        # Ticket #7: persist effective turn-taking settings with session metadata.
        turn_mode: str | None = None
        complete_silence_ms: int | None = None
        unfinished_silence_ms: int | None = None
        turntaking_config_json: str | None = None
        if event.type in {"session.started", "turntaking.config_updated"}:
            tt_cfg = safe_payload.get("turntaking")
            if isinstance(tt_cfg, dict):
                raw_mode = tt_cfg.get("turn_mode")
                turn_mode = str(raw_mode) if raw_mode is not None else None
                raw_comp = tt_cfg.get("complete_silence_ms")
                complete_silence_ms = int(raw_comp) if isinstance(raw_comp, (int, float)) else None
                raw_unfin = tt_cfg.get("unfinished_silence_ms")
                unfinished_silence_ms = int(raw_unfin) if isinstance(raw_unfin, (int, float)) else None
                turntaking_config_json = json.dumps(tt_cfg, ensure_ascii=False, sort_keys=True)

        stats = self._conn.execute(
            """
            SELECT
                COUNT(*) AS event_count,
                COUNT(DISTINCT CASE WHEN turn_id IS NOT NULL THEN turn_id END) AS turn_count,
                MAX(sequence) AS last_sequence,
                MAX(monotonic_offset_ms) AS max_offset
            FROM events
            WHERE session_id = ?
            """,
            (event.session_id,),
        ).fetchone()

        existing = self._conn.execute(
            "SELECT session_id, started_at_iso, ended_at_iso, mode, fixture_id, status FROM sessions WHERE session_id = ?",
            (event.session_id,),
        ).fetchone()

        if existing is None:
            self._conn.execute(
                """
                INSERT INTO sessions (
                    session_id, mode, fixture_id, started_at_iso, ended_at_iso,
                    duration_ms, event_count, turn_count, last_sequence,
                    audio_transient, status,
                    turn_mode, complete_silence_ms, unfinished_silence_ms, turntaking_config_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.session_id,
                    mode,
                    fixture_id,
                    event.wall_time_iso,
                    ended_at,
                    float(stats["max_offset"] or 0.0),
                    int(stats["event_count"]),
                    int(stats["turn_count"]),
                    int(stats["last_sequence"]),
                    audio_transient,
                    status,
                    turn_mode,
                    complete_silence_ms,
                    unfinished_silence_ms,
                    turntaking_config_json,
                ),
            )
        else:
            effective_status = "ended" if existing["status"] == "ended" or status == "ended" else "active"
            self._conn.execute(
                """
                UPDATE sessions
                SET
                    mode = COALESCE(?, mode),
                    fixture_id = COALESCE(?, fixture_id),
                    ended_at_iso = COALESCE(?, ended_at_iso),
                    duration_ms = ?,
                    event_count = ?,
                    turn_count = ?,
                    last_sequence = ?,
                    status = ?,
                    turn_mode = COALESCE(?, turn_mode),
                    complete_silence_ms = COALESCE(?, complete_silence_ms),
                    unfinished_silence_ms = COALESCE(?, unfinished_silence_ms),
                    turntaking_config_json = COALESCE(?, turntaking_config_json)
                WHERE session_id = ?
                """,
                (
                    mode,
                    fixture_id,
                    ended_at,
                    float(stats["max_offset"] or 0.0),
                    int(stats["event_count"]),
                    int(stats["turn_count"]),
                    int(stats["last_sequence"]),
                    effective_status,
                    turn_mode,
                    complete_silence_ms,
                    unfinished_silence_ms,
                    turntaking_config_json,
                    event.session_id,
                ),
            )

    def _cross_turn_parents_locked(
        self,
        session_id: str,
        turn_id: str | None,
        events: list[dict[str, Any]],
    ) -> dict[str, dict[str, str]]:
        in_trace = {ev["event_id"] for ev in events}
        missing_parent_ids = [
            ev["parent_event_id"]
            for ev in events
            if ev["parent_event_id"] and ev["parent_event_id"] not in in_trace
        ]
        if not missing_parent_ids:
            return {}
        placeholders = ",".join("?" for _ in missing_parent_ids)
        rows = self._conn.execute(
            f"""
            SELECT event_id, trace_id, span_id
            FROM events
            WHERE session_id = ? AND event_id IN ({placeholders})
            """,
            (session_id, *missing_parent_ids),
        ).fetchall()
        return {
            row["event_id"]: {"trace_id": row["trace_id"], "span_id": row["span_id"]}
            for row in rows
        }

    def _upsert_export_queue_locked(
        self,
        *,
        session_id: str,
        turn_id: str | None,
        trace_id: str,
        event_type: str,
        event_sequence: int,
    ) -> bool:
        if turn_id is None:
            rows = self._conn.execute(
                """
                SELECT * FROM events
                WHERE session_id = ? AND turn_id IS NULL
                ORDER BY sequence ASC
                """,
                (session_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM events
                WHERE session_id = ? AND turn_id = ?
                ORDER BY sequence ASC
                """,
                (session_id, turn_id),
            ).fetchall()

        events = [_row_to_event_dict(r) for r in rows]
        sess_row = self._conn.execute(
            "SELECT started_at_iso FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        session_started_iso = sess_row["started_at_iso"] if sess_row else None
        cross_parents = self._cross_turn_parents_locked(session_id, turn_id, events)

        trace_model = build_trace_model(
            session_id=session_id,
            turn_id=turn_id,
            events=events,
            session_started_iso=session_started_iso,
            cross_turn_parents=cross_parents,
        )
        otlp_payload, digest = build_otlp_trace_payload(
            trace_model=trace_model,
            project_name=self.phoenix_project_name,
        )
        payload_json = json.dumps(otlp_payload, ensure_ascii=False, separators=(",", ":"))
        export_id = derive_export_id(session_id, trace_id)
        now_iso = _utc_now_iso()
        is_ready = 1 if (
            event_type in TERMINAL_TURN_EVENT_TYPES
            or (turn_id is None and event_type == "session.ended")
        ) else 0

        existing = self._conn.execute(
            "SELECT export_id, status, exported_digest, ready FROM export_queue WHERE export_id = ?",
            (export_id,),
        ).fetchone()

        if existing is None:
            self._conn.execute(
                """
                INSERT INTO export_queue (
                    export_id, session_id, turn_id, trace_id,
                    payload_json, payload_digest, exported_digest,
                    last_event_sequence, span_count, ready, status,
                    attempts, last_error, next_retry_at,
                    created_at_iso, updated_at_iso, exported_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, 'pending', 0, NULL, 0.0, ?, ?, NULL)
                """,
                (
                    export_id,
                    session_id,
                    turn_id,
                    trace_id,
                    payload_json,
                    digest,
                    event_sequence,
                    len(trace_model["spans"]),
                    is_ready,
                    now_iso,
                    now_iso,
                ),
            )
            return bool(is_ready)

        effective_ready = 1 if (existing["ready"] or is_ready) else 0
        # Never re-queue an already-exported identical digest.
        if existing["exported_digest"] == digest and existing["status"] == "exported":
            return False

        self._conn.execute(
            """
            UPDATE export_queue
            SET
                payload_json = ?,
                payload_digest = ?,
                last_event_sequence = ?,
                span_count = ?,
                ready = ?,
                status = CASE WHEN exported_digest = ? THEN 'exported' ELSE 'pending' END,
                updated_at_iso = ?
            WHERE export_id = ?
            """,
            (
                payload_json,
                digest,
                event_sequence,
                len(trace_model["spans"]),
                effective_ready,
                digest,
                now_iso,
                export_id,
            ),
        )
        return bool(effective_ready)

    def fetch_pending_exports(
        self,
        *,
        now_epoch: float,
        limit: int = 20,
        include_unready: bool = False,
        ignore_backoff: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            conditions = ["status = 'pending'"]
            params: list[Any] = []
            if not include_unready:
                conditions.append("ready = 1")
            if not ignore_backoff:
                conditions.append("next_retry_at <= ?")
                params.append(now_epoch)
            params.append(limit)
            sql = (
                "SELECT export_id, session_id, turn_id, trace_id, payload_json, "
                "payload_digest, attempts, last_event_sequence, span_count "
                f"FROM export_queue WHERE {' AND '.join(conditions)} "
                "ORDER BY last_event_sequence ASC LIMIT ?"
            )
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def mark_export_succeeded(self, export_id: str, sent_digest: str) -> None:
        now_iso = _utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                UPDATE export_queue
                SET
                    exported_digest = ?,
                    exported_at_iso = ?,
                    last_error = NULL,
                    attempts = attempts + 1,
                    next_retry_at = 0.0,
                    status = CASE WHEN payload_digest = ? THEN 'exported' ELSE 'pending' END,
                    updated_at_iso = ?
                WHERE export_id = ?
                """,
                (sent_digest, now_iso, sent_digest, now_iso, export_id),
            )
            self._conn.commit()

    def mark_export_failed(
        self,
        export_id: str,
        error: BaseException | str,
        *,
        next_retry_at: float,
        permanent: bool = False,
    ) -> None:
        now_iso = _utc_now_iso()
        safe_error = sanitize_error_message(error)
        new_status = "failed" if permanent else "pending"
        with self._lock:
            self._conn.execute(
                """
                UPDATE export_queue
                SET
                    status = ?,
                    attempts = attempts + 1,
                    last_error = ?,
                    next_retry_at = ?,
                    updated_at_iso = ?
                WHERE export_id = ?
                """,
                (new_status, safe_error, next_retry_at, now_iso, export_id),
            )
            self._conn.commit()

    def get_export_summary(self) -> dict[str, Any]:
        with self._lock:
            counts = self._conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                    SUM(CASE WHEN status = 'exported' THEN 1 ELSE 0 END) AS exported_count,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count,
                    COUNT(*) AS total_count,
                    MAX(exported_at_iso) AS last_exported_at_iso
                FROM export_queue
                """
            ).fetchone()
            err_row = self._conn.execute(
                """
                SELECT last_error FROM export_queue
                WHERE last_error IS NOT NULL
                ORDER BY updated_at_iso DESC LIMIT 1
                """
            ).fetchone()
            return {
                "pending_count": int(counts["pending_count"] or 0),
                "exported_count": int(counts["exported_count"] or 0),
                "failed_count": int(counts["failed_count"] or 0),
                "total_count": int(counts["total_count"] or 0),
                "last_exported_at_iso": counts["last_exported_at_iso"],
                "last_error": sanitize_error_message(err_row["last_error"]) if err_row else None,
            }

    def list_sessions(self, *, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(200, int(limit)))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT
                    s.*,
                    COALESCE(q.pending_exports, 0) AS pending_exports,
                    COALESCE(q.exported_traces, 0) AS exported_traces,
                    COALESCE(q.failed_exports, 0) AS failed_exports
                FROM sessions s
                LEFT JOIN (
                    SELECT
                        session_id,
                        SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_exports,
                        SUM(CASE WHEN status = 'exported' THEN 1 ELSE 0 END) AS exported_traces,
                        SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_exports
                    FROM export_queue
                    GROUP BY session_id
                ) q ON q.session_id = s.session_id
                ORDER BY s.started_at_iso DESC, s.rowid DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            results: list[dict[str, Any]] = []
            for row in rows:
                sid = row["session_id"]
                ev_rows = self._conn.execute(
                    """
                    SELECT * FROM events
                    WHERE session_id = ?
                    ORDER BY sequence ASC
                    """,
                    (sid,),
                ).fetchall()
                ev_dicts = [_row_to_event_dict(r) for r in ev_rows]
                row_dict = {
                    "session_id": sid,
                    "mode": row["mode"],
                    "fixture_id": row["fixture_id"],
                    "started_at_iso": row["started_at_iso"],
                    "ended_at_iso": row["ended_at_iso"],
                    "duration_ms": round(float(row["duration_ms"]), 3),
                    "event_count": int(row["event_count"]),
                    "turn_count": int(row["turn_count"]),
                    "last_sequence": int(row["last_sequence"]),
                    "audio_transient": bool(row["audio_transient"]),
                    "status": row["status"],
                    "turn_mode": row["turn_mode"],
                    "complete_silence_ms": row["complete_silence_ms"],
                    "unfinished_silence_ms": row["unfinished_silence_ms"],
                    "turntaking_config": (
                        json.loads(row["turntaking_config_json"])
                        if row["turntaking_config_json"]
                        else None
                    ),
                    "pending_exports": int(row["pending_exports"]),
                    "exported_traces": int(row["exported_traces"]),
                    "failed_exports": int(row["failed_exports"]),
                    "phoenix_session_url": phoenix_session_url(
                        self.phoenix_base_url, sid
                    ),
                }
                usage_summary = compute_session_usage_and_cost(ev_dicts, row_dict)
                row_dict["run_kind"] = usage_summary["run_kind"]
                row_dict["providers"] = usage_summary["providers"]
                row_dict["usage_summary"] = usage_summary
                results.append(row_dict)
            return results

    def get_session_events(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM events
                WHERE session_id = ?
                ORDER BY sequence ASC
                """,
                (session_id,),
            ).fetchall()
            return [_row_to_event_dict(r) for r in rows]

    def _build_session_detail_locked(self, session_id: str) -> dict[str, Any] | None:
        sess_row = self._conn.execute(
            "SELECT * FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if sess_row is None:
            return None
        ev_rows = self._conn.execute(
            """
            SELECT * FROM events
            WHERE session_id = ?
            ORDER BY sequence ASC
            """,
            (session_id,),
        ).fetchall()
        events = [_row_to_event_dict(r) for r in ev_rows]
        export_rows = self._conn.execute(
            "SELECT trace_id, turn_id, status, attempts, last_error, exported_at_iso FROM export_queue WHERE session_id = ?",
            (session_id,),
        ).fetchall()
        exports_by_trace = {row["trace_id"]: dict(row) for row in export_rows}

        turns_map: dict[str, list[dict[str, Any]]] = {}
        turn_order: list[str] = []
        for ev in events:
            tid = ev["turn_id"]
            if not tid:
                continue
            if tid not in turns_map:
                turns_map[tid] = []
                turn_order.append(tid)
            turns_map[tid].append(ev)

        turns: list[dict[str, Any]] = []
        for tid in turn_order:
            t_events = turns_map[tid]
            model = build_trace_model(
                session_id=session_id,
                turn_id=tid,
                events=t_events,
                session_started_iso=sess_row["started_at_iso"],
            )
            exp = exports_by_trace.get(model["trace_id"])
            stt_preview = None
            reply_preview = None
            tone = intent = None
            for ev in t_events:
                payload = ev.get("payload") or {}
                if ev["type"] in {"stt.final", "llm.reply_text"}:
                    tone = payload.get("tone") or tone
                    intent = payload.get("intent") or intent
                if ev["type"] in {"stt.final", "turn.input_text"} and payload.get("text"):
                    stt_preview = str(payload["text"])
                elif ev["type"] == "llm.reply_text" and payload.get("text"):
                    reply_preview = str(payload["text"])

            turns.append(
                {
                    "turn_id": tid,
                    "session_id": session_id,
                    "trace_id": model["trace_id"],
                    "phoenix_trace_url": phoenix_trace_url(
                        self.phoenix_base_url, model["trace_id"]
                    ),
                    "export_status": exp["status"] if exp else "pending",
                    "export_attempts": int(exp["attempts"]) if exp else 0,
                    "export_last_error": sanitize_error_message(exp["last_error"]) if exp else None,
                    "first_offset_ms": model["first_offset_ms"],
                    "last_offset_ms": model["last_offset_ms"],
                    "duration_ms": model["total_duration_ms"],
                    "first_rendered_offset_ms": model["first_rendered_offset_ms"],
                    "event_count": len(t_events),
                    "evidence_counts": model["evidence_counts"],
                    "unavailable_reasons": model["unavailable_reasons"],
                    "tone": tone,
                    "intent": intent,
                    "stt_preview": stt_preview,
                    "reply_preview": reply_preview,
                }
            )

        session_trace_id = derive_trace_id(session_id, None)
        session_dict = {
            "session_id": sess_row["session_id"],
            "mode": sess_row["mode"],
            "fixture_id": sess_row["fixture_id"],
            "started_at_iso": sess_row["started_at_iso"],
            "ended_at_iso": sess_row["ended_at_iso"],
            "duration_ms": round(float(sess_row["duration_ms"]), 3),
            "event_count": int(sess_row["event_count"]),
            "turn_count": int(sess_row["turn_count"]),
            "last_sequence": int(sess_row["last_sequence"]),
            "audio_transient": bool(sess_row["audio_transient"]),
            "status": sess_row["status"],
            "turn_mode": sess_row["turn_mode"],
            "complete_silence_ms": sess_row["complete_silence_ms"],
            "unfinished_silence_ms": sess_row["unfinished_silence_ms"],
            "turntaking_config": (
                json.loads(sess_row["turntaking_config_json"])
                if sess_row["turntaking_config_json"]
                else None
            ),
            "session_trace_id": session_trace_id,
            "phoenix_session_url": phoenix_session_url(self.phoenix_base_url, session_id),
        }
        usage_summary = compute_session_usage_and_cost(events, session_dict)
        session_dict["run_kind"] = usage_summary["run_kind"]
        session_dict["providers"] = usage_summary["providers"]
        session_dict["usage_summary"] = usage_summary
        return {
            "session": session_dict,
            "turns": turns,
            "events": events,
        }

    def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._build_session_detail_locked(session_id)

    def get_turn_waterfall(self, session_id: str, turn_id: str) -> dict[str, Any] | None:
        normalized_turn_id = None if turn_id == "__session__" else turn_id
        with self._lock:
            sess_row = self._conn.execute(
                "SELECT started_at_iso FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if sess_row is None:
                return None
            if normalized_turn_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE session_id = ? AND turn_id IS NULL ORDER BY sequence ASC",
                    (session_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE session_id = ? AND turn_id = ? ORDER BY sequence ASC",
                    (session_id, normalized_turn_id),
                ).fetchall()
            if not rows:
                return None
            events = [_row_to_event_dict(r) for r in rows]
            cross_parents = self._cross_turn_parents_locked(session_id, normalized_turn_id, events)
            model = build_trace_model(
                session_id=session_id,
                turn_id=normalized_turn_id,
                events=events,
                session_started_iso=sess_row["started_at_iso"],
                cross_turn_parents=cross_parents,
            )
            exp = self._conn.execute(
                "SELECT status, attempts, last_error, exported_at_iso FROM export_queue WHERE export_id = ?",
                (derive_export_id(session_id, model["trace_id"]),),
            ).fetchone()

        return {
            **model,
            "turn_id": turn_id,
            "phoenix_trace_url": phoenix_trace_url(self.phoenix_base_url, model["trace_id"]),
            "export_status": exp["status"] if exp else "pending",
            "export_attempts": int(exp["attempts"]) if exp else 0,
            "export_last_error": sanitize_error_message(exp["last_error"]) if exp else None,
            "exported_at_iso": exp["exported_at_iso"] if exp else None,
        }


class SQLiteEventSink:
    """EventBus subscriber writing CallEvents to SQLite and notifying the async exporter."""

    def __init__(
        self,
        store: SQLiteEventStore,
        *,
        on_trace_ready: Callable[[], None] | None = None,
    ) -> None:
        self.store = store
        self._on_trace_ready = on_trace_ready

    def set_ready_callback(self, callback: Callable[[], None] | None) -> None:
        self._on_trace_ready = callback

    async def handle_event(self, event: CallEvent) -> None:
        inserted, trace_ready = self.store.record_event(event)
        if inserted and trace_ready and self._on_trace_ready is not None:
            self._on_trace_ready()
