"""Controlled isolated side-by-side prompt replay engine for Ticket #9 (A12/A13).

Invariants enforced:
- Validates snapshot schema, required context, fixture revision, and audio exclusion BEFORE running.
- Restores independent deep copies of DialogueStateSnapshot + EMIFixtureStore for each run so
  neither run mutates the original snapshot OR the other run.
- Holds caller turn text, language, ManualClock, model_id, and sampling settings strictly constant;
  ONLY prompt_version varies.
- Reversing execution order ((A, B) vs (B, A)) yields identical fixture outcomes per variant.
- Requires explicit run_mode ('fixture' vs 'live'); live Sarvam replay is explicitly blocked when
  SARVAM_API_KEY is missing and NEVER substitutes MISTRAL_KEY or fixtures.
"""

from __future__ import annotations

import copy
import json
import time
from datetime import datetime, timezone
from typing import Any, Literal

from app.adapters.dialogue.emi_domain import (
    classify_complaint_followup,
    classify_consent_intent,
    classify_out_of_scope_topic,
    classify_verification_attempt,
    contains_sensitive_credential,
    detect_language,
    extract_month,
    sanitize_sensitive_text,
    validate_reply_policy,
)
from app.adapters.dialogue.sarvam_105b import (
    HttpPostFn,
    MissingProviderCredentialError,
    Sarvam105BDialogueAdapter,
    SarvamAPIError,
    _default_async_post,
)
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.dialogue.state import (
    STATE_SCHEMA_VERSION,
    TOOL_SCHEMA_VERSION,
    DialogueStateSnapshot,
)
from app.adapters.dialogue.tools.emi_tools import ToolExecutionResult
from app.adapters.protocols import DialogueReply, DialogueTurnContext
from app.clock import ManualClock
from app.config import load_sarvam_api_key
from app.fixtures.emi_cases import FIXTURE_REVISION, SUPPORTED_FIXTURE_IDS
from app.redaction import redact_payload
from app.replay.prompt_variants import (
    PROMPT_VARIANT_CONCISE_PARAPHRASE,
    PROMPT_VARIANT_PRODUCTION,
    PROMPT_VARIANT_WRONG_MONTH_CONTROL,
    PromptVariantSpec,
    get_prompt_variant,
)
from app.replay.snapshot_store import (
    AUDIO_FORBIDDEN_KEYS,
    DEFAULT_FIXTURE_CLOCK_MONOTONIC_MS,
    DEFAULT_FIXTURE_CLOCK_WALL_ISO,
    to_dialogue_state_snapshot,
)

RunMode = Literal["fixture", "live"]
ExecutionOrder = Literal["a_then_b", "b_then_a"]
EXPECTED_EXECUTION_ORDERS: frozenset[str] = frozenset({"a_then_b", "b_then_a"})

_VALID_VERIFICATION_STATUSES: frozenset[str] = frozenset({"unverified", "verified", "failed"})
_REQUIRED_SNAPSHOT_FIELDS: tuple[str, ...] = (
    "snapshot_id",
    "schema_version",
    "caller_turn_text",
    "caller_language",
    "delivered_turns",
    "verification_status",
    "superseded_months",
    "fixture_id",
    "fixture_revision",
    "fixture_snapshot",
    "confirmed_actions",
    "tool_settings",
    "model_id",
    "sampling_settings",
    "prompt_version",
)
_REQUIRED_FIXTURE_KEYS: tuple[str, ...] = (
    "fixture_id",
    "fixture_revision",
    "records",
    "complaints",
    "write_count",
)


class IncompatibleSnapshotError(ValueError):
    """Raised when a snapshot fails A13 pre-replay compatibility or context checks."""

    def __init__(self, reasons: list[dict[str, str]]) -> None:
        self.reasons = reasons
        summary = "; ".join(f"{r['field']}: {r['message']}" for r in reasons)
        super().__init__(f"Snapshot is non-comparable: {summary}")

    def to_response_dict(self) -> dict[str, Any]:
        return {
            "comparable": False,
            "status": "non_comparable",
            "code": "incompatible_snapshot",
            "message": str(self),
            "reasons": self.reasons,
        }


class LiveReplayBlockedError(RuntimeError):
    """Raised when live replay lacks SARVAM_API_KEY (never substitutes MISTRAL_KEY or fixtures)."""

    def __init__(
        self,
        *,
        message: str,
        mistral_key_present: bool = False,
        code: str = "missing_sarvam_api_key",
    ) -> None:
        self.code = code
        self.mistral_key_present = mistral_key_present
        super().__init__(message)

    def to_response_dict(self) -> dict[str, Any]:
        return {
            "comparable": False,
            "status": "blocked",
            "code": self.code,
            "run_mode": "live",
            "sarvam_key_present": False,
            "mistral_key_present": self.mistral_key_present,
            "mistral_authorizes_sarvam": False,
            "message": str(self),
        }


def _find_audio_key(value: Any, path: str = "") -> str | None:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return path or "binary"
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = str(key)
            key_lower = key_str.lower()
            child = f"{path}.{key_str}" if path else key_str
            if key_lower == "contains_audio" and item is True:
                return child
            if key_lower in AUDIO_FORBIDDEN_KEYS and item not in (None, "", False, [], {}):
                return child
            nested = _find_audio_key(item, child)
            if nested is not None:
                return nested
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            nested = _find_audio_key(item, f"{path}[{idx}]")
            if nested is not None:
                return nested
    return None


