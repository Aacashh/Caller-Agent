"""Serializable, independently restorable pre-turn dialogue state (for Ticket #4 and #9)."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from app.adapters.dialogue.emi_domain import sanitize_sensitive_text
from app.adapters.dialogue.prompts.emi_support import PROMPT_VERSION
from app.fixtures.emi_cases import EMIFixtureStore, KNOWLEDGE_VERSION

STATE_SCHEMA_VERSION = "dialogue-state-v1"
TOOL_SCHEMA_VERSION = "emi-tools-v1"

VerificationStatus = Literal["unverified", "verified", "failed"]
ConsentStatus = Literal["not_asked", "pending", "granted", "declined"]


def _canonical_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


@dataclass(slots=True)
class DialogueStateSnapshot:
    """Immutable-by-copy pre-turn state bundle enabling clean replay/comparison in Ticket #9."""

    data: dict[str, Any]
    digest: str

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self.data)

    def to_json(self) -> str:
        return json.dumps(self.data, sort_keys=True, ensure_ascii=True)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DialogueStateSnapshot":
        cloned = json.loads(json.dumps(raw))
        return cls(data=cloned, digest=_canonical_digest(cloned))

    @classmethod
    def from_json(cls, serialized: str) -> "DialogueStateSnapshot":
        raw = json.loads(serialized)
        return cls.from_dict(raw)


