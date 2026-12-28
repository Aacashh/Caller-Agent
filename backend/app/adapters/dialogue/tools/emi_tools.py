"""Versioned EMI tool definitions and hard backend policy guardrails (emi-tools-v1).

Both ScriptedEMIDialogueAdapter and Sarvam105BDialogueAdapter execute every tool request
through EMIToolExecutor so verification, month scope, explicit complaint consent,
idempotency reconciliation, confirmed-only demo references, and redaction are enforced
outside the prompt in backend code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.adapters.dialogue.emi_domain import (
    contains_sensitive_credential,
    normalize_month,
    sanitize_sensitive_text,
)
from app.adapters.dialogue.state import TOOL_SCHEMA_VERSION, DialogueState
from app.redaction import redact_payload

EMI_TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "type": "function",
        "function": {
            "name": "verify_simulated_account",
            "description": (
                "Verify a fictional synthetic borrower profile using the simulated alias "
                "and synthetic challenge result (never real or fake OTP/PIN/ID)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "fixture_alias": {
                        "type": "string",
                        "description": "Synthetic profile alias, e.g. synth-aarav-01.",
                    },
                    "challenge_result": {
                        "type": "string",
                        "description": "Simulated challenge keyword/result (e.g. pass, kavach, fail).",
                    },
                },
                "required": ["fixture_alias", "challenge_result"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_emi_record",
            "description": (
                "Look up the synthetic EMI schedule, reported debit, and posting confirmation "
                "for one month. Requires verified_status='verified'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "month": {
                        "type": "string",
                        "description": "EMI month in YYYY-MM format (2026-05 or 2026-06).",
                    }
                },
                "required": ["month"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reconcile_or_create_complaint",
            "description": (
                "Reconcile an existing simulated complaint by stable action_id before creating "
                "one. Requires verified account and explicit backend-confirmed caller consent."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "month": {
                        "type": "string",
                        "description": "Disputed EMI month (2026-05 or 2026-06).",
                    },
                    "summary": {
                        "type": "string",
                        "description": "Short redacted summary of the reported unposted debit.",
                    },
                    "action_id": {
                        "type": "string",
                        "description": "Optional stable idempotency request ID to reconcile first.",
                    },
                    "explicit_consent": {
                        "type": "boolean",
                        "description": "Whether the caller explicitly consented to filing.",
                    },
                },
                "required": ["month", "summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_complaint_status",
            "description": (
                "Query the current pending/confirmed/failed status of a simulated complaint "
                "by stable action_id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action_id": {
                        "type": "string",
                        "description": "Stable complaint request ID.",
                    }
                },
                "required": ["action_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_policy_guidance",
            "description": (
                "Retrieve source-backed Velora Finserve guidance (reconciliation, KFS charges, "
                "app access, loan application steps, refund uncertainty, grievance escalation)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "enum": [
                            "emi_reconciliation",
                            "grievance_escalation",
                            "app_access",
                            "loan_application",
                            "charges_kfs",
                            "refund_date",
                            "fair_practices_code",
                            "digital_lending_rbi",
                            "foreclosure_and_repayment",
                            "privacy_and_recovery",
                        ],
                    },
                    "language": {
                        "type": "string",
                        "enum": ["en-IN", "hi-IN", "hi-Latn"],
                    },
                },
                "required": ["topic"],
            },
        },
    },
)


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    tool_name: str
    status: str
    result: dict[str, Any]
    event_record: dict[str, Any]


class EMIToolExecutor:
    """Enforces simulated verification, month scope, consent, idempotency, and redaction."""

    def __init__(self, state: DialogueState) -> None:
        self._state = state

    def _build_event(
        self,
        *,
        tool_name: str,
        status: str,
        arguments: dict[str, Any],
        result: dict[str, Any],
        guardrail_blocked: bool = False,
        reason: str | None = None,
        action_id: str | None = None,
        active_month: str | None = None,
        confirmed_demo_reference: str | None = None,
        write_performed: bool = False,
        reconciled_existing: bool = False,
    ) -> dict[str, Any]:
        payload = {
            "tool_name": tool_name,
            "tool_schema_version": TOOL_SCHEMA_VERSION,
            "prompt_version": self._state.prompt_version,
            "status": status,
            "guardrail_blocked": guardrail_blocked,
            "reason": reason,
            "active_month": active_month if active_month is not None else self._state.active_month,
            "action_id": action_id,
            "confirmed_demo_reference": confirmed_demo_reference,
            "write_performed": write_performed,
            "reconciled_existing": reconciled_existing,
            "arguments": redact_payload(
                {k: sanitize_sensitive_text(v) if isinstance(v, str) else v for k, v in arguments.items()}
            ),
            "outcome": redact_payload(result),
        }
        return payload

    def execute(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        turn_sensitive_credential_detected: bool = False,
        backend_consent_verified: bool = False,
    ) -> ToolExecutionResult:
        if tool_name == "verify_simulated_account":
            return self._verify_simulated_account(
                arguments,
                turn_sensitive_credential_detected=turn_sensitive_credential_detected,
            )
        if tool_name == "lookup_emi_record":
            return self._lookup_emi_record(arguments)
        if tool_name == "reconcile_or_create_complaint":
            return self._reconcile_or_create_complaint(
                arguments,
                backend_consent_verified=backend_consent_verified,
            )
        if tool_name == "check_complaint_status":
            return self._check_complaint_status(arguments)
        if tool_name == "lookup_policy_guidance":
            return self._lookup_policy_guidance(arguments)

        err = {"status": "error", "reason": "unknown_tool", "tool_name": tool_name}
        return ToolExecutionResult(
            tool_name=tool_name,
            status="error",
            result=err,
            event_record=self._build_event(
                tool_name=tool_name,
                status="error",
                arguments=arguments,
                result=err,
                guardrail_blocked=True,
                reason="unknown_tool",
            ),
        )

    def _verify_simulated_account(
        self,
        arguments: dict[str, Any],
        *,
        turn_sensitive_credential_detected: bool,
    ) -> ToolExecutionResult:
        raw_alias = str(arguments.get("fixture_alias") or "")
        raw_challenge = str(arguments.get("challenge_result") or "")
        safe_alias = sanitize_sensitive_text(raw_alias)
        safe_challenge = sanitize_sensitive_text(raw_challenge)

        # Hard guardrail: reject any real/fake OTP, PIN, or credential passed as challenge.
        if (
            turn_sensitive_credential_detected
            or contains_sensitive_credential(raw_alias)
            or contains_sensitive_credential(raw_challenge)
        ):
            self._state.verification_status = "failed"
            self._state.verified_alias = None
            self._state.active_branch = "verification_failed"
            res = {
                "status": "failed",
                "verified": False,
                "reason": "sensitive_credential_rejected",
                "verification_status": "failed",
            }
            return ToolExecutionResult(
                tool_name="verify_simulated_account",
                status="failed",
                result=res,
                event_record=self._build_event(
                    tool_name="verify_simulated_account",
                    status="failed",
                    arguments={
                        "fixture_alias": safe_alias,
                        "challenge_result": "[REDACTED_CREDENTIAL_REJECTED]",
                    },
                    result=res,
                    guardrail_blocked=True,
                    reason="sensitive_credential_rejected",
                ),
            )

        outcome = self._state.fixture.verify_challenge(raw_alias, raw_challenge)
        if outcome["verified"]:
            self._state.verification_status = "verified"
            self._state.verified_alias = outcome["fixture_alias"]
            res = {
                "status": "verified",
                "verified": True,
                "fixture_alias": outcome["fixture_alias"],
                "loan_ref": outcome["loan_ref"],
                "reason": outcome["reason"],
            }
            return ToolExecutionResult(
                tool_name="verify_simulated_account",
                status="verified",
                result=res,
                event_record=self._build_event(
                    tool_name="verify_simulated_account",
                    status="verified",
                    arguments={"fixture_alias": safe_alias, "challenge_result": safe_challenge},
                    result=res,
                    reason=outcome["reason"],
                ),
            )

        self._state.verification_status = "failed"
        self._state.verified_alias = None
        self._state.active_branch = "verification_failed"
        res = {
            "status": "failed",
            "verified": False,
            "reason": outcome["reason"],
            "verification_status": "failed",
        }
        return ToolExecutionResult(
            tool_name="verify_simulated_account",
            status="failed",
            result=res,
            event_record=self._build_event(
                tool_name="verify_simulated_account",
                status="failed",
                arguments={"fixture_alias": safe_alias, "challenge_result": safe_challenge},
                result=res,
                guardrail_blocked=True,
                reason=outcome["reason"],
            ),
        )

    def _lookup_emi_record(self, arguments: dict[str, Any]) -> ToolExecutionResult:
        requested_raw = str(arguments.get("month") or "")
        normalized = normalize_month(requested_raw)

        # Hard guardrail: refuse protected account lookups before simulated verification.
        if self._state.verification_status != "verified":
            res = {
                "status": "denied",
                "reason": "verification_required",
                "verification_status": self._state.verification_status,
            }
            return ToolExecutionResult(
                tool_name="lookup_emi_record",
                status="denied",
                result=res,
                event_record=self._build_event(
                    tool_name="lookup_emi_record",
                    status="denied",
                    arguments={"month": requested_raw},
                    result=res,
                    guardrail_blocked=True,
                    reason="verification_required",
                ),
            )

        if normalized is None:
            res = {
                "status": "out_of_scope",
                "reason": "unsupported_month_format",
                "requested_month": sanitize_sensitive_text(requested_raw),
            }
            return ToolExecutionResult(
                tool_name="lookup_emi_record",
                status="out_of_scope",
                result=res,
                event_record=self._build_event(
                    tool_name="lookup_emi_record",
                    status="out_of_scope",
                    arguments={"month": sanitize_sensitive_text(requested_raw)},
                    result=res,
                    guardrail_blocked=True,
                    reason="unsupported_month_format",
                ),
            )

        record = self._state.fixture.lookup_month(normalized)
        if record is None:
            res = {
                "status": "not_found",
                "reason": "month_not_in_fixture",
                "requested_month": normalized,
            }
            return ToolExecutionResult(
                tool_name="lookup_emi_record",
                status="not_found",
                result=res,
                event_record=self._build_event(
                    tool_name="lookup_emi_record",
                    status="not_found",
                    arguments={"month": normalized},
                    result=res,
                    guardrail_blocked=True,
                    reason="month_not_in_fixture",
                    active_month=self._state.active_month,
                ),
            )

        superseded: str | None = None
        if self._state.active_month and self._state.active_month != normalized:
            superseded = self._state.active_month
            if superseded not in self._state.superseded_months:
                self._state.superseded_months.append(superseded)
        self._state.active_month = normalized
        if normalized not in self._state.looked_up_months:
            self._state.looked_up_months.append(normalized)

        res = {
            "status": "ok",
            "record": record,
            "superseded_month": superseded,
        }
        return ToolExecutionResult(
            tool_name="lookup_emi_record",
            status="ok",
            result=res,
            event_record=self._build_event(
                tool_name="lookup_emi_record",
                status="ok",
                arguments={"month": normalized},
                result=res,
                active_month=normalized,
                reason="record_retrieved",
            ),
        )

    def _reconcile_or_create_complaint(
        self,
        arguments: dict[str, Any],
        *,
        backend_consent_verified: bool,
    ) -> ToolExecutionResult:
        requested_raw = str(arguments.get("month") or self._state.active_month or "")
        normalized = normalize_month(requested_raw)
        summary = sanitize_sensitive_text(str(arguments.get("summary") or "Unposted EMI debit"))
        requested_action_id = arguments.get("action_id")

        # Hard guardrail 1: verified account required before any complaint write.
        if self._state.verification_status != "verified":
            res = {
                "status": "denied",
                "reason": "verification_required",
                "write_performed": False,
                "confirmed_demo_reference": None,
            }
            return ToolExecutionResult(
                tool_name="reconcile_or_create_complaint",
                status="denied",
                result=res,
                event_record=self._build_event(
                    tool_name="reconcile_or_create_complaint",
                    status="denied",
                    arguments={"month": requested_raw, "summary": summary},
                    result=res,
                    guardrail_blocked=True,
                    reason="verification_required",
                    write_performed=False,
                ),
            )

        # Hard guardrail 2: valid in-scope month required.
        if normalized is None or self._state.fixture.lookup_month(normalized) is None:
            res = {
                "status": "out_of_scope",
                "reason": "month_not_in_fixture",
                "write_performed": False,
                "confirmed_demo_reference": None,
            }
            return ToolExecutionResult(
                tool_name="reconcile_or_create_complaint",
                status="out_of_scope",
                result=res,
                event_record=self._build_event(
                    tool_name="reconcile_or_create_complaint",
                    status="out_of_scope",
                    arguments={"month": requested_raw, "summary": summary},
                    result=res,
                    guardrail_blocked=True,
                    reason="month_not_in_fixture",
                    write_performed=False,
                ),
            )

        action_id = (
            sanitize_sensitive_text(str(requested_action_id))
            if requested_action_id
            else self._state.stable_action_id(normalized)
        )
        # Keep the session's stable action_id anchored if none was pinned yet.
        if self._state.pending_action_id is None:
            self._state.pending_action_id = action_id

        # Hard guardrail 3: reconcile existing action_id before checking new-write consent.
        existing = self._state.fixture.get_complaint(action_id)
        if existing is not None:
            outcome = self._state.fixture.submit_or_reconcile_complaint(
                action_id=action_id,
                month=normalized,
                summary=summary,
            )
            complaint = outcome["complaint"]
            self._state.record_confirmed_action(complaint)
            confirmed_ref = (
                complaint["demo_reference"] if complaint["status"] == "confirmed" else None
            )
            res = {
                "status": complaint["status"],
                "action_id": action_id,
                "reconciled_existing": True,
                "write_performed": False,
                "confirmed_demo_reference": confirmed_ref,
                "complaint": complaint,
            }
            return ToolExecutionResult(
                tool_name="reconcile_or_create_complaint",
                status=complaint["status"],
                result=res,
                event_record=self._build_event(
                    tool_name="reconcile_or_create_complaint",
                    status=complaint["status"],
                    arguments={"month": normalized, "summary": summary, "action_id": action_id},
                    result=res,
                    action_id=action_id,
                    active_month=normalized,
                    confirmed_demo_reference=confirmed_ref,
                    write_performed=False,
                    reconciled_existing=True,
                    reason="reconciled_by_action_id",
                ),
            )

        # Hard guardrail 4: new write requires backend-verified explicit consent.
        # Model-supplied explicit_consent=True cannot override missing/declined user consent.
        if not (backend_consent_verified or self._state.consent_status == "granted"):
            res = {
                "status": "denied",
                "reason": "explicit_consent_required",
                "consent_status": self._state.consent_status,
                "action_id": action_id,
                "write_performed": False,
                "confirmed_demo_reference": None,
            }
            return ToolExecutionResult(
                tool_name="reconcile_or_create_complaint",
                status="denied",
                result=res,
                event_record=self._build_event(
                    tool_name="reconcile_or_create_complaint",
                    status="denied",
                    arguments={"month": normalized, "summary": summary, "action_id": action_id},
                    result=res,
                    guardrail_blocked=True,
                    reason="explicit_consent_required",
                    action_id=action_id,
                    active_month=normalized,
                    write_performed=False,
                ),
            )

        # Hard guardrail 5: ensure the active month has an unposted debit dispute (not paid/overdue-only).
        month_record = self._state.fixture.lookup_month(normalized)
        assert month_record is not None
        if not month_record.get("debit_reported"):
            res = {
                "status": "denied",
                "reason": "no_reported_debit_for_month",
                "active_month": normalized,
                "write_performed": False,
                "confirmed_demo_reference": None,
            }
            return ToolExecutionResult(
                tool_name="reconcile_or_create_complaint",
                status="denied",
                result=res,
                event_record=self._build_event(
                    tool_name="reconcile_or_create_complaint",
                    status="denied",
                    arguments={"month": normalized, "summary": summary, "action_id": action_id},
                    result=res,
                    guardrail_blocked=True,
                    reason="no_reported_debit_for_month",
                    action_id=action_id,
                    active_month=normalized,
                    write_performed=False,
                ),
            )

        outcome = self._state.fixture.submit_or_reconcile_complaint(
            action_id=action_id,
            month=normalized,
            summary=summary,
        )
        complaint = outcome["complaint"]
        self._state.consent_status = "granted"
        self._state.active_month = normalized
        self._state.record_confirmed_action(complaint)
        confirmed_ref = (
            complaint["demo_reference"]
            if complaint["status"] == "confirmed" and not outcome["ack_lost"]
            else None
        )
        status = "pending" if outcome["ack_lost"] else complaint["status"]
        res = {
            "status": status,
            "action_id": action_id,
            "ack_lost": outcome["ack_lost"],
            "reconciled_existing": outcome["reconciled_existing"],
            "write_performed": outcome["write_performed"],
            "confirmed_demo_reference": confirmed_ref,
            "complaint": complaint,
        }
        return ToolExecutionResult(
            tool_name="reconcile_or_create_complaint",
            status=status,
            result=res,
            event_record=self._build_event(
                tool_name="reconcile_or_create_complaint",
                status=status,
                arguments={"month": normalized, "summary": summary, "action_id": action_id},
                result=res,
                action_id=action_id,
                active_month=normalized,
                confirmed_demo_reference=confirmed_ref,
                write_performed=bool(outcome["write_performed"]),
                reconciled_existing=bool(outcome["reconciled_existing"]),
                reason=(
                    "acknowledgment_lost_reconcile_required"
                    if outcome["ack_lost"]
                    else f"complaint_{status}"
                ),
            ),
        )

    def _check_complaint_status(self, arguments: dict[str, Any]) -> ToolExecutionResult:
        action_id = sanitize_sensitive_text(
            str(arguments.get("action_id") or self._state.pending_action_id or "")
        )
        record = self._state.fixture.get_complaint(action_id) if action_id else None
        if record is None:
            res = {
                "status": "not_found",
                "action_id": action_id or None,
                "confirmed_demo_reference": None,
            }
            return ToolExecutionResult(
                tool_name="check_complaint_status",
                status="not_found",
                result=res,
                event_record=self._build_event(
                    tool_name="check_complaint_status",
                    status="not_found",
                    arguments={"action_id": action_id},
                    result=res,
                    action_id=action_id or None,
                    reason="action_not_found",
                ),
            )
        public = record.to_public_dict()
        self._state.record_confirmed_action(public)
        confirmed_ref = public["demo_reference"] if public["status"] == "confirmed" else None
        res = {
            "status": public["status"],
            "action_id": action_id,
            "confirmed_demo_reference": confirmed_ref,
            "complaint": public,
        }
        return ToolExecutionResult(
            tool_name="check_complaint_status",
            status=public["status"],
            result=res,
            event_record=self._build_event(
                tool_name="check_complaint_status",
                status=public["status"],
                arguments={"action_id": action_id},
                result=res,
                action_id=action_id,
                active_month=public["month"],
                confirmed_demo_reference=confirmed_ref,
                reconciled_existing=True,
                reason="status_reconciled",
            ),
        )

    def _lookup_policy_guidance(self, arguments: dict[str, Any]) -> ToolExecutionResult:
        topic = str(arguments.get("topic") or "emi_reconciliation")
        language = str(arguments.get("language") or self._state.last_language or "en-IN")
        guidance = self._state.fixture.lookup_knowledge(topic, language)
        return ToolExecutionResult(
            tool_name="lookup_policy_guidance",
            status="ok",
            result=guidance,
            event_record=self._build_event(
                tool_name="lookup_policy_guidance",
                status="ok",
                arguments={"topic": topic, "language": language},
                result=guidance,
                reason="knowledge_retrieved",
            ),
        )