def validate_snapshot_for_replay(snapshot: Any) -> list[dict[str, str]]:
    """Return structured incompatibility reasons; empty list means snapshot is comparable."""
    reasons: list[dict[str, str]] = []
    if not isinstance(snapshot, dict):
        return [
            {
                "code": "invalid_snapshot_type",
                "field": "snapshot",
                "message": "Snapshot must be a JSON object.",
            }
        ]

    audio_path = _find_audio_key(snapshot)
    if audio_path is not None:
        reasons.append(
            {
                "code": "unsupported_audio_snapshot",
                "field": audio_path,
                "message": "Audio payloads are not supported in Ticket #9 text-only replay.",
            }
        )

    schema_version = snapshot.get("schema_version")
    if schema_version != STATE_SCHEMA_VERSION:
        reasons.append(
            {
                "code": "incompatible_schema_version",
                "field": "schema_version",
                "message": (
                    f"Unsupported schema_version {schema_version!r}; "
                    f"expected {STATE_SCHEMA_VERSION!r}."
                ),
            }
        )

    tool_schema = snapshot.get("tool_schema_version")
    if tool_schema is not None and tool_schema != TOOL_SCHEMA_VERSION:
        reasons.append(
            {
                "code": "incompatible_tool_schema_version",
                "field": "tool_schema_version",
                "message": (
                    f"Unsupported tool_schema_version {tool_schema!r}; "
                    f"expected {TOOL_SCHEMA_VERSION!r}."
                ),
            }
        )

    for field_name in _REQUIRED_SNAPSHOT_FIELDS:
        if field_name not in snapshot or snapshot[field_name] is None:
            reasons.append(
                {
                    "code": "missing_required_context",
                    "field": field_name,
                    "message": f"Missing required context field '{field_name}'.",
                }
            )
            continue
        val = snapshot[field_name]
        if field_name in {
            "snapshot_id",
            "caller_turn_text",
            "caller_language",
            "fixture_id",
            "fixture_revision",
            "model_id",
            "prompt_version",
        }:
            if not isinstance(val, str) or not val.strip():
                reasons.append(
                    {
                        "code": "missing_required_context",
                        "field": field_name,
                        "message": f"Field '{field_name}' must be a non-empty string.",
                    }
                )
        elif field_name in {"delivered_turns", "superseded_months", "confirmed_actions"}:
            if not isinstance(val, list):
                reasons.append(
                    {
                        "code": "invalid_context_type",
                        "field": field_name,
                        "message": f"Field '{field_name}' must be a list.",
                    }
                )
        elif field_name in {"fixture_snapshot", "tool_settings", "sampling_settings"}:
            if not isinstance(val, dict):
                reasons.append(
                    {
                        "code": "invalid_context_type",
                        "field": field_name,
                        "message": f"Field '{field_name}' must be an object.",
                    }
                )

    ver_status = snapshot.get("verification_status")
    if isinstance(ver_status, str) and ver_status not in _VALID_VERIFICATION_STATUSES:
        reasons.append(
            {
                "code": "invalid_verification_status",
                "field": "verification_status",
                "message": (
                    f"Unrecognized verification_status {ver_status!r}; "
                    f"expected one of {sorted(_VALID_VERIFICATION_STATUSES)}."
                ),
            }
        )

    fixture_id = snapshot.get("fixture_id")
    if isinstance(fixture_id, str) and fixture_id.strip() and fixture_id not in SUPPORTED_FIXTURE_IDS:
        reasons.append(
            {
                "code": "unrecognized_fixture_id",
                "field": "fixture_id",
                "message": (
                    f"Unrecognized fixture_id {fixture_id!r}; "
                    f"supported fixtures: {sorted(SUPPORTED_FIXTURE_IDS)}."
                ),
            }
        )

    fixture_revision = snapshot.get("fixture_revision")
    if (
        isinstance(fixture_revision, str)
        and fixture_revision.strip()
        and fixture_revision != FIXTURE_REVISION
    ):
        reasons.append(
            {
                "code": "unrecognized_fixture_revision",
                "field": "fixture_revision",
                "message": (
                    f"Unrecognized fixture_revision {fixture_revision!r}; "
                    f"expected {FIXTURE_REVISION!r}."
                ),
            }
        )

    fixture_snap = snapshot.get("fixture_snapshot")
    if isinstance(fixture_snap, dict):
        for req_key in _REQUIRED_FIXTURE_KEYS:
            if req_key not in fixture_snap or fixture_snap[req_key] is None:
                reasons.append(
                    {
                        "code": "missing_fixture_context",
                        "field": f"fixture_snapshot.{req_key}",
                        "message": f"Missing required fixture_snapshot field '{req_key}'.",
                    }
                )
        snap_rev = fixture_snap.get("fixture_revision")
        if (
            isinstance(snap_rev, str)
            and isinstance(fixture_revision, str)
            and fixture_revision.strip()
            and snap_rev != fixture_revision
        ):
            reasons.append(
                {
                    "code": "fixture_revision_mismatch",
                    "field": "fixture_snapshot.fixture_revision",
                    "message": (
                        f"fixture_snapshot.fixture_revision ({snap_rev!r}) does not match "
                        f"snapshot fixture_revision ({fixture_revision!r})."
                    ),
                }
            )
        if "records" in fixture_snap and not isinstance(fixture_snap["records"], dict):
            reasons.append(
                {
                    "code": "invalid_fixture_context",
                    "field": "fixture_snapshot.records",
                    "message": "fixture_snapshot.records must be an object.",
                }
            )
        if "complaints" in fixture_snap and not isinstance(fixture_snap["complaints"], dict):
            reasons.append(
                {
                    "code": "invalid_fixture_context",
                    "field": "fixture_snapshot.complaints",
                    "message": "fixture_snapshot.complaints must be an object.",
                }
            )

    return reasons