@dataclass(slots=True)
class DialogueState:
    """Mutable per-session state isolated strictly to one dialogue adapter instance."""

    session_id: str
    model_id: str
    fixture: EMIFixtureStore
    prompt_version: str = PROMPT_VERSION
    tool_schema_version: str = TOOL_SCHEMA_VERSION
    knowledge_version: str = KNOWLEDGE_VERSION
    delivered_turns: list[dict[str, str]] = field(default_factory=list)
    verification_status: VerificationStatus = "unverified"
    verified_alias: str | None = None
    active_month: str | None = None
    superseded_months: list[str] = field(default_factory=list)
    looked_up_months: list[str] = field(default_factory=list)
    consent_status: ConsentStatus = "not_asked"
    pending_action_id: str | None = None
    confirmed_actions: list[dict[str, Any]] = field(default_factory=list)
    active_branch: str = "unverified"
    call_direction: str | None = None
    last_language: str | None = None
    # Ticket #7: track truncation metadata outside delivered_turns (only serialized if non-empty).
    truncation_notes: list[dict[str, Any]] = field(default_factory=list)
    tool_settings: dict[str, Any] = field(
        default_factory=lambda: {
            "tool_schema_version": TOOL_SCHEMA_VERSION,
            "enforce_verification_gate": True,
            "enforce_explicit_consent_gate": True,
            "reconcile_before_retry": True,
            "confirmed_reference_only": True,
        }
    )

    def stable_action_id(self, month: str) -> str:
        if self.pending_action_id:
            return self.pending_action_id
        compact_month = month.replace("-", "")
        safe_session = "".join(ch for ch in self.session_id if ch.isalnum())[-8:] or "session"
        action_id = f"act_{safe_session}_{compact_month}_01"
        self.pending_action_id = action_id
        return action_id

    def record_delivered_turn(
        self,
        *,
        role: Literal["user", "assistant"],
        text: str,
        turn_id: str,
        language: str | None,
    ) -> None:
        self.delivered_turns.append(
            {
                "role": role,
                "turn_id": turn_id,
                "language": language or "en-IN",
                # Keep sensitive OTP/PIN values strictly out of stored dialogue history.
                "text": sanitize_sensitive_text(text),
            }
        )

    def truncate_last_assistant_reply(
        self,
        *,
        heard_text: str,
        turn_id: str | None = None,
        truncation_certainty: str = "estimated",
        clarification_needed: bool = False,
        clarification_note: str | None = None,
    ) -> dict[str, Any]:
        """Replace or remove the interrupted assistant turn so unheard tails never stay in history."""
        target_idx: int | None = None
        for idx in range(len(self.delivered_turns) - 1, -1, -1):
            entry = self.delivered_turns[idx]
            if entry.get("role") != "assistant":
                continue
            if turn_id is None or entry.get("turn_id") == turn_id:
                target_idx = idx
                break

        cleaned_heard = sanitize_sensitive_text(heard_text.strip()) if heard_text.strip() else ""
        replaced_turn_id = turn_id
        updated = False
        if target_idx is not None:
            replaced_turn_id = self.delivered_turns[target_idx].get("turn_id")
            updated = True
            if cleaned_heard:
                self.delivered_turns[target_idx] = {
                    **self.delivered_turns[target_idx],
                    "text": cleaned_heard,
                }
            else:
                self.delivered_turns.pop(target_idx)

        note: dict[str, Any] = {
            "turn_id": replaced_turn_id,
            "updated_history": updated,
            "heard_char_count": len(cleaned_heard),
            "truncation_certainty": truncation_certainty,
            "clarification_needed": clarification_needed,
            "clarification_note": clarification_note,
        }
        self.truncation_notes.append(note)
        return note

    def record_confirmed_action(self, complaint: dict[str, Any]) -> None:
        if complaint.get("status") != "confirmed" or not complaint.get("demo_reference"):
            return
        aid = str(complaint["action_id"])
        for existing in self.confirmed_actions:
            if existing.get("action_id") == aid:
                return
        self.confirmed_actions.append(
            {
                "action_id": aid,
                "month": complaint.get("month"),
                "status": "confirmed",
                "demo_reference": complaint.get("demo_reference"),
            }
        )

    def latest_confirmed_reference(self) -> str | None:
        if not self.confirmed_actions:
            return None
        return str(self.confirmed_actions[-1].get("demo_reference") or "") or None

    def summary_for_prompt(self) -> dict[str, Any]:
        return {
            "verification_status": self.verification_status,
            "active_month": self.active_month,
            "superseded_months": list(self.superseded_months),
            "consent_status": self.consent_status,
            "pending_action_id": self.pending_action_id,
            "confirmed_actions": copy.deepcopy(self.confirmed_actions),
            "active_branch": self.active_branch,
            "fixture_id": self.fixture.fixture_id,
            "fixture_revision": self.fixture.fixture_revision,
        }

    def snapshot(self) -> DialogueStateSnapshot:
        """Capture a deep, JSON-round-tripped independent pre-turn snapshot."""
        payload = {
            "schema_version": STATE_SCHEMA_VERSION,
            "session_id": self.session_id,
            "model_id": self.model_id,
            "prompt_version": self.prompt_version,
            "tool_schema_version": self.tool_schema_version,
            "knowledge_version": self.knowledge_version,
            "fixture_id": self.fixture.fixture_id,
            "fixture_revision": self.fixture.fixture_revision,
            "fixture_snapshot": self.fixture.to_dict(),
            "delivered_turns": copy.deepcopy(self.delivered_turns),
            "verification_status": self.verification_status,
            "verified_alias": self.verified_alias,
            "active_month": self.active_month,
            "superseded_months": list(self.superseded_months),
            "looked_up_months": list(self.looked_up_months),
            "consent_status": self.consent_status,
            "pending_action_id": self.pending_action_id,
            "confirmed_actions": copy.deepcopy(self.confirmed_actions),
            "active_branch": self.active_branch,
            "last_language": self.last_language,
            "tool_settings": copy.deepcopy(self.tool_settings),
        }
        if self.call_direction:
            payload["call_direction"] = self.call_direction
        if self.truncation_notes:
            payload["truncation_notes"] = copy.deepcopy(self.truncation_notes)
        return DialogueStateSnapshot.from_dict(payload)

    def restore(self, snapshot: DialogueStateSnapshot | dict[str, Any]) -> None:
        """Replace state from a deep independent copy so prior and new runs stay isolated."""
        snap = (
            snapshot
            if isinstance(snapshot, DialogueStateSnapshot)
            else DialogueStateSnapshot.from_dict(snapshot)
        )
        data = snap.to_dict()
        self.session_id = str(data["session_id"])
        self.model_id = str(data["model_id"])
        self.prompt_version = str(data.get("prompt_version", PROMPT_VERSION))
        self.tool_schema_version = str(data.get("tool_schema_version", TOOL_SCHEMA_VERSION))
        self.knowledge_version = str(data.get("knowledge_version", KNOWLEDGE_VERSION))
        self.fixture = EMIFixtureStore.from_dict(dict(data["fixture_snapshot"]))
        self.call_direction = data.get("call_direction")
        self.delivered_turns = list(data.get("delivered_turns", []))
        self.verification_status = data.get("verification_status", "unverified")
        self.verified_alias = data.get("verified_alias")
        self.active_month = data.get("active_month")
        self.superseded_months = list(data.get("superseded_months", []))
        self.looked_up_months = list(data.get("looked_up_months", []))
        self.consent_status = data.get("consent_status", "not_asked")
        self.pending_action_id = data.get("pending_action_id")
        self.confirmed_actions = list(data.get("confirmed_actions", []))
        self.active_branch = str(data.get("active_branch", "unverified"))
        self.last_language = data.get("last_language")
        self.truncation_notes = list(data.get("truncation_notes", []))
        self.tool_settings = dict(data.get("tool_settings", {}))
