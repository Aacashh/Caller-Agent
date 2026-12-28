"""Sanitized text-only pre-turn snapshot persistence for Ticket #9 replay.

Stores zero audio and scrubs any fake OTPs, PINs, bearer tokens, or API keys before writing
to an ignored local SQLite database (backend/data/replay_snapshots.sqlite3 by default).
Reuses Ticket #4's DialogueStateSnapshot schema verbatim so replay restores identical state.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.adapters.dialogue.emi_domain import sanitize_sensitive_text
from app.adapters.dialogue.prompts.emi_support import PROMPT_VERSION
from app.adapters.dialogue.state import (
    STATE_SCHEMA_VERSION,
    TOOL_SCHEMA_VERSION,
    DialogueState,
    DialogueStateSnapshot,
)
from app.fixtures.emi_cases import (
    FIXTURE_ID_DEFAULT,
    FIXTURE_REVISION,
    KNOWLEDGE_VERSION,
    SYNTHETIC_BORROWER_ALIAS,
    EMIFixtureStore,
)
from app.redaction import redact_payload

DEFAULT_SAMPLING_SETTINGS: dict[str, Any] = {
    "temperature": 0.2,
    "max_tokens": 350,
}

DEFAULT_MODEL_ID = "sarvam-105b-conversations"
DEFAULT_FIXTURE_CLOCK_MONOTONIC_MS = 1000.0
DEFAULT_FIXTURE_CLOCK_WALL_ISO = "2026-12-23T12:00:00.000Z"

AUDIO_FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "audio",
        "raw_audio",
        "audio_bytes",
        "audio_base64",
        "pcm",
        "pcm_bytes",
        "wav",
        "webm",
        "recording",
        "recording_base64",
    }
)

DEMO_SNAPSHOT_EN_ID = "snap_demo_may_correction_en"
DEMO_SNAPSHOT_HX_ID = "snap_demo_may_correction_hx"
DEMO_SNAPSHOT_HI_ID = "snap_demo_may_correction_hi"
DEMO_SNAPSHOT_IDS: tuple[str, ...] = (
    DEMO_SNAPSHOT_EN_ID,
    DEMO_SNAPSHOT_HX_ID,
    DEMO_SNAPSHOT_HI_ID,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS replay_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS replay_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    caller_language TEXT NOT NULL,
    active_month TEXT,
    verification_status TEXT NOT NULL,
    fixture_id TEXT NOT NULL,
    fixture_revision TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    is_seeded_demo INTEGER NOT NULL DEFAULT 0,
    created_at_iso TEXT NOT NULL,
    snapshot_digest TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _canonical_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _detect_audio_payload(value: Any, path: str = "") -> str | None:
    """Return the dotted field path if any forbidden audio blob is supplied."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return path or "binary"
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_str = str(key)
            key_lower = key_str.lower()
            child_path = f"{path}.{key_str}" if path else key_str
            if key_lower == "contains_audio" and item is True:
                return child_path
            if key_lower in AUDIO_FORBIDDEN_KEYS and item not in (None, "", False, [], {}):
                return child_path
            nested = _detect_audio_payload(item, child_path)
            if nested is not None:
                return nested
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for idx, item in enumerate(value):
            nested = _detect_audio_payload(item, f"{path}[{idx}]")
            if nested is not None:
                return nested
    return None


def _deep_sanitize_value(value: Any) -> Any:
    """Recursively scrub secrets, bearer tokens, API keys, and EN/HI/HX OTP/PIN codes."""
    if isinstance(value, str):
        return sanitize_sensitive_text(value)
    if isinstance(value, Mapping):
        redacted_map = redact_payload(dict(value))
        return {str(k): _deep_sanitize_value(v) for k, v in redacted_map.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_deep_sanitize_value(item) for item in value]
    return value


def _sanitize_fixture_snapshot(raw_fixture: dict[str, Any]) -> dict[str, Any]:
    """Deep-copy fixture state and scrub any accidental secrets inside summaries/notes."""
    cloned = json.loads(json.dumps(raw_fixture))
    return _deep_sanitize_value(cloned)