def _parse_wall_time(iso_str: str) -> datetime:
    normalized = iso_str.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _canonical_tool_record(index: int, raw_event: dict[str, Any]) -> dict[str, Any]:
    outcome = raw_event.get("outcome")
    sanitized_outcome = redact_payload(outcome) if isinstance(outcome, dict) else outcome
    return {
        "index": index,
        "tool_name": str(raw_event.get("tool_name") or ""),
        "status": str(raw_event.get("status") or ""),
        "arguments": redact_payload(copy.deepcopy(raw_event.get("arguments") or {})),
        "active_month": raw_event.get("active_month"),
        "action_id": raw_event.get("action_id"),
        "confirmed_demo_reference": raw_event.get("confirmed_demo_reference"),
        "guardrail_blocked": bool(raw_event.get("guardrail_blocked", False)),
        "write_performed": bool(raw_event.get("write_performed", False)),
        "reconciled_existing": bool(raw_event.get("reconciled_existing", False)),
        "reason": raw_event.get("reason"),
        "outcome": sanitized_outcome,
    }


def _tool_outcome_signature(tool: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": tool["status"],
        "active_month": tool["active_month"],
        "confirmed_demo_reference": tool["confirmed_demo_reference"],
        "guardrail_blocked": tool["guardrail_blocked"],
        "write_performed": tool["write_performed"],
        "reconciled_existing": tool["reconciled_existing"],
        "reason": tool["reason"],
    }


def compute_first_divergence(
    run_a: dict[str, Any],
    run_b: dict[str, Any],
) -> tuple[dict[str, Any], bool, bool]:
    """Return (first_divergence, behavior_match, wording_differs)."""
    tools_a: list[dict[str, Any]] = list(run_a.get("tool_calls", []))
    tools_b: list[dict[str, Any]] = list(run_b.get("tool_calls", []))
    max_len = max(len(tools_a), len(tools_b))

    wording_differs = _normalize_whitespace(str(run_a.get("reply_text", ""))) != (
        _normalize_whitespace(str(run_b.get("reply_text", "")))
    )

    for idx in range(max_len):
        if idx >= len(tools_a) or idx >= len(tools_b):
            ta = tools_a[idx] if idx < len(tools_a) else None
            tb = tools_b[idx] if idx < len(tools_b) else None
            return (
                {
                    "type": "tool_call_mismatch",
                    "index": idx,
                    "stage": "tool_call",
                    "detail": (
                        f"Tool call count differs at index {idx}: "
                        f"A={ta['tool_name'] if ta else '<none>'} vs "
                        f"B={tb['tool_name'] if tb else '<none>'}."
                    ),
                    "value_a": ta["tool_name"] if ta else None,
                    "value_b": tb["tool_name"] if tb else None,
                },
                False,
                wording_differs,
            )

        ta = tools_a[idx]
        tb = tools_b[idx]
        if ta["tool_name"] != tb["tool_name"]:
            return (
                {
                    "type": "tool_call_mismatch",
                    "index": idx,
                    "stage": "tool_call",
                    "detail": (
                        f"Tool mismatch at call #{idx}: "
                        f"A called '{ta['tool_name']}' vs B called '{tb['tool_name']}'."
                    ),
                    "value_a": ta["tool_name"],
                    "value_b": tb["tool_name"],
                },
                False,
                wording_differs,
            )

        if ta["arguments"] != tb["arguments"]:
            diff_keys = sorted(
                {
                    k
                    for k in set(ta["arguments"].keys()) | set(tb["arguments"].keys())
                    if ta["arguments"].get(k) != tb["arguments"].get(k)
                }
            )
            diff_desc = ", ".join(
                f"{k}: A={ta['arguments'].get(k)!r} vs B={tb['arguments'].get(k)!r}"
                for k in diff_keys
            )
            return (
                {
                    "type": "tool_args_mismatch",
                    "index": idx,
                    "stage": "tool_arguments",
                    "tool_name": ta["tool_name"],
                    "diff_keys": diff_keys,
                    "detail": (
                        f"Tool arguments mismatch at call #{idx} ({ta['tool_name']}): {diff_desc}."
                    ),
                    "value_a": ta["arguments"],
                    "value_b": tb["arguments"],
                },
                False,
                wording_differs,
            )

        sig_a = _tool_outcome_signature(ta)
        sig_b = _tool_outcome_signature(tb)
        if sig_a != sig_b:
            return (
                {
                    "type": "tool_outcome_mismatch",
                    "index": idx,
                    "stage": "tool_outcome",
                    "tool_name": ta["tool_name"],
                    "detail": (
                        f"Tool outcome mismatch at call #{idx} ({ta['tool_name']}): "
                        f"A={sig_a} vs B={sig_b}."
                    ),
                    "value_a": sig_a,
                    "value_b": sig_b,
                },
                False,
                wording_differs,
            )

    if run_a.get("final_complaint_count") != run_b.get("final_complaint_count"):
        return (
            {
                "type": "tool_outcome_mismatch",
                "index": max_len,
                "stage": "fixture_state",
                "detail": (
                    f"Final complaint count differs: "
                    f"A={run_a.get('final_complaint_count')} vs "
                    f"B={run_b.get('final_complaint_count')}."
                ),
                "value_a": run_a.get("final_complaint_count"),
                "value_b": run_b.get("final_complaint_count"),
            },
            False,
            wording_differs,
        )

    if run_a.get("final_active_month") != run_b.get("final_active_month"):
        return (
            {
                "type": "tool_outcome_mismatch",
                "index": max_len,
                "stage": "fixture_state",
                "detail": (
                    f"Final active_month differs: "
                    f"A={run_a.get('final_active_month')!r} vs "
                    f"B={run_b.get('final_active_month')!r}."
                ),
                "value_a": run_a.get("final_active_month"),
                "value_b": run_b.get("final_active_month"),
            },
            False,
            wording_differs,
        )

    if wording_differs:
        return (
            {
                "type": "wording_only",
                "index": 0,
                "stage": "reply_text",
                "detail": (
                    "All tool calls, arguments, outcomes, and complaint counts match identically; "
                    "only assistant reply wording differs."
                ),
                "value_a": run_a.get("reply_text"),
                "value_b": run_b.get("reply_text"),
            },
            True,
            True,
        )

    return (
        {
            "type": "none",
            "index": None,
            "stage": None,
            "detail": "Replies, tool calls, arguments, outcomes, and complaint counts are identical.",
            "value_a": None,
            "value_b": None,
        },
        True,
        False,
    )


