"""Provider-independent EMI lookup generation, slow-update, and stale-result coordinator (Ticket #8).

Tracks `active_month` and monotonic `lookup_generation` strictly outside the LLM/provider
so mid-lookup corrections (e.g. June -> May) suppress pending contextual updates, retire
obsolete update playback, and discard stale results BEFORE they reach dialogue state,
prompt history, TTS synthesis, or complaint tools.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from app.adapters.dialogue.emi_domain import (
    classify_complaint_followup,
    classify_consent_intent,
    classify_out_of_scope_topic,
    contains_sensitive_credential,
    extract_month,
    sanitize_sensitive_text,
)

DEFAULT_LOOKUP_DELAY_MS = 0
DEFAULT_SLOW_UPDATE_MS = 2000
MAX_LOOKUP_DELAY_MS = 30000
MAX_SLOW_UPDATE_MS = 15000

LookupStatus = Literal["pending", "completed", "superseded", "discarded_stale"]
UpdateStatus = Literal["pending", "played", "stopped", "suppressed"]
ArrivalOrder = Literal["before_active_completed", "after_active_completed"]

_MONTH_LABELS_EN: dict[str, str] = {
    "2026-04": "April",
    "2026-05": "May",
    "2026-06": "June",
    "2026-07": "July",
}
_MONTH_LABELS_HI: dict[str, str] = {
    "2026-04": "अप्रैल",
    "2026-05": "मई",
    "2026-06": "जून",
    "2026-07": "जुलाई",
}


def build_contextual_update_text(month: str, language: str | None) -> str:
    """Return one brief, policy-safe EN/HI/HX status update for a pending EMI lookup."""
    label_en = _MONTH_LABELS_EN.get(month, month)
    label_hi = _MONTH_LABELS_HI.get(month, month)
    lang = (language or "en-IN").strip()
    if lang == "hi-IN":
        return f"मैं आपका {label_hi} का EMI रिकॉर्ड देख रहा हूँ, एक पल रुकिए।"
    if lang == "hi-Latn":
        return f"Main aapka {label_en} EMI record check kar raha hoon, ek second."
    return f"Checking your {label_en} EMI record, one moment."


def should_intercept_lookup_month(
    text: str | None,
    *,
    verification_status: str | None,
    consent_status: str | None = None,
    pending_action_id: str | None = None,
) -> str | None:
    """Return a normalized EMI month if this caller turn starts or corrects a lookup.

    Strictly refuses to intercept unverified turns, sensitive credentials, out-of-scope
    policy questions, complaint status/retry follow-ups, or explicit complaint consent
    confirmations/declines on an already-open May prompt.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    if verification_status != "verified":
        return None
    if contains_sensitive_credential(cleaned):
        return None
    if classify_out_of_scope_topic(cleaned) is not None:
        return None
    if pending_action_id is not None and classify_complaint_followup(cleaned) is not None:
        return None

    mentioned_month = extract_month(cleaned)
    consent_intent = classify_consent_intent(cleaned)

    # Do not mistake explicit complaint creation/confirmation for a fresh month lookup.
    lower = cleaned.lower()
    explicit_complaint_action = any(
        cue in lower
        for cue in (
            "complaint",
            "shikayat",
            "file it",
            "create it",
            "register it",
            "submit it",
            "darj",
            "शिकायत",
            "दर्ज",
        )
    )
    if consent_intent == "granted" and explicit_complaint_action:
        return None
    if (
        consent_status == "pending"
        and consent_intent in {"granted", "declined"}
        and mentioned_month is None
    ):
        return None

    return mentioned_month


@dataclass(frozen=True, slots=True)
class LookupSettings:
    """Operator-controlled lookup latency and single slow-update threshold."""

    lookup_delay_ms: int = DEFAULT_LOOKUP_DELAY_MS
    slow_update_ms: int = DEFAULT_SLOW_UPDATE_MS

    def to_payload(self) -> dict[str, int]:
        return {
            "lookup_delay_ms": int(self.lookup_delay_ms),
            "slow_update_ms": int(self.slow_update_ms),
        }