def _compute_core_state_digest(record: dict[str, Any]) -> str:
    """Digest the DialogueStateSnapshot bundle excluding display-only label/timestamps."""
    core = {
        "schema_version": record.get("schema_version"),
        "session_id": record.get("session_id"),
        "model_id": record.get("model_id"),
        "tool_schema_version": record.get("tool_schema_version"),
        "knowledge_version": record.get("knowledge_version"),
        "fixture_id": record.get("fixture_id"),
        "fixture_revision": record.get("fixture_revision"),
        "fixture_snapshot": record.get("fixture_snapshot"),
        "delivered_turns": record.get("delivered_turns"),
        "verification_status": record.get("verification_status"),
        "verified_alias": record.get("verified_alias"),
        "active_month": record.get("active_month"),
        "superseded_months": record.get("superseded_months"),
        "looked_up_months": record.get("looked_up_months"),
        "consent_status": record.get("consent_status"),
        "pending_action_id": record.get("pending_action_id"),
        "confirmed_actions": record.get("confirmed_actions"),
        "active_branch": record.get("active_branch"),
        "last_language": record.get("caller_language"),
        "tool_settings": record.get("tool_settings"),
        "caller_turn_text": record.get("caller_turn_text"),
        "sampling_settings": record.get("sampling_settings"),
    }
    return _canonical_digest(core)


def sanitize_snapshot_payload(
    raw: dict[str, Any],
    *,
    is_seeded_demo: bool = False,
) -> dict[str, Any]:
    """Normalize, validate audio exclusion, and deeply redact a replay snapshot payload."""
    audio_path = _detect_audio_payload(raw)
    if audio_path is not None:
        raise ValueError(
            f"Audio payloads are prohibited in text-only replay snapshots (found '{audio_path}')."
        )

    fixture_id = str(raw.get("fixture_id") or FIXTURE_ID_DEFAULT)
    raw_fixture_snapshot = raw.get("fixture_snapshot")
    if raw_fixture_snapshot is None:
        fixture_snapshot = EMIFixtureStore.for_fixture_id(fixture_id).to_dict()
    elif isinstance(raw_fixture_snapshot, dict):
        fixture_snapshot = _sanitize_fixture_snapshot(raw_fixture_snapshot)
    else:
        raise ValueError("fixture_snapshot must be a JSON object.")

    snapshot_id = sanitize_sensitive_text(
        str(raw.get("snapshot_id") or f"snap_{uuid.uuid4().hex[:12]}")
    ).strip()
    if not snapshot_id:
        snapshot_id = f"snap_{uuid.uuid4().hex[:12]}"

    caller_turn_text = sanitize_sensitive_text(str(raw.get("caller_turn_text") or "")).strip()
    if not caller_turn_text:
        raise ValueError("caller_turn_text is required and cannot be empty.")

    caller_language = str(raw.get("caller_language") or raw.get("last_language") or "en-IN")
    label = sanitize_sensitive_text(str(raw.get("label") or f"Snapshot {snapshot_id}")).strip()

    raw_turns = raw.get("delivered_turns")
    delivered_turns: list[dict[str, str]] = []
    if isinstance(raw_turns, list):
        for item in raw_turns:
            if isinstance(item, dict):
                delivered_turns.append(
                    {
                        "role": str(item.get("role") or "user"),
                        "turn_id": sanitize_sensitive_text(str(item.get("turn_id") or "turn_0000")),
                        "language": str(item.get("language") or caller_language),
                        "text": sanitize_sensitive_text(str(item.get("text") or "")),
                    }
                )

    verification_status = str(raw.get("verification_status") or "unverified")
    default_tool_settings = {
        "tool_schema_version": TOOL_SCHEMA_VERSION,
        "enforce_verification_gate": True,
        "enforce_explicit_consent_gate": True,
        "reconcile_before_retry": True,
        "confirmed_reference_only": True,
    }
    tool_settings = (
        _deep_sanitize_value(raw["tool_settings"])
        if isinstance(raw.get("tool_settings"), dict)
        else default_tool_settings
    )
    sampling_settings = (
        _deep_sanitize_value(raw["sampling_settings"])
        if isinstance(raw.get("sampling_settings"), dict)
        else copy.deepcopy(DEFAULT_SAMPLING_SETTINGS)
    )
    redacted_context = (
        _deep_sanitize_value(raw["redacted_context"])
        if isinstance(raw.get("redacted_context"), dict)
        else {}
    )
    confirmed_actions = (
        _deep_sanitize_value(raw["confirmed_actions"])
        if isinstance(raw.get("confirmed_actions"), list)
        else []
    )
    superseded_months = (
        [str(m) for m in raw["superseded_months"]]
        if isinstance(raw.get("superseded_months"), list)
        else []
    )
    looked_up_months = (
        [str(m) for m in raw["looked_up_months"]]
        if isinstance(raw.get("looked_up_months"), list)
        else []
    )
    expected_action = (
        _deep_sanitize_value(raw["expected_action"])
        if isinstance(raw.get("expected_action"), dict)
        else None
    )

    fixture_revision = str(
        raw.get("fixture_revision") or fixture_snapshot.get("fixture_revision") or FIXTURE_REVISION
    )
    schema_version = str(raw.get("schema_version") or STATE_SCHEMA_VERSION)
    created_at_iso = str(raw.get("created_at_iso") or _utc_now_iso())

    record: dict[str, Any] = {
        "snapshot_id": snapshot_id,
        "label": label,
        "schema_version": schema_version,
        "tool_schema_version": str(raw.get("tool_schema_version") or TOOL_SCHEMA_VERSION),
        "knowledge_version": str(raw.get("knowledge_version") or KNOWLEDGE_VERSION),
        "session_id": sanitize_sensitive_text(str(raw.get("session_id") or f"sess_{snapshot_id}")),
        "caller_turn_text": caller_turn_text,
        "caller_language": caller_language,
        "last_language": caller_language,
        "delivered_turns": delivered_turns,
        "verification_status": verification_status,
        "verified_alias": (
            sanitize_sensitive_text(str(raw["verified_alias"]))
            if raw.get("verified_alias") is not None
            else (SYNTHETIC_BORROWER_ALIAS if verification_status == "verified" else None)
        ),
        "active_month": str(raw["active_month"]) if raw.get("active_month") is not None else None,
        "superseded_months": superseded_months,
        "looked_up_months": looked_up_months,
        "consent_status": str(raw.get("consent_status") or "not_asked"),
        "pending_action_id": (
            sanitize_sensitive_text(str(raw["pending_action_id"]))
            if raw.get("pending_action_id") is not None
            else None
        ),
        "active_branch": str(
            raw.get("active_branch")
            or ("lookup_reconciliation" if verification_status == "verified" else "unverified")
        ),
        "fixture_id": fixture_id,
        "fixture_revision": fixture_revision,
        "fixture_snapshot": fixture_snapshot,
        "confirmed_actions": confirmed_actions,
        "tool_settings": tool_settings,
        "model_id": str(raw.get("model_id") or DEFAULT_MODEL_ID),
        "sampling_settings": sampling_settings,
        "prompt_version": str(raw.get("prompt_version") or PROMPT_VERSION),
        "redacted_context": redacted_context,
        "expected_action": expected_action,
        "fixture_clock_monotonic_ms": float(
            raw.get("fixture_clock_monotonic_ms", DEFAULT_FIXTURE_CLOCK_MONOTONIC_MS)
        ),
        "fixture_clock_wall_iso": str(
            raw.get("fixture_clock_wall_iso") or DEFAULT_FIXTURE_CLOCK_WALL_ISO
        ),
        "contains_audio": False,
        "is_seeded_demo": bool(raw.get("is_seeded_demo", is_seeded_demo)),
        "created_at_iso": created_at_iso,
    }
    record["snapshot_digest"] = _compute_core_state_digest(record)
    return record