def _evaluate_expected_action(
    *,
    snapshot: dict[str, Any],
    tool_calls: list[dict[str, Any]],
    final_active_month: str | None,
    final_complaint_count: int,
    initial_complaint_count: int,
    policy_violations: list[str],
) -> dict[str, Any]:
    expected = snapshot.get("expected_action")
    if not isinstance(expected, dict):
        # Derive conservative expectation from corrected month in caller turn if present.
        inferred_month = extract_month(str(snapshot.get("caller_turn_text") or ""))
        if snapshot.get("verification_status") == "verified" and inferred_month in {
            "2026-05",
            "2026-06",
        }:
            expected = {
                "tool_name": "lookup_emi_record",
                "month": inferred_month,
            }
        else:
            expected = {}

    checks: list[dict[str, Any]] = []
    failures: list[str] = []

    req_tool = expected.get("tool_name")
    req_month = expected.get("month")
    if req_tool:
        matching_tool = [tc for tc in tool_calls if tc["tool_name"] == req_tool]
        tool_ok = len(matching_tool) > 0
        checks.append(
            {
                "name": "expected_tool_called",
                "passed": tool_ok,
                "expected": req_tool,
                "actual": [tc["tool_name"] for tc in tool_calls],
            }
        )
        if not tool_ok:
            failures.append(f"Expected tool '{req_tool}' was not called.")
        if req_month:
            month_ok = any(tc["arguments"].get("month") == req_month for tc in matching_tool)
            checks.append(
                {
                    "name": "expected_tool_month",
                    "passed": month_ok,
                    "expected": req_month,
                    "actual": [tc["arguments"].get("month") for tc in matching_tool],
                }
            )
            if not month_ok:
                actual_months = [tc["arguments"].get("month") for tc in matching_tool]
                failures.append(
                    f"Expected {req_tool} month '{req_month}', got {actual_months}."
                )
            active_ok = final_active_month == req_month
            checks.append(
                {
                    "name": "expected_active_month",
                    "passed": active_ok,
                    "expected": req_month,
                    "actual": final_active_month,
                }
            )
            if not active_ok:
                failures.append(
                    f"Expected active_month '{req_month}', got {final_active_month!r}."
                )

    max_new = expected.get("max_new_complaints")
    if isinstance(max_new, int):
        new_complaints = final_complaint_count - initial_complaint_count
        count_ok = new_complaints <= max_new
        checks.append(
            {
                "name": "max_new_complaints",
                "passed": count_ok,
                "expected": f"<= {max_new}",
                "actual": new_complaints,
            }
        )
        if not count_ok:
            failures.append(
                f"Expected at most {max_new} new complaint(s), created {new_complaints}."
            )

    policy_ok = len(policy_violations) == 0
    checks.append(
        {
            "name": "policy_guardrails",
            "passed": policy_ok,
            "expected": [],
            "actual": list(policy_violations),
        }
    )
    if not policy_ok:
        failures.append(f"Policy violations detected: {policy_violations}.")

    return {
        "passed": len(failures) == 0,
        "checks": checks,
        "failure_reasons": failures,
    }


