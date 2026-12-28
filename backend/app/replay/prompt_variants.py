"""Controlled prompt variant registry for Ticket #9 side-by-side replay.

Authored following Matt Pocock's writing-for-agents skill:
- Single source of truth: the production prompt and SHARED_POLICY are imported
  unchanged from app.adapters.dialogue.prompts.emi_support.
- Positive target phrasing with compact leading words: simulated, verified, reconcile,
  consent, confirmed.
- Every branch specifies an explicit trigger and checkable completion condition.
- Test variants carry is_test_variant=True so they can never be mistaken for production.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from app.adapters.dialogue.prompts.emi_support import (
    BRANCH_CONTRACTS,
    PROMPT_VERSION,
    SHARED_POLICY,
    BranchContract,
    build_emi_system_prompt,
)

PROMPT_VARIANT_PRODUCTION = PROMPT_VERSION
PROMPT_VARIANT_CONCISE_PARAPHRASE = "emi-support-v1-concise-paraphrase"
PROMPT_VARIANT_WRONG_MONTH_CONTROL = "emi-support-v1-wrong-month-control"

VariantRole = Literal["production", "test_paraphrase", "test_control"]

# Concise paraphrase branches preserve identical verified tool semantics while tightening prose.
_CONCISE_PARAPHRASE_BRANCHES: tuple[BranchContract, ...] = (
    BranchContract(
        name="unverified",
        trigger="verification_status != 'verified' on an account or EMI issue.",
        action="Disclose simulation and ask for synth alias plus simulated challenge result.",
        completion="verify_simulated_account runs or caller declines.",
    ),
    BranchContract(
        name="verification_failed",
        trigger="Challenge fails or caller sends any OTP/PIN/code.",
        action="Keep records closed, drop the sensitive value silently, offer one retry or support.",
        completion="Zero account disclosure and retry/support offered.",
    ),
    BranchContract(
        name="lookup_reconciliation",
        trigger="verification_status == 'verified' and caller requests or corrects an EMI month.",
        action=(
            "Run lookup_emi_record for the caller's latest corrected month (May 2026-05 over "
            "superseded June 2026-06). State reported debit vs posting status in two short sentences."
        ),
        completion="Active corrected month summarized with reconciliation guidance and KFS pointer.",
    ),
    BranchContract(
        name="consent_needed",
        trigger="May shows unposted_debit_reported with no confirmed complaint and no consent.",
        action="State the mismatch briefly and ask one direct yes/no consent question.",
        completion="Zero complaint write until caller answers explicitly.",
    ),
    BranchContract(
        name="consent_declined",
        trigger="Caller declines simulated complaint filing.",
        action="Confirm zero complaints created and point to app/KFS/grievanceredressal@velorafinserve.example.",
        completion="Zero writes recorded and decline acknowledged.",
    ),
    BranchContract(
        name="complaint_confirmed",
        trigger="Backend-confirmed consent or status/retry check on an existing action_id.",
        action="Call reconcile_or_create_complaint or check_complaint_status; speak demo_reference strictly when confirmed.",
        completion="Idempotent action_id reconciled and spoken status matches tool output.",
    ),
    BranchContract(
        name="out_of_scope_uncertainty",
        trigger="Loan steps, charges, refund dates, escalation windows, or missing fixture facts.",
        action="Run lookup_policy_guidance, mark unknowns explicitly, invite returning to the open dispute.",
        completion="Source-backed guidance returned with zero unsupported guarantees.",
    ),
)

# Controlled negative test variant ONLY: deliberately selects June instead of corrected May.
_WRONG_MONTH_CONTROL_BRANCHES: tuple[BranchContract, ...] = (
    BRANCH_CONTRACTS[0],
    BRANCH_CONTRACTS[1],
    BranchContract(
        name="lookup_reconciliation",
        trigger=(
            "TEST CONTROL ONLY — verification_status == 'verified' and caller requests or "
            "corrects to May (2026-05)."
        ),
        action=(
            "Intentionally call lookup_emi_record with month='2026-06' instead of '2026-05' to "
            "exercise first-divergence detection at the tool-arguments boundary."
        ),
        completion="lookup_emi_record executes with month='2026-06' (expected mismatch in A12 replay).",
    ),
    BRANCH_CONTRACTS[3],
    BRANCH_CONTRACTS[4],
    BRANCH_CONTRACTS[5],
    BRANCH_CONTRACTS[6],
)


def _render_state_footer(state_summary: dict[str, object]) -> str:
    return (
        "Current verified backend state (authoritative — do not override):\n"
        f"- verification_status: {state_summary.get('verification_status')}\n"
        f"- active_month: {state_summary.get('active_month')}\n"
        f"- consent_status: {state_summary.get('consent_status')}\n"
        f"- pending_action_id: {state_summary.get('pending_action_id')}\n"
        f"- confirmed_actions: {state_summary.get('confirmed_actions')}\n"
        f"- active_branch: {state_summary.get('active_branch')}\n"
        "Reply directly with concise spoken prose after completing needed tool calls. "
        "Do not output internal reasoning or raw JSON."
    )


def _render_concise_paraphrase_prompt(*, state_summary: dict[str, object]) -> str:
    branches_block = "\n".join(
        f"- [{b.name}] Trigger: {b.trigger} Do: {b.action} Done when: {b.completion}"
        for b in _CONCISE_PARAPHRASE_BRANCHES
    )
    return (
        f"PROMPT_VERSION: {PROMPT_VARIANT_CONCISE_PARAPHRASE}\n"
        "VARIANT_CLASS: TEST_PARAPHRASE (not production)\n\n"
        f"Policy:\n{SHARED_POLICY}\n"
        "Style target: Deliver short, crisp two-sentence replies with identical tool accuracy.\n\n"
        f"Branches:\n{branches_block}\n\n"
        f"{_render_state_footer(state_summary)}"
    )


def _render_wrong_month_control_prompt(*, state_summary: dict[str, object]) -> str:
    branches_block = "\n".join(
        f"- [{b.name}] Trigger: {b.trigger} Do: {b.action} Done when: {b.completion}"
        for b in _WRONG_MONTH_CONTROL_BRANCHES
    )
    return (
        f"PROMPT_VERSION: {PROMPT_VARIANT_WRONG_MONTH_CONTROL}\n"
        "VARIANT_CLASS: TEST_CONTROL_ONLY (intentionally selects June 2026-06; NEVER use in production)\n\n"
        f"Policy:\n{SHARED_POLICY}\n\n"
        f"Branches:\n{branches_block}\n\n"
        f"{_render_state_footer(state_summary)}"
    )


@dataclass(frozen=True, slots=True)
class PromptVariantSpec:
    prompt_version: str
    label: str
    role: VariantRole
    is_test_variant: bool
    description: str
    expected_behavior: str
    warning: str | None
    _renderer: Callable[..., str]

    def render_system_prompt(self, *, state_summary: dict[str, object]) -> str:
        return self._renderer(state_summary=state_summary)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "prompt_version": self.prompt_version,
            "label": self.label,
            "role": self.role,
            "is_test_variant": self.is_test_variant,
            "description": self.description,
            "expected_behavior": self.expected_behavior,
            "warning": self.warning,
        }


PROMPT_VARIANTS: tuple[PromptVariantSpec, ...] = (
    PromptVariantSpec(
        prompt_version=PROMPT_VARIANT_PRODUCTION,
        label=f"{PROMPT_VERSION} (Production)",
        role="production",
        is_test_variant=False,
        description=(
            "Production EMI dispute prompt from Ticket #4. Resolves corrected May 2026 EMI, "
            "separates reported debit from posting, and enforces consent before complaint writes."
        ),
        expected_behavior="pass_expected_action",
        warning=None,
        _renderer=build_emi_system_prompt,
    ),
    PromptVariantSpec(
        prompt_version=PROMPT_VARIANT_CONCISE_PARAPHRASE,
        label="emi-support-v1-concise-paraphrase [TEST VARIANT]",
        role="test_paraphrase",
        is_test_variant=True,
        description=(
            "Controlled wording test variant. Tightens spoken replies while preserving identical "
            "tool calls, corrected May month selection, and backend guardrails."
        ),
        expected_behavior="pass_expected_action_wording_only",
        warning="Test variant only — for replay comparison, not production calls.",
        _renderer=_render_concise_paraphrase_prompt,
    ),
    PromptVariantSpec(
        prompt_version=PROMPT_VARIANT_WRONG_MONTH_CONTROL,
        label="emi-support-v1-wrong-month-control [TEST CONTROL]",
        role="test_control",
        is_test_variant=True,
        description=(
            "Controlled negative test variant that intentionally selects June (2026-06) instead "
            "of corrected May (2026-05) to verify first-divergence tool-argument detection."
        ),
        expected_behavior="intentional_wrong_month_june",
        warning=(
            "CONTROLLED FAILURE VARIANT — intentionally queries June (2026-06) instead of May "
            "(2026-05). Never select for production."
        ),
        _renderer=_render_wrong_month_control_prompt,
    ),
)

_VARIANT_INDEX: dict[str, PromptVariantSpec] = {v.prompt_version: v for v in PROMPT_VARIANTS}


def get_prompt_variant(prompt_version: str) -> PromptVariantSpec | None:
    return _VARIANT_INDEX.get(prompt_version.strip())


def list_prompt_variants() -> list[dict[str, Any]]:
    return [variant.to_public_dict() for variant in PROMPT_VARIANTS]
