"""Guarded dialogue and function calling shared by hosted chat providers."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.adapters.dialogue.emi_domain import (
    build_demo_verification_request,
    build_demo_verification_retry,
    build_safe_fallback_reply,
    classify_consent_intent,
    contains_sensitive_credential,
    detect_language,
    normalize_month,
    sanitize_sensitive_text,
    validate_reply_policy,
)
from app.adapters.dialogue.prompts.emi_support import PROMPT_VERSION, build_emi_system_prompt
from app.adapters.dialogue.state import DialogueState, DialogueStateSnapshot
from app.adapters.dialogue.tools.emi_tools import (
    EMI_TOOL_DEFINITIONS,
    EMIToolExecutor,
    ToolExecutionResult,
)
from app.adapters.protocols import DialogueReply, DialogueTurnContext
from app.fixtures.emi_cases import EMIFixtureStore

HttpPostFn = Callable[[str, dict[str, str], dict[str, Any], float], Awaitable[dict[str, Any]]]


class DialogueAPIError(RuntimeError):
    """Sanitized upstream failure with usage from completed requests in this turn."""

    def __init__(self, message: str, *, usage: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.usage = usage


def _accumulate_usage(totals: dict[str, Any], usage: Any) -> None:
    if not isinstance(usage, dict):
        totals["complete"] = False
        return
    for token_type in ("prompt_tokens", "completion_tokens", "total_tokens"):
        count = usage.get(token_type)
        if isinstance(count, int) and count >= 0:
            totals[token_type] += count
        else:
            totals["complete"] = False
    details = usage.get("prompt_tokens_details")
    cached_tokens = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached_tokens is None:
        cached_tokens = usage.get("cached_tokens") or usage.get("cached_prompt_tokens")
    if isinstance(cached_tokens, int) and cached_tokens >= 0:
        totals["cached_tokens"] += cached_tokens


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


def build_tool_status_phrase(
    tool_name: str,
    args: dict[str, Any],
    exec_res: ToolExecutionResult,
    language: str,
) -> str | None:
    """Return a short, voice-friendly status line spoken while Round 2 LLM runs."""
    lang = (language or "en-IN").strip()
    blocked = bool(exec_res.event_record.get("guardrail_blocked"))

    if tool_name == "verify_simulated_account":
        if exec_res.status == "verified":
            if lang == "hi-IN":
                return "धन्यवाद, मैं आपकी जानकारी खोल रही हूँ।"
            if lang == "hi-Latn":
                return "Thanks, मैं आपकी details देख रही हूँ।"
            return "Thanks, let me pull up your details."
        if lang == "hi-IN":
            return "मैं आपकी डेमो जानकारी जाँच रही हूँ।"
        if lang == "hi-Latn":
            return "मैं आपकी demo details check कर रही हूँ।"
        return "Let me check those demo details."

    if tool_name == "lookup_emi_record":
        if blocked:
            return None
        month = normalize_month(str(args.get("month") or ""))
        month_en = _MONTH_LABELS_EN.get(month or "", "")
        month_hi = _MONTH_LABELS_HI.get(month or "", "")
        if lang == "hi-IN":
            return f"मैं आपकी {month_hi} की EMI जाँच रही हूँ।" if month_hi else "मैं आपका EMI रिकॉर्ड देख रही हूँ।"
        if lang == "hi-Latn":
            return f"मैं आपकी {month_en} की EMI check कर रही हूँ।" if month_en else "मैं आपका EMI record check कर रही हूँ।"
        return f"Let me check your {month_en} EMI record." if month_en else "Let me check your EMI record."

    if tool_name == "lookup_policy_guidance":
        if lang == "hi-IN":
            return "मैं इस बारे में पॉलिसी देख रही हूँ।"
        if lang == "hi-Latn":
            return "मैं इस पर policy check कर रही हूँ।"
        return "Let me check our policy on that."

    if tool_name == "reconcile_or_create_complaint":
        if blocked:
            return None
        if exec_res.event_record.get("reconciled_existing"):
            if lang == "hi-IN":
                return "मैं आपकी मौजूदा शिकायत जाँच रही हूँ।"
            if lang == "hi-Latn":
                return "मैं आपकी existing complaint check कर रही हूँ।"
            return "Let me check that existing complaint."
        if lang == "hi-IN":
            return "ठीक है, मैं आपकी शिकायत दर्ज कर रही हूँ।"
        if lang == "hi-Latn":
            return "ठीक है, मैं आपकी complaint log कर रही हूँ।"
        return "Sure, I'm logging that complaint now."

    if tool_name == "check_complaint_status":
        if lang == "hi-IN":
            return "मैं आपकी शिकायत की स्थिति देख रही हूँ।"
        if lang == "hi-Latn":
            return "मैं आपकी complaint का status check कर रही हूँ।"
        return "Let me check your complaint status."

    return None


def _spoken_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return " ".join(
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ).strip()
    return ""


class EMIChatDialogueAdapter:
    """State and tool loop shared by chat providers serving the Velora Finserve demo."""

    provider_id: str
    api_error: type[DialogueAPIError]
    supports_tools = True
    external_egress = True
    tool_definitions = EMI_TOOL_DEFINITIONS

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model_id: str,
        timeout_seconds: float = 20.0,
        max_tool_rounds: int = 4,
        session_id: str,
        fixture_id: str | None = None,
        fixture_store: EMIFixtureStore | None = None,
        initial_snapshot: DialogueStateSnapshot | dict[str, Any] | None = None,
        http_post: HttpPostFn | None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self.model_id = model_id
        self._timeout_seconds = timeout_seconds
        self._max_tool_rounds = max_tool_rounds
        self._http_post = http_post
        self.supports_streaming = http_post is None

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
            self._state.prompt_version = PROMPT_VERSION
        self._executor = EMIToolExecutor(self._state)

    @property
    def state(self) -> DialogueState:
        return self._state

    @property
    def fixture_store(self) -> EMIFixtureStore:
        return self._state.fixture

    def get_pre_turn_snapshot(self) -> DialogueStateSnapshot:
        return self._state.snapshot()

    def restore_snapshot(self, snapshot: DialogueStateSnapshot | dict[str, Any]) -> None:
        self._state.restore(snapshot)
        self._state.model_id = self.model_id
        self._state.prompt_version = PROMPT_VERSION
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

    def _build_messages(self, safe_user_text: str) -> list[dict[str, Any]]:
        from app.adapters.dialogue.caller_cues import guidance
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": build_emi_system_prompt(state_summary=self._state.summary_for_prompt()) + guidance(safe_user_text),
            }
        ]
        if self._state.truncation_notes:
            last_note = self._state.truncation_notes[-1]
            if last_note.get("clarification_needed"):
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "The caller interrupted your previous reply. Do NOT assume they heard "
                            "any truncated/unheard portion; rely only on the delivered assistant "
                            f"messages below (truncation_certainty={last_note.get('truncation_certainty')})."
                        ),
                    }
                )
        for turn in self._state.delivered_turns:
            messages.append({"role": turn["role"], "content": turn["text"]})
        messages.append({"role": "user", "content": safe_user_text})
        return messages

    def _headers(self, session_id: str) -> dict[str, str]:
        raise NotImplementedError

    def _request_options(self) -> dict[str, Any]:
        return {"temperature": 0.2, "max_tokens": 350}

    async def _stream(self, url, headers, payload, timeout, on_text):
        raise NotImplementedError

    async def respond(
        self, context: DialogueTurnContext, *,
        on_sentence: Callable[[str, str], Awaitable[None]] | None = None,
        on_tool_call: Callable[[str, str, str], Awaitable[None]] | None = None,
    ) -> DialogueReply:
        self._state.session_id = context.session_id
        pre_turn_snapshot = self._state.snapshot()
        raw_text = (context.user_text or "").strip()
        lang = detect_language(raw_text) if raw_text else (self._state.last_language or "en-IN")
        self._state.last_language = lang
        sensitive_detected = contains_sensitive_credential(raw_text)
        safe_user_text = sanitize_sensitive_text(raw_text)

        # Compute explicit user consent strictly in backend code before invoking the model.
        consent_intent = classify_consent_intent(raw_text)
        backend_consent_verified = (
            self._state.verification_status == "verified"
            and self._state.consent_status in {"pending", "not_asked"}
            and consent_intent == "granted"
        )
        if self._state.consent_status == "pending" and consent_intent == "declined":
            self._state.consent_status = "declined"
            self._state.active_branch = "consent_declined"

        messages = self._build_messages(safe_user_text)
        tool_results: list[ToolExecutionResult] = []
        usage_totals: dict[str, Any] = {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cached_tokens": 0,
            "complete": True,
        }
        reply_text = ""
        url = f"{self._base_url}/chat/completions"

        # Record hard sensitive-credential guardrail before calling the model.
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

        committed = ""
        tool_status_sent = False

        async def forward(content: str) -> None:
            nonlocal committed
            if on_sentence is None:
                return
            if content.endswith("*") or content.count("**") % 2 == 1:
                return
            cleaned = content.replace("**", "")
            if not cleaned.strip().startswith(committed):
                return
            # Leave the unfinished sentence buffered. Avoid splitting decimal amounts,
            # internal markup or redactions across speech requests.
            # A greeting, complete sentence, or natural clause can start immediately.
            for boundary in re.finditer(r"[!?।](?=\s|$)|\.(?=\s|$)|[,;:—–](?=\s+[^\s\d०-९])", cleaned):
                prefix = cleaned[:boundary.end()].strip()
                if len(prefix) <= len(committed):
                    continue
                segment = prefix[len(committed):].strip()
                if prefix.endswith("."):
                    if re.search(
                        r"(?:\b(?:mr|mrs|dr|ms|rs|no|st|prof|sr|jr|inc|ltd|co|vs|etc|e\.g|i\.e)|\b[A-Z])\.$",
                        prefix,
                        re.I,
                    ):
                        continue
                    if re.search(r"[\d०-९]\.$", prefix) and (
                        boundary.end() >= len(cleaned) or not cleaned[boundary.end()].isspace()
                    ):
                        continue
                if prefix.endswith((",", ";", ":", "—", "–")):
                    min_words = 3 if not committed else 7
                    if len(segment.split()) < min_words:
                        continue
                if "@" in segment or "://" in segment:
                    return
                if re.search(r"[<>{}\[\]*_\x60]", prefix):
                    return
                if "DEMO-EMI" in segment.upper() and not re.search(r"\bDEMO-EMI-\d{6}-\d{3}\b", segment):
                    return
                if (
                    contains_sensitive_credential(prefix)
                    or sanitize_sensitive_text(prefix) != prefix
                    or validate_reply_policy(prefix, confirmed_reference=self._state.latest_confirmed_reference())
                ):
                    return
                await on_sentence(prefix, lang)
                committed = prefix

        previous_policy_args = None
        for _round in range(self._max_tool_rounds):
            if sensitive_detected:
                break
            if not committed:
                committed = ""
            payload = {
                "model": self.model_id,
                "messages": messages,
                "tools": [tool for tool in self.tool_definitions
                          if self._state.verification_status != "verified"
                          or tool["function"]["name"] != "verify_simulated_account"],
                "tool_choice": "auto",
                **self._request_options(),
            }
            try:
                args = (url, self._headers(context.session_id), payload, self._timeout_seconds)
                if self._http_post is None:
                    data = await self._stream(*args, forward)
                else:
                    data = await self._http_post(*args)
            except DialogueAPIError as exc:
                usage_totals["complete"] = False
                exc.usage = usage_totals
                raise

            _accumulate_usage(usage_totals, data.get("usage"))
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise self.api_error("Dialogue provider returned empty choices.", usage=usage_totals)
            message = choices[0].get("message")
            if not isinstance(message, dict):
                raise self.api_error("Dialogue provider returned no message.", usage=usage_totals)
            tool_calls = message.get("tool_calls") or []

            if not tool_calls:
                reply_text = _spoken_content(message.get("content"))
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content"),
                    "tool_calls": tool_calls,
                }
            )
            round_executions: list[tuple[str, dict[str, Any], ToolExecutionResult]] = []
            for tc in tool_calls:
                fn = tc.get("function") or {}
                tool_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        parsed_args = {}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}
                if not isinstance(parsed_args, dict):
                    parsed_args = {}

                # Only short-circuit a repeated read with no intervening action.
                if (tool_name == "lookup_policy_guidance" and len(tool_calls) == 1
                        and len(tool_results) == 1 and parsed_args == previous_policy_args):
                    reply_text = tool_results[0].result["guidance_text"]
                    break

                exec_res = self._executor.execute(
                    tool_name,
                    parsed_args,
                    turn_sensitive_credential_detected=sensitive_detected,
                    backend_consent_verified=backend_consent_verified,
                )
                if tool_name == "lookup_policy_guidance" and exec_res.status == "ok":
                    previous_policy_args = parsed_args
                tool_results.append(exec_res)
                round_executions.append((tool_name, parsed_args, exec_res))
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or f"call_{tool_name}"),
                        "name": tool_name,
                        "content": json.dumps(exec_res.result, ensure_ascii=False),
                    }
                )

            if reply_text:
                break
            if on_tool_call is not None and not tool_status_sent and not sensitive_detected and not committed:
                for t_name, t_args, t_res in round_executions:
                    status_text = build_tool_status_phrase(t_name, t_args, t_res, lang)
                    if status_text:
                        tool_status_sent = True
                        await on_tool_call(t_name, status_text, lang)
                        break

        # Post-output redaction + policy guardrail enforcement outside the prompt.
        reply_text = sanitize_sensitive_text(reply_text.replace("**", "").strip())
        confirmed_ref = self._state.latest_confirmed_reference()
        violations = validate_reply_policy(reply_text, confirmed_reference=confirmed_ref)
        policy_replaced = False
        if not reply_text or violations:
            if self._state.verification_status == "failed":
                reply_text = build_demo_verification_retry(lang, sensitive=sensitive_detected)
            elif self._state.verification_status == "unverified" and not any(
                result.tool_name == "lookup_policy_guidance" for result in tool_results
            ):
                reply_text = build_demo_verification_request(
                    lang,
                    introduce_demo=not any(turn["role"] == "assistant" for turn in self._state.delivered_turns),
                )
            else:
                reply_text = build_safe_fallback_reply(lang, confirmed_reference=confirmed_ref)
            policy_replaced = True

        if committed and not reply_text.startswith(committed):
            combined = f"{committed} {reply_text}"
            reply_text = committed if validate_reply_policy(combined, confirmed_reference=confirmed_ref) else combined

        # Update active branch conservatively from tool effects when model succeeded.
        if sensitive_detected:
            self._state.active_branch = "verification_failed"
        elif any(r.tool_name == "reconcile_or_create_complaint" and r.status in {"confirmed", "pending", "failed"} for r in tool_results):
            self._state.active_branch = "complaint_confirmed"
        elif any(r.tool_name == "lookup_policy_guidance" for r in tool_results):
            self._state.active_branch = "out_of_scope_uncertainty"
        elif any(r.tool_name == "lookup_emi_record" and r.status == "ok" for r in tool_results):
            if self._state.active_month == "2026-05" and not self._state.confirmed_actions:
                self._state.consent_status = "pending"
                self._state.active_branch = "consent_needed"
            else:
                self._state.active_branch = "lookup_reconciliation"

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
            prompt_version=self._state.prompt_version,
            active_month=self._state.active_month,
            tool_events=tuple(res.event_record for res in tool_results),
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
                "policy_replaced": policy_replaced,
                "usage": usage_totals,
                "simulated_fixture_run": False,
                "pre_turn_snapshot": pre_turn_snapshot.to_dict(),
                "pre_turn_snapshot_digest": pre_turn_snapshot.digest,
            },
        )