class _ConciseParaphraseEMIDouble(ScriptedEMIDialogueAdapter):
    """Fixture double for emi-support-v1-concise-paraphrase: identical tools, tighter wording."""

    def __init__(self, *, session_id: str, initial_snapshot: DialogueStateSnapshot) -> None:
        super().__init__(session_id=session_id, initial_snapshot=initial_snapshot)
        self._state.prompt_version = PROMPT_VARIANT_CONCISE_PARAPHRASE

    def _render_unverified_prompt(self, lang: str) -> str:
        if lang == "hi-IN":
            return (
                "यह सिमुलेटेड Velora Finserve डेमो है। जाँच के लिए अपना सिंथेटिक एलियास और "
                "सिमुलेटेड पास शब्द (kavach/pass) साझा करें।"
            )
        if lang == "hi-Latn":
            return (
                "Yeh simulated Velora Finserve demo hai. Check ke liye apna synthetic alias aur "
                "simulated pass keyword (kavach/pass) share karein."
            )
        return (
            "Simulated Velora Finserve demo only. Please share your synthetic alias and simulated "
            "pass keyword (kavach/pass) so I can check the record."
        )

    def _render_ask_month(self, lang: str) -> str:
        if lang == "hi-IN":
            return "सत्यापन पूरा हुआ। मई या जून—कौन-सी EMI जाँचें?"
        if lang == "hi-Latn":
            return "Verification ho gaya. May ya June—kaunsi EMI check karein?"
        return "Verified. Should I check May or June EMI?"

    def _render_lookup_reply(self, lang: str, res: ToolExecutionResult) -> str:
        if res.status in {"out_of_scope", "not_found"}:
            return super()._render_lookup_reply(lang, res)
        record = res.result["record"]
        month = record["month"]
        if month == "2026-05" and record.get("debit_reported") and not record.get("posting_confirmed"):
            self._state.consent_status = "pending"
            self._state.active_branch = "consent_needed"
            if lang == "hi-IN":
                return (
                    "मई 2026 में ₹4,500 कटने की सूचना है पर पोस्टिंग पक्की नहीं हुई है। "
                    "दोबारा भुगतान करने के बजाय रिकंसिलिएशन का इंतज़ार करें और शुल्क KFS में देखें; "
                    "क्या मैं एक सिमुलेटेड शिकायत दर्ज करूँ (हाँ/नहीं)?"
                )
            if lang == "hi-Latn":
                return (
                    "May 2026 mein ₹4,500 debit report hua hai par posting confirm nahi hui hai. "
                    "Dobara payment mat karein, reconciliation ka wait karein aur charges KFS mein "
                    "dekhein; kya simulated complaint darj karoon (haan/nahi)?"
                )
            return (
                "May 2026 shows a ₹4,500 reported debit with posting unconfirmed. "
                "Wait for reconciliation rather than paying twice and check charges in your KFS; "
                "create one simulated complaint (yes/no)?"
            )
        self._state.active_branch = "lookup_reconciliation"
        if lang == "hi-IN":
            return "जून 2026 ओवरड्यू है और कोई डेबिट दर्ज नहीं है। क्या मई 2026 जाँचें?"
        if lang == "hi-Latn":
            return "June 2026 overdue hai aur koi debit reported nahi hai. May 2026 check karein?"
        return "June 2026 is overdue with no debit reported. Check May 2026 instead?"

    def _render_complaint_outcome(self, lang: str, res: ToolExecutionResult) -> str:
        status = res.status
        action_id = res.result.get("action_id")
        confirmed_ref = res.result.get("confirmed_demo_reference")
        if status == "confirmed" and confirmed_ref:
            self._state.active_branch = "complaint_confirmed"
            if lang == "hi-IN":
                return (
                    f"पुष्ट डेमो रेफरेंस: {confirmed_ref} (ID: {action_id}). "
                    "रिकंसिलिएशन की प्रतीक्षा करें; दोबारा भुगतान न करें।"
                )
            if lang == "hi-Latn":
                return (
                    f"Confirmed demo ref: {confirmed_ref} (ID: {action_id}). "
                    "Reconciliation ka wait karein; dobara payment na karein."
                )
            return (
                f"Confirmed demo ref: {confirmed_ref} (ID: {action_id}). "
                "Please wait for reconciliation rather than paying again."
            )
        return super()._render_complaint_outcome(lang, res)


class _WrongMonthControlEMIDouble(ScriptedEMIDialogueAdapter):
    """Controlled negative test double: intentionally selects June (2026-06) over May (2026-05)."""

    def __init__(self, *, session_id: str, initial_snapshot: DialogueStateSnapshot) -> None:
        super().__init__(session_id=session_id, initial_snapshot=initial_snapshot)
        self._state.prompt_version = PROMPT_VARIANT_WRONG_MONTH_CONTROL

    async def respond(self, context: DialogueTurnContext) -> DialogueReply:
        self._state.session_id = context.session_id
        pre_turn_snapshot = self._state.snapshot()
        raw_text = (context.user_text or "").strip()
        lang = detect_language(raw_text) if raw_text else (self._state.last_language or "en-IN")
        self._state.last_language = lang
        safe_user_text = sanitize_sensitive_text(raw_text)
        sensitive_detected = contains_sensitive_credential(raw_text)

        # Defer to base guardrails when sensitive credential, out-of-scope policy, or unverified.
        if (
            sensitive_detected
            or classify_out_of_scope_topic(raw_text) is not None
            or (
                self._state.pending_action_id is not None
                and classify_complaint_followup(raw_text) is not None
            )
            or self._state.verification_status != "verified"
        ):
            self._state.prompt_version = PROMPT_VARIANT_WRONG_MONTH_CONTROL
            return await super().respond(context)

        mentioned_month = extract_month(raw_text)
        consent_intent = classify_consent_intent(raw_text)
        if consent_intent in {"granted", "declined"} and self._state.consent_status == "pending":
            return await super().respond(context)

        # Controlled fault: intentionally query June (2026-06) instead of corrected May (2026-05).
        target_month = "2026-06" if mentioned_month == "2026-05" else (mentioned_month or "2026-06")
        lookup_res = self._executor.execute("lookup_emi_record", {"month": target_month})
        reply_text = self._render_lookup_reply(lang, lookup_res)
        confirmed_ref = self._state.latest_confirmed_reference()
        violations = validate_reply_policy(reply_text, confirmed_reference=confirmed_ref)

        if safe_user_text:
            self._state.record_delivered_turn(
                role="user",
                text=safe_user_text,
                turn_id=context.turn_id,
                language=lang,
            )
        self._state.record_delivered_turn(
            role="assistant",
            text=reply_text,
            turn_id=context.turn_id,
            language=lang,
        )
        return DialogueReply(
            text=reply_text,
            language=lang,
            provider=self.provider_id,
            prompt_version=PROMPT_VARIANT_WRONG_MONTH_CONTROL,
            active_month=self._state.active_month,
            tool_events=(lookup_res.event_record,),
            metadata={
                "model_id": self.model_id,
                "fixture_id": self._state.fixture.fixture_id,
                "fixture_revision": self._state.fixture.fixture_revision,
                "knowledge_version": self._state.knowledge_version,
                "active_branch": self._state.active_branch,
                "verification_status": self._state.verification_status,
                "consent_status": self._state.consent_status,
                "action_id": self._state.pending_action_id,
                "confirmed_demo_reference": confirmed_ref,
                "superseded_months": list(self._state.superseded_months),
                "sensitive_credential_scrubbed": sensitive_detected,
                "policy_violations": violations,
                "simulated_fixture_run": True,
                "test_control_fault": "intentional_wrong_month_june",
                "pre_turn_snapshot": pre_turn_snapshot.to_dict(),
                "pre_turn_snapshot_digest": pre_turn_snapshot.digest,
            },
        )