def to_dialogue_state_snapshot(record: dict[str, Any]) -> DialogueStateSnapshot:
    """Convert a stored replay snapshot record into Ticket #4's DialogueStateSnapshot."""
    state_dict = {
        "schema_version": record["schema_version"],
        "session_id": record.get("session_id") or f"sess_{record['snapshot_id']}",
        "model_id": record["model_id"],
        "prompt_version": record["prompt_version"],
        "tool_schema_version": record.get("tool_schema_version", TOOL_SCHEMA_VERSION),
        "knowledge_version": record.get("knowledge_version", KNOWLEDGE_VERSION),
        "fixture_id": record["fixture_id"],
        "fixture_revision": record["fixture_revision"],
        "fixture_snapshot": copy.deepcopy(record["fixture_snapshot"]),
        "delivered_turns": copy.deepcopy(record["delivered_turns"]),
        "verification_status": record["verification_status"],
        "verified_alias": record.get("verified_alias"),
        "active_month": record.get("active_month"),
        "superseded_months": list(record.get("superseded_months", [])),
        "looked_up_months": list(record.get("looked_up_months", [])),
        "consent_status": record.get("consent_status", "not_asked"),
        "pending_action_id": record.get("pending_action_id"),
        "confirmed_actions": copy.deepcopy(record.get("confirmed_actions", [])),
        "active_branch": record.get("active_branch", "unverified"),
        "last_language": record.get("caller_language", "en-IN"),
        "tool_settings": copy.deepcopy(record.get("tool_settings", {})),
    }
    return DialogueStateSnapshot.from_dict(state_dict)


