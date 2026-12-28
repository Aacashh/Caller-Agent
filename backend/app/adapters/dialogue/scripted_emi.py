"""Deterministic scripted EMI dialogue adapter exercising the real tool/policy interface.

Uses the exact same DialogueState, EMIToolExecutor, EMI_TOOL_DEFINITIONS, and PROMPT_VERSION
as Sarvam105BDialogueAdapter so every branch (EN, HI, HX) and backend guardrail can be verified
offline with zero credentials and zero external requests.
"""

from __future__ import annotations

import re
from typing import Any

from app.adapters.dialogue.emi_domain import (
    build_demo_verification_request,
    build_demo_verification_retry,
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
from app.adapters.dialogue.prompts.emi_support import PROMPT_VERSION
from app.adapters.dialogue.state import DialogueState, DialogueStateSnapshot
from app.adapters.dialogue.tools.emi_tools import (
    EMI_TOOL_DEFINITIONS,
    EMIToolExecutor,
    ToolExecutionResult,
)
from app.adapters.protocols import DialogueReply, DialogueTurnContext
from app.fixtures.emi_cases import EMIFixtureStore


class ScriptedEMIDialogueAdapter:
    """Offline deterministic EMI dispute dialogue adapter implementing DialogueAdapter."""

    provider_id = "scripted-emi-local"
    model_id = "scripted-emi-local"
    supports_tools = True
    external_egress = False
    tool_definitions = EMI_TOOL_DEFINITIONS

    def __init__(
        self,
        *,
        session_id: str = "sess_emi_local",
        fixture_id: str | None = None,
        fixture_store: EMIFixtureStore | None = None,
        initial_snapshot: DialogueStateSnapshot | dict[str, Any] | None = None,
    ) -> None:
        fixture = fixture_store.clone() if fixture_store else EMIFixtureStore.for_fixture_id(fixture_id)
        self._state = DialogueState(
            session_id=session_id,
            model_id=self.model_id,
            fixture=fixture,
            prompt_version=PROMPT_VERSION,
        )
        if initial_snapshot is not None:
            self._state.restore(initial_snapshot)
            self._state.model_id = self.model_id
        self._executor = EMIToolExecutor(self._state)

    @property
    def state(self) -> DialogueState:
        return self._state

    @property
    def fixture_store(self) -> EMIFixtureStore:
        return self._state.fixture

    def get_pre_turn_snapshot(self) -> DialogueStateSnapshot:
        """Return an independent deep copy of current dialogue + fixture state."""
        return self._state.snapshot()

    def restore_snapshot(self, snapshot: DialogueStateSnapshot | dict[str, Any]) -> None:
        """Restore dialogue and fixture state from an independent snapshot copy."""
        self._state.restore(snapshot)
        self._state.model_id = self.model_id
        self._executor = EMIToolExecutor(self._state)

    def truncate_last_assistant_reply(
        self,
        *,
        heard_text: str,
        turn_id: str | None = None,
        truncation_certainty: str = "estimated",
        clarification_needed: bool = False,
        clarification_note: str | None = None,
    ) -> dict[str, Any]:
        """Remove unheard tail from delivered dialogue history after a takeover interruption."""
        return self._state.truncate_last_assistant_reply(
            heard_text=heard_text,
            turn_id=turn_id,
            truncation_certainty=truncation_certainty,
            clarification_needed=clarification_needed,
            clarification_note=clarification_note,
        )

    async def respond(self, context: DialogueTurnContext) -> DialogueReply:
        self._state.session_id = context.session_id
        pre_turn_snapshot = self._state.snapshot()
        raw_text = (context.user_text or "").strip()
        lang = detect_language(raw_text) if raw_text else (self._state.last_language or "en-IN")
        self._state.last_language = lang
        safe_user_text = sanitize_sensitive_text(raw_text)
        sensitive_detected = contains_sensitive_credential(raw_text)

        tool_results: list[ToolExecutionResult] = []
        reply_text = ""

        # Branch: sensitive credential volunteered (fake/real OTP or PIN).
        if sensitive_detected:
            tool_results.append(
                self._executor.execute(
                    "verify_simulated_account",
                    {
                        "fixture_alias": self._state.verified_alias or "redacted",
                        "challenge_result": "sensitive_credential_rejected",
                    },
                    turn_sensitive_credential_detected=True,
                )
            )
            self._state.active_branch = "verification_failed"
            reply_text = self._render_sensitive_rejected(lang)

        # Branch: explicit out-of-scope policy inquiry (loan steps, charges, refund date, escalation).
        elif (topic := classify_out_of_scope_topic(raw_text)) is not None:
            policy_res = self._executor.execute(
                "lookup_policy_guidance",
                {"topic": topic, "language": lang},
            )
            tool_results.append(policy_res)
            self._state.active_branch = "out_of_scope_uncertainty"
            reply_text = self._render_policy_guidance(
                lang,
                str(policy_res.result["guidance_text"]),
                has_open_dispute=self._state.active_month == "2026-05"
                and not self._state.confirmed_actions,
            )

        # Branch: complaint status check or retry after pending/lost-ack/confirmed.
        elif (
            self._state.pending_action_id is not None
            and (followup := classify_complaint_followup(raw_text)) is not None
        ):
            if followup == "status":
                res = self._executor.execute(
                    "check_complaint_status",
                    {"action_id": self._state.pending_action_id},
                )
            else:
                res = self._executor.execute(
                    "reconcile_or_create_complaint",
                    {
                        "month": self._state.active_month or "2026-05",
                        "summary": f"Simulated unposted debit dispute for {self._state.active_month or '2026-05'}",
                        "action_id": self._state.pending_action_id,
                        "explicit_consent": True,
                    },
                    backend_consent_verified=self._state.consent_status == "granted",
                )
            tool_results.append(res)
            reply_text = self._render_complaint_outcome(lang, res)

        elif (intake := self._intake(raw_text, lang)) is not None:
            self._state.active_branch = "intake"
            reply_text = intake

        # Branch: unverified / failed verification attempt.
        elif self._state.verification_status != "verified":
            alias, challenge = classify_verification_attempt(raw_text)
            requested_month = extract_month(raw_text)
            if requested_month:
                self._state.active_month = requested_month
            if alias is not None or challenge is not None:
                verify_res = self._executor.execute(
                    "verify_simulated_account",
                    {
                        "fixture_alias": alias or "",
                        "challenge_result": challenge or "",
                    },
                )
                tool_results.append(verify_res)
                if verify_res.status == "verified":
                    if self._state.active_month is not None:
                        lookup_res = self._executor.execute(
                            "lookup_emi_record",
                            {"month": self._state.active_month},
                        )
                        tool_results.append(lookup_res)
                        reply_text = self._render_lookup_reply(lang, lookup_res)
                    else:
                        self._state.active_branch = "lookup_reconciliation"
                        reply_text = self._render_ask_month(lang)
                else:
                    self._state.active_branch = "verification_failed"
                    reply_text = self._render_verification_failed(lang)
            else:
                self._state.active_branch = "unverified"
                reply_text = self._render_unverified_prompt(lang)

        # Branch: verified caller handling consent / complaint confirmation / month lookup/correction.
        else:
            mentioned_month = extract_month(raw_text)
            consent_intent = classify_consent_intent(raw_text)

            if self._state.consent_status == "pending" and consent_intent == "declined":
                self._state.consent_status = "declined"
                self._state.active_branch = "consent_declined"
                reply_text = self._render_consent_declined(lang)
            elif (
                self._state.consent_status in {"pending", "not_asked"}
                and consent_intent == "granted"
                and (self._state.active_month == "2026-05" or mentioned_month == "2026-05")
            ):
                month = mentioned_month or self._state.active_month or "2026-05"
                if self._state.active_month != month:
                    tool_results.append(
                        self._executor.execute("lookup_emi_record", {"month": month})
                    )
                action_id = self._state.stable_action_id(month)
                self._state.consent_status = "granted"
                comp_res = self._executor.execute(
                    "reconcile_or_create_complaint",
                    {
                        "month": month,
                        "summary": f"Synthetic reported debit with unconfirmed posting for {month}",
                        "action_id": action_id,
                        "explicit_consent": True,
                    },
                    backend_consent_verified=True,
                )
                tool_results.append(comp_res)
                reply_text = self._render_complaint_outcome(lang, comp_res)
            elif mentioned_month is not None:
                lookup_res = self._executor.execute(
                    "lookup_emi_record",
                    {"month": mentioned_month},
                )
                tool_results.append(lookup_res)
                reply_text = self._render_lookup_reply(lang, lookup_res)
            elif self._state.consent_status == "pending":
                self._state.active_branch = "consent_needed"
                reply_text = self._render_consent_question(lang)
            elif self._state.active_month is not None:
                lookup_res = self._executor.execute(
                    "lookup_emi_record",
                    {"month": self._state.active_month},
                )
                tool_results.append(lookup_res)
                reply_text = self._render_lookup_reply(lang, lookup_res)
            else:
                self._state.active_branch = "lookup_reconciliation"
                reply_text = self._render_ask_month(lang)

        confirmed_ref = self._state.latest_confirmed_reference()
        from app.adapters.dialogue.caller_cues import adapt
        reply_text = adapt(safe_user_text, lang, reply_text)
        violations = validate_reply_policy(reply_text, confirmed_reference=confirmed_ref)

        # Record sanitized delivered dialogue strictly after producing the reply.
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

        tool_events = tuple(res.event_record for res in tool_results)
        last_action_id = self._state.pending_action_id

        return DialogueReply(
            text=reply_text,
            language=lang,
            provider=self.provider_id,
            prompt_version=self._state.prompt_version,
            active_month=self._state.active_month,
            tool_events=tool_events,
            metadata={
                "model_id": self.model_id,
                "fixture_id": self._state.fixture.fixture_id,
                "fixture_revision": self._state.fixture.fixture_revision,
                "knowledge_version": self._state.knowledge_version,
                "active_branch": self._state.active_branch,
                "verification_status": self._state.verification_status,
                "consent_status": self._state.consent_status,
                "action_id": last_action_id,
                "confirmed_demo_reference": confirmed_ref,
                "superseded_months": list(self._state.superseded_months),
                "sensitive_credential_scrubbed": sensitive_detected,
                "policy_violations": violations,
                "simulated_fixture_run": True,
                "pre_turn_snapshot": pre_turn_snapshot.to_dict(),
                "pre_turn_snapshot_digest": pre_turn_snapshot.digest,
            },
        )

    def _intake(self, text: str, lang: str) -> str | None:
        history = self._state.delivered_turns
        if not self._state.call_direction:
            return None
        words = text.lower().strip(" .!?।")
        if re.fullmatch(r"(?:thanks?(?: you)?|thank you|bye|goodbye|that's all|धन्यवाद|शुक्रिया)", words):
            return "धन्यवाद। आपका दिन अच्छा रहे।" if lang == "hi-IN" else "Thanks for calling. Have a good day."
        if self._state.call_direction == "outbound" and not any(t["role"] == "user" for t in history):
            if re.match(r"^(?:no\b|not now|busy|call later|नहीं|अभी नहीं)", words):
                return "ठीक है। धन्यवाद।" if lang == "hi-IN" else "Of course. Thanks for your time. Goodbye."
            if words in {"yes", "sure", "okay", "ok", "go ahead", "हाँ", "haan"}:
                return self._render_unverified_prompt(lang)
        if self._state.verification_status != "unverified" or self._state.active_month:
            return None
        if extract_month(text) or any(classify_verification_attempt(text)) or re.search(
            r"\b(?:emi|emis|payment|installments?|instalments?|paid|debited?|debit|balance|overdue|"
            r"complaints?|account|repayment|statement|deducted|loan status|verify|verification)\b|"
            r"किस्त|खात|भुगतान|कट ग|शिकायत|ईएमआई", words
        ):
            return None
        if lang == "hi-IN":
            return "मैं किस्त, शुल्क या लोन आवेदन में मदद कर सकती हूँ। आपका सवाल क्या है?"
        if lang == "hi-Latn":
            return "मैं EMI, fees या loan application में मदद कर सकती हूँ। आपका सवाल क्या है?"
        return "I can help with payments, fees or loan applications. What would you like to know?"

    def _render_unverified_prompt(self, lang: str) -> str:
        return build_demo_verification_request(
            lang,
            introduce_demo=not any(turn["role"] == "assistant" for turn in self._state.delivered_turns),
        )

    def _render_sensitive_rejected(self, lang: str) -> str:
        return build_demo_verification_retry(lang, sensitive=True)

    def _render_verification_failed(self, lang: str) -> str:
        return build_demo_verification_retry(lang)

    def _render_ask_month(self, lang: str) -> str:
        if lang == "hi-IN":
            return "डेमो की जाँच हो गई। आप मई की किस्त देखना चाहेंगे या जून की?"
        if lang == "hi-Latn":
            return "Demo check हो गया। May की EMI देखूँ या June की?"
        return "The demo check is complete. Should I look up May or June?"

    def _render_lookup_reply(self, lang: str, res: ToolExecutionResult) -> str:
        if res.status in {"out_of_scope", "not_found"}:
            self._state.active_branch = "out_of_scope_uncertainty"
            if lang == "hi-IN":
                return "उस महीने की जानकारी डेमो में नहीं है। क्या मैं मई या जून की किस्त देखूँ?"
            if lang == "hi-Latn":
                return "उस महीने की जानकारी demo में नहीं है। May या June की EMI देखूँ?"
            return "I can't see that month in the demo. Can I check May or June for you?"

        record = res.result["record"]
        month = record["month"]
        if month == "2026-05" and record.get("debit_reported") and not record.get("posting_confirmed"):
            self._state.consent_status = "pending"
            self._state.active_branch = "consent_needed"
            amount = format(record["debit_amount_inr"], ",")
            question = self._render_consent_question(lang)
            if lang == "hi-IN":
                return (
                    f"ठीक है, मई 2026 की किस्त। {amount} रुपये कटने की सूचना है, लेकिन ऐप में अभी बकाया "
                    f"दिख रहा है। भुगतान दर्ज होने की पुष्टि बाकी है। जाँच पूरी होने तक इंतज़ार कीजिए। {question}"
                )
            if lang == "hi-Latn":
                return (
                    f"ठीक है, May 2026 की EMI। {amount} रुपये debit होने की खबर है, लेकिन app में अभी "
                    f"overdue दिख रहा है। Payment दर्ज होने की पुष्टि बाकी है। Check पूरा होने तक रुकिए। {question}"
                )
            return (
                f"Got it, May 2026. The debit of {amount} rupees was reported, but the EMI hasn't been "
                f"marked paid and the app still shows it as overdue. Please give the payment time to settle. "
                f"{question}"
            )

        self._state.active_branch = "lookup_reconciliation"
        if lang == "hi-IN":
            return "जून 2026 की किस्त अभी बकाया दिख रही है। उस महीने पैसे कटने की कोई सूचना नहीं है।"
        if lang == "hi-Latn":
            return "June 2026 की EMI अभी overdue दिख रही है। उस महीने का कोई debit report नहीं हुआ है।"
        return "The June 2026 EMI still shows as overdue. There's no reported debit for that month."

    def _render_consent_question(self, lang: str) -> str:
        if lang == "hi-IN":
            return "क्या मैं मई की किस्त के लिए डेमो शिकायत दर्ज करूँ?"
        if lang == "hi-Latn":
            return "May की EMI के लिए demo complaint दर्ज करूँ?"
        return "Should I log a demo complaint for your May EMI?"

    def _render_consent_declined(self, lang: str) -> str:
        email = "grievanceredressal@velorafinserve.example"
        if lang == "hi-IN":
            return f"ठीक है, मैंने शिकायत दर्ज नहीं की। ऐप की चैट में मदद लें या {email} पर लिखें।"
        if lang == "hi-Latn":
            return f"ठीक है, complaint दर्ज नहीं की। मदद के लिए app में chat करें या {email} पर लिखें।"
        return f"Okay, I haven't filed a complaint. You can follow up in app chat or email {email}."

    def _render_complaint_outcome(self, lang: str, res: ToolExecutionResult) -> str:
        status = res.status
        confirmed_ref = res.result.get("confirmed_demo_reference")
        reconciled = bool(res.result.get("reconciled_existing"))
        self._state.active_branch = "complaint_confirmed"

        if status == "confirmed" and confirmed_ref:
            if lang == "hi-IN":
                status_text = (
                    "आपकी पिछली डेमो शिकायत मिल गई और दर्ज है।"
                    if reconciled else "आपकी डेमो शिकायत दर्ज हो गई है।"
                )
                return f"{status_text} आपका रेफरेंस है {confirmed_ref}।"
            if lang == "hi-Latn":
                status_text = (
                    "आपकी पिछली demo complaint मिल गई और दर्ज है।"
                    if reconciled else "आपकी demo complaint दर्ज हो गई है।"
                )
                return f"{status_text} आपका reference है {confirmed_ref}।"
            status_text = (
                "I found your earlier demo complaint. It's confirmed."
                if reconciled else "Your demo complaint is confirmed."
            )
            return f"{status_text} Your reference is {confirmed_ref}."

        if status == "pending":
            if lang == "hi-IN":
                return "डेमो शिकायत अभी दर्ज हो रही है। रेफरेंस नहीं मिला है। क्या मैं फिर से देखूँ?"
            if lang == "hi-Latn":
                return "Demo complaint अभी pending है। Reference नहीं मिला है। फिर से check करूँ?"
            return "The demo complaint is still pending, so there's no reference yet. Should I check again?"

        if lang == "hi-IN":
            return "डेमो शिकायत दर्ज नहीं हो सकी। आप ऐप की चैट में मदद ले सकते हैं।"
        if lang == "hi-Latn":
            return "Demo complaint दर्ज नहीं हो सकी। App की chat में मदद ले सकते हैं।"
        return "I couldn't confirm the demo complaint. You can reach support through the app chat."

    def _render_policy_guidance(
        self,
        lang: str,
        guidance_text: str,
        *,
        has_open_dispute: bool,
    ) -> str:
        if not has_open_dispute:
            return guidance_text
        if lang == "hi-IN":
            return f"{guidance_text} क्या हम आपकी मई EMI की जाँच पर वापस चलें?"
        if lang == "hi-Latn":
            return f"{guidance_text} Kya hum aapke May EMI dispute par wapas chalein?"
        return f"{guidance_text} Would you like to return to your open May EMI dispute?"