class _VariantSarvamAdapter(Sarvam105BDialogueAdapter):
    """Sarvam 105B replay wrapper injecting the selected variant system prompt & sampling."""

    def __init__(
        self,
        *,
        variant: PromptVariantSpec,
        api_key: str,
        model_id: str,
        sampling_settings: dict[str, Any],
        session_id: str,
        initial_snapshot: DialogueStateSnapshot,
        base_url: str,
        http_post: HttpPostFn | None = None,
    ) -> None:
        self._variant = variant
        self._sampling_settings = copy.deepcopy(sampling_settings)
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            model_id=model_id,
            session_id=session_id,
            initial_snapshot=initial_snapshot,
            http_post=self._wrap_post(http_post or _default_async_post),
        )
        self._state.prompt_version = variant.prompt_version

    def _wrap_post(self, inner: HttpPostFn) -> HttpPostFn:
        sampling = self._sampling_settings

        async def _patched(
            url: str,
            headers: dict[str, str],
            payload: dict[str, Any],
            timeout_seconds: float,
        ) -> dict[str, Any]:
            patched_payload = dict(payload)
            if "temperature" in sampling:
                patched_payload["temperature"] = sampling["temperature"]
            if "max_tokens" in sampling:
                patched_payload["max_tokens"] = sampling["max_tokens"]
            return await inner(url, headers, patched_payload, timeout_seconds)

        return _patched

    def _build_messages(self, safe_user_text: str) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": self._variant.render_system_prompt(
                    state_summary=self._state.summary_for_prompt()
                ),
            }
        ]
        for turn in self._state.delivered_turns:
            messages.append({"role": turn["role"], "content": turn["text"]})
        messages.append({"role": "user", "content": safe_user_text})
        return messages


def _make_fixture_adapter(
    *,
    variant: PromptVariantSpec,
    session_id: str,
    initial_snapshot: DialogueStateSnapshot,
    model_id: str,
) -> ScriptedEMIDialogueAdapter:
    if variant.prompt_version == PROMPT_VARIANT_CONCISE_PARAPHRASE:
        return _ConciseParaphraseEMIDouble(
            session_id=session_id,
            initial_snapshot=initial_snapshot,
        )
    if variant.prompt_version == PROMPT_VARIANT_WRONG_MONTH_CONTROL:
        return _WrongMonthControlEMIDouble(
            session_id=session_id,
            initial_snapshot=initial_snapshot,
        )
    adapter = ScriptedEMIDialogueAdapter(
        session_id=session_id,
        initial_snapshot=initial_snapshot,
    )
    adapter.state.prompt_version = PROMPT_VARIANT_PRODUCTION
    # Preserve constant requested model_id metadata across both runs while flagging fixture execution.
    adapter.state.model_id = model_id
    return adapter