@dataclass(slots=True)
class LookupRecord:
    """Lifecycle state for one provider-independent EMI lookup generation."""

    lookup_generation: int
    month: str
    turn_id: str
    parent_event_id: str | None
    user_text: str | None
    language: str
    started_ms: float
    delay_ms: int
    slow_update_ms: int
    due_ms: float
    update_due_ms: float
    is_manual_clock: bool = False
    status: LookupStatus = "pending"
    update_status: UpdateStatus = "pending"
    update_sent: bool = False
    update_suppressed: bool = False
    update_suppressed_reason: str | None = None
    update_text: str | None = None
    update_playback_generation: int | None = None
    update_playing: bool = False
    update_cancelled: bool = False
    superseded: bool = False
    superseded_by_generation: int | None = None
    superseded_by_month: str | None = None
    completed: bool = False
    completed_ms: float | None = None
    discarded_stale: bool = False
    arrival_order: ArrivalOrder | None = None
    stale_discarded_ms: float | None = None
    result_delivered: bool = False
    prefetched_record: dict[str, Any] | None = field(default=None, repr=False)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "lookup_generation": self.lookup_generation,
            "month": self.month,
            "turn_id": self.turn_id,
            "language": self.language,
            "status": self.status,
            "delay_ms": self.delay_ms,
            "slow_update_ms": self.slow_update_ms,
            "started_ms": round(self.started_ms, 3),
            "due_ms": round(self.due_ms, 3),
            "update_due_ms": round(self.update_due_ms, 3),
            "update_status": self.update_status,
            "update_sent": self.update_sent,
            "update_suppressed": self.update_suppressed,
            "update_suppressed_reason": self.update_suppressed_reason,
            "update_playback_generation": self.update_playback_generation,
            "update_playing": self.update_playing,
            "update_cancelled": self.update_cancelled,
            "update_text": sanitize_sensitive_text(self.update_text) if self.update_text else None,
            "superseded": self.superseded,
            "superseded_by_generation": self.superseded_by_generation,
            "superseded_by_month": self.superseded_by_month,
            "completed": self.completed,
            "completed_ms": round(self.completed_ms, 3) if self.completed_ms is not None else None,
            "discarded_stale": self.discarded_stale,
            "arrival_order": self.arrival_order,
            "stale_discarded_ms": (
                round(self.stale_discarded_ms, 3)
                if self.stale_discarded_ms is not None
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class SupersededLookupInfo:
    superseded_generation: int
    superseded_month: str
    new_generation: int
    new_month: str
    suppress_pending_update: bool
    cancel_update_playback_generation: int | None
    turn_id: str
    parent_event_id: str | None


class LookupCoordinator:
    """Manages monotonic lookup generations, single slow updates, and stale-result guards."""

    def __init__(self, *, settings: LookupSettings | None = None) -> None:
        self._settings = settings or LookupSettings()
        self._next_generation = 0
        self._active_generation: int | None = None
        self._active_month: str | None = None
        self._superseded_months: list[str] = []
        self._lookups: dict[int, LookupRecord] = {}
        self._playback_gen_to_lookup_gen: dict[int, int] = {}

    @property
    def settings(self) -> LookupSettings:
        return self._settings

    @property
    def lookup_delay_ms(self) -> int:
        return self._settings.lookup_delay_ms

    @property
    def slow_update_ms(self) -> int:
        return self._settings.slow_update_ms

    @property
    def active_generation(self) -> int | None:
        return self._active_generation

    @property
    def active_month(self) -> str | None:
        return self._active_month

    @property
    def superseded_months(self) -> tuple[str, ...]:
        return tuple(self._superseded_months)

    @property
    def has_active_lookup(self) -> bool:
        if self._active_generation is None:
            return False
        rec = self._lookups.get(self._active_generation)
        return rec is not None and not rec.completed and not rec.superseded

    @property
    def active_update_playback_generation(self) -> int | None:
        for rec in self._lookups.values():
            if rec.update_playing and rec.update_playback_generation is not None:
                return rec.update_playback_generation
        return None

    def get_lookup(self, lookup_generation: int) -> LookupRecord | None:
        return self._lookups.get(lookup_generation)

    def reset(self) -> None:
        self._next_generation = 0
        self._active_generation = None
        self._active_month = None
        self._superseded_months.clear()
        self._lookups.clear()
        self._playback_gen_to_lookup_gen.clear()

    def update_settings(
        self,
        *,
        lookup_delay_ms: int | None = None,
        slow_update_ms: int | None = None,
    ) -> LookupSettings:
        next_delay = (
            self._settings.lookup_delay_ms
            if lookup_delay_ms is None
            else max(0, min(MAX_LOOKUP_DELAY_MS, int(lookup_delay_ms)))
        )
        next_update = (
            self._settings.slow_update_ms
            if slow_update_ms is None
            else max(100, min(MAX_SLOW_UPDATE_MS, int(slow_update_ms)))
        )
        self._settings = LookupSettings(
            lookup_delay_ms=next_delay,
            slow_update_ms=next_update,
        )
        return self._settings

    def begin_lookup(
        self,
        *,
        month: str,
        turn_id: str,
        parent_event_id: str | None,
        user_text: str | None,
        language: str,
        now_ms: float,
        is_manual_clock: bool,
        delay_ms: int | None = None,
        slow_update_ms: int | None = None,
        prefetched_record: dict[str, Any] | None = None,
    ) -> tuple[LookupRecord, SupersededLookupInfo | None]:
        """Start a new monotonic lookup generation, superseding any active in-flight lookup."""
        effective_delay = (
            self._settings.lookup_delay_ms
            if delay_ms is None
            else max(0, min(MAX_LOOKUP_DELAY_MS, int(delay_ms)))
        )
        effective_update = (
            self._settings.slow_update_ms
            if slow_update_ms is None
            else max(100, min(MAX_SLOW_UPDATE_MS, int(slow_update_ms)))
        )

        self._next_generation += 1
        new_gen = self._next_generation
        superseded_info: SupersededLookupInfo | None = None

        if self._active_generation is not None:
            prev = self._lookups.get(self._active_generation)
            if prev is not None and not prev.completed and not prev.superseded:
                prev.superseded = True
                prev.superseded_by_generation = new_gen
                prev.superseded_by_month = month
                prev.status = "superseded"
                if prev.month != month and prev.month not in self._superseded_months:
                    self._superseded_months.append(prev.month)

                suppress_pending = not prev.update_sent and not prev.update_suppressed
                if suppress_pending:
                    prev.update_suppressed = True
                    prev.update_suppressed_reason = "superseded_before_update"
                    prev.update_status = "suppressed"

                cancel_pb_gen: int | None = None
                if prev.update_playing and prev.update_playback_generation is not None:
                    cancel_pb_gen = prev.update_playback_generation
                    prev.update_playing = False
                    prev.update_cancelled = True
                    prev.update_status = "stopped"

                superseded_info = SupersededLookupInfo(
                    superseded_generation=prev.lookup_generation,
                    superseded_month=prev.month,
                    new_generation=new_gen,
                    new_month=month,
                    suppress_pending_update=suppress_pending,
                    cancel_update_playback_generation=cancel_pb_gen,
                    turn_id=prev.turn_id,
                    parent_event_id=prev.parent_event_id,
                )

        record = LookupRecord(
            lookup_generation=new_gen,
            month=month,
            turn_id=turn_id,
            parent_event_id=parent_event_id,
            user_text=user_text,
            language=language,
            started_ms=now_ms,
            delay_ms=effective_delay,
            slow_update_ms=effective_update,
            due_ms=now_ms + float(effective_delay),
            update_due_ms=now_ms + float(effective_update),
            is_manual_clock=is_manual_clock,
            prefetched_record=prefetched_record,
        )
        self._lookups[new_gen] = record
        self._active_generation = new_gen
        self._active_month = month
        return record, superseded_info

    def evaluate_due_update(
        self,
        *,
        lookup_generation: int,
        now_ms: float,
        caller_speaking: bool,
    ) -> tuple[str, LookupRecord, str] | None:
        """Decide whether a lookup's single slow contextual update should send or be suppressed.

        Returns:
          - ``("send", record, update_text)`` once when eligible
          - ``("suppress", record, reason)`` once when blocked
          - ``None`` if not yet due, already handled, or lookup is no longer active
        """
        rec = self._lookups.get(lookup_generation)
        if rec is None or rec.update_sent or rec.update_suppressed:
            return None
        if rec.superseded or lookup_generation != self._active_generation:
            rec.update_suppressed = True
            rec.update_suppressed_reason = "superseded_before_update"
            rec.update_status = "suppressed"
            return ("suppress", rec, "superseded_before_update")
        if rec.completed:
            rec.update_suppressed = True
            rec.update_suppressed_reason = "completed_before_update"
            rec.update_status = "suppressed"
            return ("suppress", rec, "completed_before_update")
        if now_ms < rec.update_due_ms:
            return None
        if caller_speaking:
            rec.update_suppressed = True
            rec.update_suppressed_reason = "caller_speaking"
            rec.update_status = "suppressed"
            return ("suppress", rec, "caller_speaking")
        if rec.delay_ms <= rec.slow_update_ms or now_ms >= rec.due_ms:
            rec.update_suppressed = True
            rec.update_suppressed_reason = "completed_before_update"
            rec.update_status = "suppressed"
            return ("suppress", rec, "completed_before_update")

        text = build_contextual_update_text(rec.month, rec.language)
        rec.update_sent = True
        rec.update_status = "played"
        rec.update_text = text
        return ("send", rec, text)

    def suppress_pending_update(self, lookup_generation: int, reason: str) -> LookupRecord | None:
        rec = self._lookups.get(lookup_generation)
        if rec is None or rec.update_sent or rec.update_suppressed:
            return None
        rec.update_suppressed = True
        rec.update_suppressed_reason = reason
        rec.update_status = "suppressed"
        return rec

    def bind_update_playback(self, lookup_generation: int, playback_generation: int) -> None:
        rec = self._lookups.get(lookup_generation)
        if rec is None:
            return
        rec.update_playback_generation = playback_generation
        rec.update_playing = True
        rec.update_status = "played"
        self._playback_gen_to_lookup_gen[playback_generation] = lookup_generation

    def mark_update_playback_stopped(self, playback_generation: int) -> LookupRecord | None:
        lookup_gen = self._playback_gen_to_lookup_gen.get(playback_generation)
        if lookup_gen is None:
            return None
        rec = self._lookups.get(lookup_gen)
        if rec is None:
            return None
        rec.update_playing = False
        rec.update_cancelled = True
        rec.update_status = "stopped"
        return rec

    def mark_update_playback_completed(self, playback_generation: int) -> LookupRecord | None:
        lookup_gen = self._playback_gen_to_lookup_gen.get(playback_generation)
        if lookup_gen is None:
            return None
        rec = self._lookups.get(lookup_gen)
        if rec is None:
            return None
        rec.update_playing = False
        if not rec.update_cancelled:
            rec.update_status = "played"
        return rec

    def find_due_completions(self, *, now_ms: float) -> list[LookupRecord]:
        due: list[LookupRecord] = []
        for rec in self._lookups.values():
            if not rec.result_delivered and now_ms >= rec.due_ms:
                due.append(rec)
        return due

    def accept_or_discard_result(
        self,
        *,
        lookup_generation: int,
        month: str | None = None,
        now_ms: float,
    ) -> tuple[Literal["completed", "discarded_stale", "already_handled"], LookupRecord | None, dict[str, Any]]:
        """Validate arrival against active_generation & active_month before touching dialogue state."""
        rec = self._lookups.get(lookup_generation)
        if rec is None:
            active_rec = (
                self._lookups.get(self._active_generation)
                if self._active_generation is not None
                else None
            )
            arrival: ArrivalOrder = (
                "after_active_completed"
                if active_rec is not None and active_rec.completed
                else "before_active_completed"
            )
            return (
                "discarded_stale",
                None,
                {
                    "lookup_generation": lookup_generation,
                    "month": month,
                    "active_generation": self._active_generation,
                    "active_month": self._active_month,
                    "arrival_order": arrival,
                    "reason": "unknown_or_obsolete_generation",
                    "discarded_before_dialogue_state": True,
                },
            )
        if rec.result_delivered:
            return ("already_handled", rec, {})

        effective_month = month or rec.month
        is_stale = (
            rec.superseded
            or lookup_generation != self._active_generation
            or effective_month != self._active_month
        )
        if is_stale:
            active_rec = (
                self._lookups.get(self._active_generation)
                if self._active_generation is not None
                else None
            )
            arrival = (
                "after_active_completed"
                if active_rec is not None and active_rec.completed
                else "before_active_completed"
            )
            rec.result_delivered = True
            rec.discarded_stale = True
            rec.arrival_order = arrival
            rec.stale_discarded_ms = now_ms
            rec.status = "discarded_stale"
            return (
                "discarded_stale",
                rec,
                {
                    "lookup_generation": rec.lookup_generation,
                    "month": effective_month,
                    "active_generation": self._active_generation,
                    "active_month": self._active_month,
                    "superseded_by_generation": rec.superseded_by_generation,
                    "superseded_by_month": rec.superseded_by_month,
                    "arrival_order": arrival,
                    "reason": "stale_generation_or_month_mismatch",
                    "discarded_before_dialogue_state": True,
                    "stale_discarded_ms": round(now_ms, 3),
                },
            )

        rec.result_delivered = True
        rec.completed = True
        rec.completed_ms = now_ms
        rec.status = "completed"
        return (
            "completed",
            rec,
            {
                "lookup_generation": rec.lookup_generation,
                "month": effective_month,
                "delay_ms": rec.delay_ms,
                "elapsed_ms": round(max(0.0, now_ms - rec.started_ms), 3),
                "update_sent": rec.update_sent,
                "update_suppressed": rec.update_suppressed,
                "update_status": rec.update_status,
            },
        )

    def snapshot_state(self) -> dict[str, Any]:
        return {
            **self._settings.to_payload(),
            "active_generation": self._active_generation,
            "active_month": self._active_month,
            "superseded_months": list(self._superseded_months),
            "lookups": [rec.to_summary_dict() for rec in self._lookups.values()],
        }