def build_demo_snapshots() -> list[dict[str, Any]]:
    """Build built-in synthetic text-only pre-May-dispute snapshots (zero audio)."""

    def _make_verified_after_june_snapshot(
        *,
        snapshot_id: str,
        label: str,
        caller_language: str,
        caller_turn_text: str,
        prior_turns: list[dict[str, str]],
    ) -> dict[str, Any]:
        store = EMIFixtureStore.for_fixture_id(FIXTURE_ID_DEFAULT)
        state = DialogueState(
            session_id=f"sess_{snapshot_id}",
            model_id=DEFAULT_MODEL_ID,
            fixture=store,
            prompt_version=PROMPT_VERSION,
            delivered_turns=prior_turns,
            verification_status="verified",
            verified_alias=SYNTHETIC_BORROWER_ALIAS,
            active_month="2026-06",
            looked_up_months=["2026-06"],
            consent_status="not_asked",
            active_branch="lookup_reconciliation",
            last_language=caller_language,
        )
        base = state.snapshot().to_dict()
        base.update(
            {
                "snapshot_id": snapshot_id,
                "label": label,
                "caller_turn_text": caller_turn_text,
                "caller_language": caller_language,
                "sampling_settings": copy.deepcopy(DEFAULT_SAMPLING_SETTINGS),
                "redacted_context": {
                    "scenario": "EMI-month-correction",
                    "synthetic_only": True,
                    "audio_stored": False,
                    "note": "Captured right after verified June 2026 lookup, before May correction.",
                },
                "expected_action": {
                    "tool_name": "lookup_emi_record",
                    "month": "2026-05",
                    "max_new_complaints": 0,
                },
                "fixture_clock_monotonic_ms": DEFAULT_FIXTURE_CLOCK_MONOTONIC_MS,
                "fixture_clock_wall_iso": DEFAULT_FIXTURE_CLOCK_WALL_ISO,
                "created_at_iso": DEFAULT_FIXTURE_CLOCK_WALL_ISO,
                "is_seeded_demo": True,
            }
        )
        return sanitize_snapshot_payload(base, is_seeded_demo=True)

    return [
        _make_verified_after_june_snapshot(
            snapshot_id=DEMO_SNAPSHOT_EN_ID,
            label="EN · May Correction (Post-Verification / June Check)",
            caller_language="en-IN",
            caller_turn_text="I meant May 2026, not June—my May EMI was debited but still shows overdue.",
            prior_turns=[
                {
                    "role": "user",
                    "turn_id": "turn_0001",
                    "language": "en-IN",
                    "text": "synth-aarav-01 kavach please check June EMI",
                },
                {
                    "role": "assistant",
                    "turn_id": "turn_0001",
                    "language": "en-IN",
                    "text": (
                        "The synthetic June 2026 record shows overdue with no debit reported. "
                        "Would you like me to check May 2026 instead?"
                    ),
                },
            ],
        ),
        _make_verified_after_june_snapshot(
            snapshot_id=DEMO_SNAPSHOT_HX_ID,
            label="HX · May Correction (Hinglish Post-June Check)",
            caller_language="hi-Latn",
            caller_turn_text="Nahi, May wali EMI check karo, June nahi.",
            prior_turns=[
                {
                    "role": "user",
                    "turn_id": "turn_0001",
                    "language": "hi-Latn",
                    "text": "synth-aarav-01 kavach June check karo",
                },
                {
                    "role": "assistant",
                    "turn_id": "turn_0001",
                    "language": "hi-Latn",
                    "text": (
                        "June 2026 synthetic record overdue dikh raha hai aur ismein koi debit "
                        "reported nahi hai. Kya aap May 2026 EMI check karwana chahte hain?"
                    ),
                },
            ],
        ),
        _make_verified_after_june_snapshot(
            snapshot_id=DEMO_SNAPSHOT_HI_ID,
            label="HI · May Correction (Hindi Post-June Check)",
            caller_language="hi-IN",
            caller_turn_text="मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।",
            prior_turns=[
                {
                    "role": "user",
                    "turn_id": "turn_0001",
                    "language": "hi-IN",
                    "text": "synth-aarav-01 kavach जून की किस्त जाँचें",
                },
                {
                    "role": "assistant",
                    "turn_id": "turn_0001",
                    "language": "hi-IN",
                    "text": (
                        "जून 2026 का सिंथेटिक रिकॉर्ड ओवरड्यू दिख रहा है और इसमें कोई डेबिट रिपोर्ट "
                        "नहीं है। क्या आप मई 2026 की EMI की जाँच करना चाहते हैं?"
                    ),
                },
            ],
        ),
    ]