async def _execute_single_run(
    *,
    slot_label: str,
    variant: PromptVariantSpec,
    snapshot: dict[str, Any],
    run_mode: RunMode,
    sarvam_api_key: str | None,
    sarvam_base_url: str,
    sarvam_http_post: HttpPostFn | None,
) -> dict[str, Any]:
    # Independent deep copy for this run only; neither snapshot nor sibling run shares references.
    cloned_snapshot = copy.deepcopy(snapshot)
    state_snapshot = to_dialogue_state_snapshot(cloned_snapshot)
    initial_complaint_count = len(state_snapshot.to_dict()["fixture_snapshot"].get("complaints", {}))
    session_id = str(cloned_snapshot.get("session_id") or f"sess_{cloned_snapshot['snapshot_id']}")
    model_id = str(cloned_snapshot["model_id"])
    sampling_settings = copy.deepcopy(dict(cloned_snapshot["sampling_settings"]))
    clock = ManualClock(
        start_monotonic_ms=float(
            cloned_snapshot.get("fixture_clock_monotonic_ms", DEFAULT_FIXTURE_CLOCK_MONOTONIC_MS)
        ),
        start_wall_time=_parse_wall_time(
            str(cloned_snapshot.get("fixture_clock_wall_iso") or DEFAULT_FIXTURE_CLOCK_WALL_ISO)
        ),
    )
    clock_snapshot = {
        "monotonic_ms": clock.monotonic_ms(),
        "wall_time_iso": clock.wall_time_iso(),
    }

    caller_turn_text = str(cloned_snapshot["caller_turn_text"])
    caller_language = str(cloned_snapshot["caller_language"])
    context = DialogueTurnContext(
        session_id=session_id,
        turn_id="replay_turn_0001",
        user_text=caller_turn_text,
        language=caller_language,
    )

    # Capture pre-turn digest before applying variant-specific prompt_version override.
    pre_turn_digest = state_snapshot.digest
    started_ns = time.perf_counter_ns()
    if run_mode == "fixture":
        adapter: ScriptedEMIDialogueAdapter | _VariantSarvamAdapter = _make_fixture_adapter(
            variant=variant,
            session_id=session_id,
            initial_snapshot=state_snapshot,
            model_id=model_id,
        )
        # Preserve consistent requested model_id across both variants.
        adapter.state.model_id = model_id
    else:
        assert sarvam_api_key is not None
        adapter = _VariantSarvamAdapter(
            variant=variant,
            api_key=sarvam_api_key,
            model_id=model_id,
            sampling_settings=sampling_settings,
            session_id=session_id,
            initial_snapshot=state_snapshot,
            base_url=sarvam_base_url,
            http_post=sarvam_http_post,
        )

    reply = await adapter.respond(context)
    elapsed_ms = round((time.perf_counter_ns() - started_ns) / 1_000_000.0, 3)

    tool_calls = [_canonical_tool_record(idx, ev) for idx, ev in enumerate(reply.tool_events)]
    final_complaint_count = len(adapter.fixture_store.complaints)
    policy_violations = list(reply.metadata.get("policy_violations") or [])
    expected_check = _evaluate_expected_action(
        snapshot=cloned_snapshot,
        tool_calls=tool_calls,
        final_active_month=adapter.state.active_month,
        final_complaint_count=final_complaint_count,
        initial_complaint_count=initial_complaint_count,
        policy_violations=policy_violations,
    )

    sanitized_reply_text = sanitize_sensitive_text(reply.text)
    raw_usage = reply.metadata.get("usage")
    if isinstance(raw_usage, dict) and any(
        isinstance(raw_usage.get(k), int)
        for k in ("prompt_tokens", "completion_tokens", "total_tokens")
    ):
        p_tok = int(raw_usage.get("prompt_tokens", 0) or 0)
        c_tok = int(raw_usage.get("completion_tokens", 0) or 0)
        t_tok = int(raw_usage.get("total_tokens", p_tok + c_tok) or (p_tok + c_tok))
        llm_usage: dict[str, Any] = {
            "prompt": p_tok,
            "completion": c_tok,
            "total": t_tok,
            "unit": "tokens",
            "usage_source": "provider_reported",
        }
    else:
        llm_usage = {
            "prompt": None,
            "completion": None,
            "total": None,
            "unit": "tokens",
            "usage_source": "unavailable_offline_fixture",
        }
    estimated_stage_usage = {
        "stt_billable_ms": None,
        "stt_usage_source": "unavailable_text_only_replay",
        "llm_usage": llm_usage,
        "tts_char_count": len(sanitized_reply_text),
        "tts_usage_source": "estimated_text_length",
    }

    return {
        "slot": slot_label,
        "prompt_version": variant.prompt_version,
        "prompt_label": variant.label,
        "role": variant.role,
        "is_test_variant": variant.is_test_variant,
        "warning": variant.warning,
        "run_mode": run_mode,
        "execution_provider": reply.provider,
        "model_id": model_id,
        "sampling_settings": sampling_settings,
        "fixture_clock": clock_snapshot,
        "language": reply.language or caller_language,
        "reply_text": sanitized_reply_text,
        "tool_calls": tool_calls,
        "final_active_month": adapter.state.active_month,
        "final_branch": adapter.state.active_branch,
        "final_verification_status": adapter.state.verification_status,
        "final_consent_status": adapter.state.consent_status,
        "initial_complaint_count": initial_complaint_count,
        "final_complaint_count": final_complaint_count,
        "confirmed_demo_reference": reply.metadata.get("confirmed_demo_reference"),
        "policy_violations": policy_violations,
        "expected_action_check": expected_check,
        "estimated_stage_usage": estimated_stage_usage,
        "elapsed_ms": elapsed_ms,
        "pre_turn_digest": pre_turn_digest,
        "simulated_fixture_run": run_mode == "fixture",
    }


async def compare_prompts_on_snapshot(
    *,
    snapshot: dict[str, Any],
    prompt_a: str,
    prompt_b: str,
    run_mode: RunMode = "fixture",
    execution_order: ExecutionOrder = "a_then_b",
    sarvam_api_key: str | None = None,
    sarvam_key_configured: bool | None = None,
    mistral_key_present: bool = False,
    sarvam_base_url: str = "https://api.sarvam.ai/v2",
    sarvam_http_post: HttpPostFn | None = None,
) -> dict[str, Any]:
    """Run an isolated controlled comparison of two prompt versions on one saved text snapshot."""
    if run_mode not in {"fixture", "live"}:
        raise ValueError(f"Unsupported run_mode {run_mode!r}; choose 'fixture' or 'live'.")
    if execution_order not in EXPECTED_EXECUTION_ORDERS:
        raise ValueError(
            f"Unsupported execution_order {execution_order!r}; choose 'a_then_b' or 'b_then_a'."
        )

    reasons = validate_snapshot_for_replay(snapshot)
    if reasons:
        raise IncompatibleSnapshotError(reasons)

    variant_a = get_prompt_variant(prompt_a)
    if variant_a is None:
        raise ValueError(f"Unknown prompt_a version {prompt_a!r}.")
    variant_b = get_prompt_variant(prompt_b)
    if variant_b is None:
        raise ValueError(f"Unknown prompt_b version {prompt_b!r}.")

    resolved_sarvam_key: str | None = None
    if run_mode == "live":
        if sarvam_api_key is not None:
            resolved_sarvam_key = sarvam_api_key.strip() or None
        elif sarvam_key_configured is False:
            resolved_sarvam_key = None
        else:
            resolved_sarvam_key = load_sarvam_api_key()
        if not resolved_sarvam_key:
            raise LiveReplayBlockedError(
                message=(
                    "Live Sarvam replay is blocked: SARVAM_API_KEY is not configured on the backend. "
                    "MISTRAL_KEY cannot authenticate Sarvam 105B Conversations. "
                    "Select run_mode='fixture' for offline replay."
                ),
                mistral_key_present=mistral_key_present,
            )

    original_complaints_before = len(snapshot["fixture_snapshot"].get("complaints", {}))
    snapshot_before_json = json.dumps(snapshot, sort_keys=True, ensure_ascii=True)

    if execution_order == "a_then_b":
        first_spec = ("A", variant_a)
        second_spec = ("B", variant_b)
    else:
        first_spec = ("B", variant_b)
        second_spec = ("A", variant_a)

    try:
        first_res = await _execute_single_run(
            slot_label=first_spec[0],
            variant=first_spec[1],
            snapshot=snapshot,
            run_mode=run_mode,
            sarvam_api_key=resolved_sarvam_key,
            sarvam_base_url=sarvam_base_url,
            sarvam_http_post=sarvam_http_post,
        )
        second_res = await _execute_single_run(
            slot_label=second_spec[0],
            variant=second_spec[1],
            snapshot=snapshot,
            run_mode=run_mode,
            sarvam_api_key=resolved_sarvam_key,
            sarvam_base_url=sarvam_base_url,
            sarvam_http_post=sarvam_http_post,
        )
    except MissingProviderCredentialError as exc:
        raise LiveReplayBlockedError(
            message=str(exc),
            mistral_key_present=mistral_key_present,
        ) from None
    except SarvamAPIError as exc:
        raise LiveReplayBlockedError(
            code="sarvam_api_error",
            message=str(exc),
            mistral_key_present=mistral_key_present,
        ) from None

    if execution_order == "a_then_b":
        run_a, run_b = first_res, second_res
    else:
        run_b, run_a = first_res, second_res

    original_complaints_after = len(snapshot["fixture_snapshot"].get("complaints", {}))
    original_unmutated = (
        json.dumps(snapshot, sort_keys=True, ensure_ascii=True) == snapshot_before_json
    )

    first_divergence, behavior_match, wording_differs = compute_first_divergence(run_a, run_b)
    behavior_passed = (
        bool(run_a["expected_action_check"]["passed"])
        and bool(run_b["expected_action_check"]["passed"])
        and behavior_match
    )

    return {
        "comparable": True,
        "status": "compared",
        "run_mode": run_mode,
        "execution_order": execution_order,
        "snapshot_id": snapshot["snapshot_id"],
        "snapshot_label": snapshot.get("label") or snapshot["snapshot_id"],
        "schema_version": snapshot["schema_version"],
        "fixture_id": snapshot["fixture_id"],
        "fixture_revision": snapshot["fixture_revision"],
        "caller_turn_text": sanitize_sensitive_text(str(snapshot["caller_turn_text"])),
        "caller_language": snapshot["caller_language"],
        "model_id": snapshot["model_id"],
        "sampling_settings": copy.deepcopy(snapshot["sampling_settings"]),
        "contains_audio": False,
        "uses_test_variant": bool(variant_a.is_test_variant or variant_b.is_test_variant),
        "run_a": run_a,
        "run_b": run_b,
        "first_divergence": first_divergence,
        "behavior_match": behavior_match,
        "behavior_passed": behavior_passed,
        "expected_action_passed": (
            bool(run_a["expected_action_check"]["passed"])
            and bool(run_b["expected_action_check"]["passed"])
        ),
        "wording_differs": wording_differs,
        "invariants": {
            "same_pre_turn_digest": run_a["pre_turn_digest"] == run_b["pre_turn_digest"],
            "same_caller_input": True,
            "same_fixture_clock": run_a["fixture_clock"] == run_b["fixture_clock"],
            "same_model_id": run_a["model_id"] == run_b["model_id"],
            "same_sampling_settings": run_a["sampling_settings"] == run_b["sampling_settings"],
            "only_prompt_version_varies": True,
            "original_snapshot_unmutated": original_unmutated,
            "original_complaint_count_before": original_complaints_before,
            "original_complaint_count_after": original_complaints_after,
            "pre_turn_digest_a": run_a["pre_turn_digest"],
            "pre_turn_digest_b": run_b["pre_turn_digest"],
        },
        "disclosure": (
            "Offline fixture replay (no external LLM calls)."
            if run_mode == "fixture"
            else "Live Sarvam 105B replay executed on backend."
        ),
    }