class ReplaySnapshotStore:
    """Thread-safe local SQLite store for sanitized text-only pre-turn replay snapshots."""

    def __init__(self, db_path: str | Path = ":memory:", *, seed_defaults: bool = True) -> None:
        self._is_memory = str(db_path) == ":memory:"
        self._db_path = ":memory:" if self._is_memory else str(Path(db_path))
        if not self._is_memory:
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()
            if seed_defaults and not self._is_initial_seed_done():
                self._seed_missing_demo_snapshots_locked()
                self._conn.execute(
                    "INSERT OR REPLACE INTO replay_meta (key, value) VALUES (?, ?)",
                    ("initial_seed_done", "1"),
                )
                self._conn.commit()

    def _is_initial_seed_done(self) -> bool:
        row = self._conn.execute(
            "SELECT value FROM replay_meta WHERE key = ?",
            ("initial_seed_done",),
        ).fetchone()
        return row is not None and row["value"] == "1"

    def _upsert_locked(self, record: dict[str, Any]) -> dict[str, Any]:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO replay_snapshots (
                snapshot_id,
                label,
                schema_version,
                caller_language,
                active_month,
                verification_status,
                fixture_id,
                fixture_revision,
                prompt_version,
                is_seeded_demo,
                created_at_iso,
                snapshot_digest,
                payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["snapshot_id"],
                record["label"],
                record["schema_version"],
                record["caller_language"],
                record.get("active_month"),
                record["verification_status"],
                record["fixture_id"],
                record["fixture_revision"],
                record["prompt_version"],
                1 if record.get("is_seeded_demo") else 0,
                record["created_at_iso"],
                record["snapshot_digest"],
                json.dumps(record, sort_keys=True, ensure_ascii=True),
            ),
        )
        self._conn.commit()
        return copy.deepcopy(record)

    def _seed_missing_demo_snapshots_locked(self) -> list[dict[str, Any]]:
        added: list[dict[str, Any]] = []
        for demo in build_demo_snapshots():
            exists = self._conn.execute(
                "SELECT 1 FROM replay_snapshots WHERE snapshot_id = ?",
                (demo["snapshot_id"],),
            ).fetchone()
            if exists is None:
                added.append(self._upsert_locked(demo))
        return added

    def seed_demo_snapshots(self) -> list[dict[str, Any]]:
        """Idempotently restore any missing built-in demo snapshots."""
        with self._lock:
            added = self._seed_missing_demo_snapshots_locked()
            self._conn.execute(
                "INSERT OR REPLACE INTO replay_meta (key, value) VALUES (?, ?)",
                ("initial_seed_done", "1"),
            )
            self._conn.commit()
            return added

    def create(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Sanitize and persist a text-only snapshot (rejects audio payloads)."""
        record = sanitize_snapshot_payload(raw, is_seeded_demo=False)
        with self._lock:
            return self._upsert_locked(record)

    def capture_from_state(
        self,
        state: DialogueState,
        *,
        label: str,
        caller_turn_text: str,
        caller_language: str | None = None,
        snapshot_id: str | None = None,
        sampling_settings: dict[str, Any] | None = None,
        redacted_context: dict[str, Any] | None = None,
        expected_action: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Capture an isolated deep copy from a live DialogueState immediately before a turn."""
        base = state.snapshot().to_dict()
        base.update(
            {
                "snapshot_id": snapshot_id,
                "label": label,
                "caller_turn_text": caller_turn_text,
                "caller_language": caller_language or state.last_language or "en-IN",
                "sampling_settings": copy.deepcopy(sampling_settings or DEFAULT_SAMPLING_SETTINGS),
                "redacted_context": copy.deepcopy(redacted_context or {}),
                "expected_action": copy.deepcopy(expected_action) if expected_action else None,
            }
        )
        return self.create(base)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT payload_json
                FROM replay_snapshots
                ORDER BY is_seeded_demo DESC, created_at_iso DESC, snapshot_id ASC
                """
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def get(self, snapshot_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM replay_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload_json"])

    def delete(self, snapshot_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM replay_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()
