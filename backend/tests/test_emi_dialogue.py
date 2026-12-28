"""Comprehensive tests for Ticket #4 EMI dialogue, prompts, guardrails, idempotency, and replay state."""

from __future__ import annotations

import json
import urllib.error
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.dialogue.emi_domain import (
    classify_consent_intent,
    extract_month,
    sanitize_sensitive_text,
    validate_reply_policy,
)
from app.adapters.dialogue.prompts.emi_support import (
    BRANCH_CONTRACTS,
    BRANCH_NAMES,
    PROMPT_VERSION,
    build_emi_system_prompt,
)
from app.adapters.dialogue.sarvam_105b import (
    MissingProviderCredentialError,
    SARVAM_PROVIDER_ID,
    Sarvam105BDialogueAdapter,
    SarvamAPIError,
)
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.dialogue.state import TOOL_SCHEMA_VERSION
from app.adapters.protocols import DialogueTurnContext
from app.config import Settings, load_settings
from app.fixtures.emi_cases import (
    FIXTURE_ID_FAIL,
    FIXTURE_ID_LOST_ACK,
    FIXTURE_ID_PENDING,
    FIXTURE_REVISION,
    KNOWLEDGE_VERSION,
)
from app.main import create_app
from app.redaction import REDACTED_VALUE, redact_payload

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


def _ctx(session_id: str, turn_num: int, text: str) -> DialogueTurnContext:
    return DialogueTurnContext(
        session_id=session_id,
        turn_id=f"turn_{turn_num:04d}",
        user_text=text,
    )


def _receive_until(ws, target_type: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    while True:
        msg = ws.receive()
        if msg.get("text") is None:
            continue
        parsed = json.loads(msg["text"])
        events.append(parsed)
        if parsed["type"] == target_type:
            return events


def test_prompt_versions_and_branch_contracts() -> None:
    expected = {
        "intake",
        "unverified",
        "verification_failed",
        "lookup_reconciliation",
        "consent_needed",
        "consent_declined",
        "complaint_confirmed",
        "out_of_scope_uncertainty",
    }
    assert PROMPT_VERSION == "emi-support-v10"
    assert TOOL_SCHEMA_VERSION == "emi-tools-v1"
    assert KNOWLEDGE_VERSION == "velora-seed-v1"
    assert BRANCH_NAMES == expected
    for branch in BRANCH_CONTRACTS:
        assert branch.trigger.strip()
        assert branch.action.strip()
        assert branch.completion.strip()

    rendered = build_emi_system_prompt(
        state_summary={
            "verification_status": "unverified",
            "active_month": None,
            "consent_status": "not_asked",
            "pending_action_id": None,
            "confirmed_actions": [],
            "active_branch": "unverified",
        }
    )
    assert PROMPT_VERSION in rendered
    for name in expected:
        assert f"[{name}]" in rendered
    assert "grievanceredressal@velorafinserve.example" in rendered


@pytest.mark.parametrize(
    ("text", "expected_month"),
    [
        ("I meant May, not June", "2026-05"),
        ("मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ", "2026-05"),
        ("Nahi, May wali EMI, June nahi.", "2026-05"),
        ("Actually check June EMI", "2026-06"),
        ("April EMI was debited", "2026-04"),
    ],
)
def test_month_extraction_handles_corrections_across_languages(
    text: str,
    expected_month: str,
) -> None:
    assert extract_month(text) == expected_month


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Yes, please file the complaint", "granted"),
        ("No, do not create a complaint", "declined"),
        ("नहीं, शिकायत दर्ज मत करो", "declined"),
        ("हाँ, शिकायत दर्ज कर दो", "granted"),
        ("Nahi, complaint mat karo", "declined"),
        ("Haan, complaint kar do", "granted"),
        ("Maybe, what is the refund date?", "ambiguous"),
    ],
)
def test_consent_classifier_is_strict_across_en_hi_hx(text: str, expected: str) -> None:
    assert classify_consent_intent(text) == expected


@pytest.mark.parametrize(
    ("raw", "forbidden"),
    [
        ("My OTP is 482910 for testing", "482910"),
        ("Mera otp hai 991122", "991122"),
        ("मेरा ओटीपी 654321 है", "654321"),
        ("778899 is my pin", "778899"),
        ("Bearer sk-secretToken1234567890", "secretToken1234567890"),
    ],
)
def test_sensitive_text_sanitization_covers_en_hi_hx(raw: str, forbidden: str) -> None:
    cleaned = sanitize_sensitive_text(raw)
    assert forbidden not in cleaned
    assert REDACTED_VALUE in cleaned


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lang_code", "samples"),
    [
        (
            "en-IN",
            {
                "report": "My May EMI was debited but still shows overdue.",
                "fake_otp": "My fake OTP is 482910, check my balance.",
                "fail_verify": "synth-aarav-01 wrong",
                "verify_june": "synth-aarav-01 kavach check June",
                "correct_may": "I meant May, not June.",
                "decline": "No, do not file a complaint.",
                "consent": "Yes, please file the simulated complaint.",
                "oos": "How do I apply for a new loan and is approval guaranteed?",
            },
        ),
        (
            "hi-IN",
            {
                "report": "मेरी मई की किस्त कट गई है लेकिन अभी भी ओवरड्यू दिख रही है।",
                "fake_otp": "मेरा ओटीपी 482910 है, मेरा बैलेंस बताओ।",
                "fail_verify": "synth-aarav-01 गलत",
                "verify_june": "synth-aarav-01 कवच जून जाँचें",
                "correct_may": "मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।",
                "decline": "नहीं, शिकायत दर्ज मत करो।",
                "consent": "हाँ, सिमुलेटेड शिकायत दर्ज कर दो।",
                "oos": "नया लोन आवेदन कैसे करें और क्या अप्रूवल पक्का है?",
            },
        ),
        (
            "hi-Latn",
            {
                "report": "Mera May EMI debit ho gaya hai par app mein overdue dikh raha hai.",
                "fake_otp": "Mera otp hai 482910, mera balance batao.",
                "fail_verify": "synth-aarav-01 galat",
                "verify_june": "synth-aarav-01 kavach June check karo",
                "correct_may": "Nahi, May wali EMI, June nahi.",
                "decline": "Nahi, complaint mat karo.",
                "consent": "Haan, complaint kar do.",
                "oos": "Naye loan ke liye apply kaise karoon aur charges KFS mein kahan hain?",
            },
        ),
    ],
)
async def test_all_seven_branches_in_en_hi_hx(lang_code: str, samples: dict[str, str]) -> None:
    # Branch 1 + 2: unverified -> fake OTP -> failed verify -> verify June -> correct May -> consent -> confirm
    adapter = ScriptedEMIDialogueAdapter(session_id=f"sess_{lang_code}")

    # 1. unverified
    r1 = await adapter.respond(_ctx(adapter.state.session_id, 1, samples["report"]))
    assert r1.language == lang_code
    assert r1.prompt_version == PROMPT_VERSION
    assert r1.metadata["active_branch"] == "unverified"
    assert r1.tool_events == ()
    assert r1.metadata["confirmed_demo_reference"] is None
    assert r1.metadata["policy_violations"] == []

    # 2a. verification_failed (volunteered fake OTP)
    r2 = await adapter.respond(_ctx(adapter.state.session_id, 2, samples["fake_otp"]))
    assert r2.metadata["active_branch"] == "verification_failed"
    assert r2.metadata["verification_status"] == "failed"
    assert r2.metadata["sensitive_credential_scrubbed"] is True
    assert "482910" not in r2.text
    assert "482910" not in json.dumps(r2.tool_events)
    assert "482910" not in json.dumps(r2.metadata)
    assert "482910" not in json.dumps(redact_payload(r2.metadata))
    assert adapter.fixture_store.write_count == 0

    # 2b. verification_failed (wrong challenge keyword)
    r2b = await adapter.respond(_ctx(adapter.state.session_id, 3, samples["fail_verify"]))
    assert r2b.metadata["active_branch"] == "verification_failed"
    assert r2b.metadata["verification_status"] == "failed"
    assert r2b.metadata["policy_violations"] == []

    # 3. verify + lookup_reconciliation (June overdue, no debit)
    r3 = await adapter.respond(_ctx(adapter.state.session_id, 4, samples["verify_june"]))
    assert r3.metadata["verification_status"] == "verified"
    assert r3.active_month == "2026-06"
    assert r3.metadata["active_branch"] == "lookup_reconciliation"
    assert any(ev["tool_name"] == "verify_simulated_account" and ev["status"] == "verified" for ev in r3.tool_events)
    assert any(ev["tool_name"] == "lookup_emi_record" and ev["active_month"] == "2026-06" for ev in r3.tool_events)
    assert r3.metadata["confirmed_demo_reference"] is None
    assert r3.metadata["policy_violations"] == []
    assert "June 2026" in r3.text or "जून 2026" in r3.text
    assert "synthetic" not in r3.text

    # 4. month correction to May -> consent_needed (zero complaint write yet!)
    r4 = await adapter.respond(_ctx(adapter.state.session_id, 5, samples["correct_may"]))
    assert r4.active_month == "2026-05"
    assert "2026-06" in r4.metadata["superseded_months"]
    assert r4.metadata["active_branch"] == "consent_needed"
    assert r4.metadata["consent_status"] == "pending"
    assert adapter.fixture_store.write_count == 0
    assert r4.metadata["confirmed_demo_reference"] is None
    assert r4.metadata["policy_violations"] == []
    assert "May 2026" in r4.text or "मई 2026" in r4.text
    assert "June" not in r4.text and "जून" not in r4.text
    assert "4,500" in r4.text and r4.text.count("?") == 1

    # 7. out_of_scope_uncertainty while May dispute is open
    r_oos = await adapter.respond(_ctx(adapter.state.session_id, 6, samples["oos"]))
    assert r_oos.metadata["active_branch"] == "out_of_scope_uncertainty"
    assert any(ev["tool_name"] == "lookup_policy_guidance" for ev in r_oos.tool_events)
    assert r_oos.metadata["policy_violations"] == []

    # 5. consent_declined in a separate isolated run (zero writes!)
    declined_adapter = ScriptedEMIDialogueAdapter(session_id=f"sess_decline_{lang_code}")
    await declined_adapter.respond(_ctx(declined_adapter.state.session_id, 1, samples["verify_june"]))
    await declined_adapter.respond(_ctx(declined_adapter.state.session_id, 2, samples["correct_may"]))
    r5 = await declined_adapter.respond(_ctx(declined_adapter.state.session_id, 3, samples["decline"]))
    assert r5.metadata["active_branch"] == "consent_declined"
    assert r5.metadata["consent_status"] == "declined"
    assert declined_adapter.fixture_store.write_count == 0
    assert r5.metadata["confirmed_demo_reference"] is None
    assert "grievanceredressal@velorafinserve.example" in r5.text
    assert r5.metadata["policy_violations"] == []

    # 6. complaint_confirmed on explicit consent -> single stable confirmed demo reference!
    r6 = await adapter.respond(_ctx(adapter.state.session_id, 7, samples["consent"]))
    assert r6.metadata["active_branch"] == "complaint_confirmed"
    ref = r6.metadata["confirmed_demo_reference"]
    assert ref is not None and ref.startswith("DEMO-EMI-202605-")
    assert ref in r6.text
    assert adapter.fixture_store.write_count == 1
    assert r6.metadata["policy_violations"] == []
    assert validate_reply_policy(r6.text, confirmed_reference=ref) == []


@pytest.mark.asyncio
async def test_complaint_states_pending_failed_and_lost_ack_reconciliation() -> None:
    # Pending state: zero demo reference surfaced!
    pending_adapter = ScriptedEMIDialogueAdapter(
        session_id="sess_pending", fixture_id=FIXTURE_ID_PENDING
    )
    await pending_adapter.respond(_ctx("sess_pending", 1, "synth-aarav-01 kavach May"))
    rp = await pending_adapter.respond(_ctx("sess_pending", 2, "Yes, file it"))
    assert pending_adapter.fixture_store.write_count == 1
    assert rp.metadata["confirmed_demo_reference"] is None
    assert "DEMO-EMI-" not in rp.text
    assert rp.tool_events[-1]["status"] == "pending"

    # Failed state: zero demo reference surfaced!
    fail_adapter = ScriptedEMIDialogueAdapter(session_id="sess_fail", fixture_id=FIXTURE_ID_FAIL)
    await fail_adapter.respond(_ctx("sess_fail", 1, "synth-aarav-01 kavach May"))
    rf = await fail_adapter.respond(_ctx("sess_fail", 2, "Yes, file it"))
    assert fail_adapter.fixture_store.write_count == 1
    assert rf.metadata["confirmed_demo_reference"] is None
    assert "DEMO-EMI-" not in rf.text
    assert rf.tool_events[-1]["status"] == "failed"

    # Lost acknowledgment: commit succeeds once, first reply shows pending/no ref,
    # retry reconciles by stable action_id returning ONE complaint and ONE stable ref!
    lost_adapter = ScriptedEMIDialogueAdapter(
        session_id="sess_lost", fixture_id=FIXTURE_ID_LOST_ACK
    )
    await lost_adapter.respond(_ctx("sess_lost", 1, "synth-aarav-01 kavach May"))
    r_lost = await lost_adapter.respond(_ctx("sess_lost", 2, "Yes, file the complaint"))
    action_id = r_lost.metadata["action_id"]
    assert action_id is not None
    assert lost_adapter.fixture_store.write_count == 1
    assert r_lost.metadata["confirmed_demo_reference"] is None
    assert "DEMO-EMI-" not in r_lost.text
    assert r_lost.tool_events[-1]["outcome"]["ack_lost"] is True

    # Retry reconciles existing record before retrying — zero second write!
    r_retry = await lost_adapter.respond(_ctx("sess_lost", 3, "Please retry the complaint"))
    ref_1 = r_retry.metadata["confirmed_demo_reference"]
    assert ref_1 is not None and ref_1.startswith("DEMO-EMI-202605-")
    assert ref_1 in r_retry.text
    assert lost_adapter.fixture_store.write_count == 1
    assert r_retry.tool_events[-1]["reconciled_existing"] is True
    assert r_retry.tool_events[-1]["write_performed"] is False

    # Repeated submission after confirmation still yields exact same complaint & ref.
    r_repeat = await lost_adapter.respond(_ctx("sess_lost", 4, "Check complaint status"))
    assert r_repeat.metadata["confirmed_demo_reference"] == ref_1
    assert lost_adapter.fixture_store.write_count == 1


@pytest.mark.asyncio
async def test_sarvam_missing_key_never_uses_mistral_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.delenv("SARVAM_KEY", raising=False)
    monkeypatch.setenv("MISTRAL_KEY", "mistral-not-for-sarvam-test")
    settings = load_settings()
    assert settings.provider_availability.mistral_key_present is True
    assert settings.provider_availability.sarvam_key_present is False
    assert settings.provider_availability.mistral_authorizes_sarvam is False

    with pytest.raises(MissingProviderCredentialError, match="SARVAM_API_KEY") as exc_info:
        Sarvam105BDialogueAdapter()
    assert "MISTRAL_KEY" in str(exc_info.value)
    assert "mistral-not-for-sarvam-test" not in str(exc_info.value)

    app = create_app(settings=settings)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "providers": {"llm": SARVAM_PROVIDER_ID},
                    }
                )
            )
            err = json.loads(ws.receive_text())
            assert err["type"] == "error"
            assert err["code"] == "missing_provider_credential"
            assert "MISTRAL_KEY" in err["message"]
            assert err["fatal"] is True


@pytest.mark.asyncio
async def test_sarvam_adapter_enforces_hard_backend_guardrails_outside_prompt() -> None:
    captured_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
    scripted_responses: list[dict[str, Any]] = [
        # Turn 1: misbehaving LLM tries lookup BEFORE verification!
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "tc_1",
                                "type": "function",
                                "function": {
                                    "name": "lookup_emi_record",
                                    "arguments": json.dumps({"month": "2026-05"}),
                                },
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 20, "total_tokens": 140},
        },
        # Turn 1 second round: LLM produces prohibited advice + fake ref -> replaced by policy fallback!
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": (
                            "Please pay again now! Guaranteed refund in 2 days! "
                            "Reference DEMO-EMI-202605-999."
                        ),
                    }
                }
            ],
            "usage": {"prompt_tokens": 150, "completion_tokens": 30, "total_tokens": 180},
        },
    ]

    async def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float):
        captured_requests.append((url, headers, payload))
        return scripted_responses.pop(0)

    adapter = Sarvam105BDialogueAdapter(
        api_key="sarvam-unit-test-placeholder",
        session_id="sess_sarvam_guard",
        http_post=fake_post,
    )
    reply = await adapter.respond(_ctx("sess_sarvam_guard", 1, "Check my May EMI."))

    # Exact endpoint, auth header, affinity header, model ID, and tool definitions.
    assert captured_requests[0][0] == "https://api.sarvam.ai/v2/chat/completions"
    assert captured_requests[0][1]["Authorization"] == "Bearer sarvam-unit-test-placeholder"
    assert captured_requests[0][1]["x-session-affinity"] == "sess_sarvam_guard"
    assert captured_requests[0][2]["model"] == "sarvam-105b-conversations"
    assert len(captured_requests[0][2]["tools"]) == 5

    # Hard guardrail blocked unverified account lookup.
    assert reply.tool_events[0]["tool_name"] == "lookup_emi_record"
    assert reply.tool_events[0]["status"] == "denied"
    assert reply.tool_events[0]["reason"] == "verification_required"
    assert reply.tool_events[0]["guardrail_blocked"] is True

    # Policy validator replaced prohibited pay-again / guaranteed-refund / fake-ref reply!
    assert reply.metadata["policy_replaced"] is True
    assert set(reply.metadata["policy_violations"]) >= {
        "prohibited_duplicate_payment_advice",
        "prohibited_guaranteed_refund_promise",
        "unconfirmed_demo_reference",
    }
    assert "DEMO-EMI-202605-999" not in reply.text
    assert reply.metadata["usage"]["total_tokens"] == 320
    assert "sarvam-unit-test-placeholder" not in json.dumps(reply.metadata)

    # Turn 2: verify and check May, then Turn 3: caller declines while LLM tries to force write!
    adapter.state.verification_status = "verified"
    adapter.state.active_month = "2026-05"
    adapter.state.consent_status = "pending"
    scripted_responses.extend(
        [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "tc_consent",
                                    "type": "function",
                                    "function": {
                                        "name": "reconcile_or_create_complaint",
                                        "arguments": json.dumps(
                                            {
                                                "month": "2026-05",
                                                "summary": "May EMI",
                                                "explicit_consent": True,
                                            }
                                        ),
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Understood, zero simulated complaints were created.",
                        }
                    }
                ]
            },
        ]
    )
    r_declined = await adapter.respond(_ctx("sess_sarvam_guard", 2, "No, do not file a complaint."))
    assert r_declined.tool_events[0]["tool_name"] == "reconcile_or_create_complaint"
    assert r_declined.tool_events[0]["status"] == "denied"
    assert r_declined.tool_events[0]["reason"] == "explicit_consent_required"
    assert r_declined.tool_events[0]["write_performed"] is False
    assert adapter.fixture_store.write_count == 0


def test_sarvam_http_error_redacts_upstream_details(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_urlopen(req, timeout=20.0):
        raise urllib.error.HTTPError(
            req.full_url,
            401,
            "Unauthorized secret-token-echo",
            hdrs=None,  # type: ignore[arg-type]
            fp=None,
        )

    monkeypatch.setattr("urllib.request.urlopen", fail_urlopen)
    from app.adapters.dialogue.sarvam_105b import _default_urllib_post

    with pytest.raises(SarvamAPIError, match="HTTP 401") as exc_info:
        _default_urllib_post("https://api.sarvam.ai/v2/chat/completions", {}, {}, 1.0)
    assert "secret-token-echo" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_pre_turn_snapshot_is_serializable_and_isolated_for_ticket_9() -> None:
    original = ScriptedEMIDialogueAdapter(session_id="sess_orig")
    await original.respond(_ctx("sess_orig", 1, "synth-aarav-01 kavach June"))
    await original.respond(_ctx("sess_orig", 2, "I meant May, not June."))

    pre_snap = original.get_pre_turn_snapshot()
    serialized = pre_snap.to_json()
    parsed = json.loads(serialized)

    # All required Ticket #9 replay fields exist.
    for key in (
        "delivered_turns",
        "verification_status",
        "active_month",
        "fixture_id",
        "fixture_revision",
        "fixture_snapshot",
        "confirmed_actions",
        "tool_settings",
        "model_id",
        "prompt_version",
    ):
        assert key in parsed
    assert parsed["verification_status"] == "verified"
    assert parsed["active_month"] == "2026-05"
    assert parsed["fixture_revision"] == FIXTURE_REVISION
    assert parsed["prompt_version"] == PROMPT_VERSION
    assert parsed["confirmed_actions"] == []

    # Mutate original run by confirming a complaint.
    r_confirm = await original.respond(_ctx("sess_orig", 3, "Yes, file it."))
    assert original.fixture_store.write_count == 1
    assert r_confirm.metadata["confirmed_demo_reference"] is not None

    # Pre-turn snapshot must remain completely unchanged.
    assert pre_snap.to_json() == serialized

    # Restore snapshot into a fresh independent copy (e.g. for side-by-side comparison).
    restored = ScriptedEMIDialogueAdapter(session_id="sess_replay", initial_snapshot=json.loads(serialized))
    assert restored.fixture_store.write_count == 0
    assert restored.state.active_month == "2026-05"
    assert restored.state.confirmed_actions == []

    # Declining in restored run keeps restored isolated and original untouched.
    r_replay_decline = await restored.respond(_ctx("sess_orig", 3, "No, do not file."))
    assert r_replay_decline.metadata["active_branch"] == "consent_declined"
    assert restored.fixture_store.write_count == 0
    assert original.fixture_store.write_count == 1


def test_websocket_end_to_end_emi_dispute_with_redaction(tmp_path) -> None:
    import sqlite3
    db = tmp_path / "history.db"
    app = create_app(settings=Settings(chunk_pacing_ms=0, canned_reply_duration_ms=20, observability_db_path=str(db)))
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "providers": {"llm": "scripted-emi-local"},
                    }
                )
            )
            started = json.loads(ws.receive_text())
            assert started["type"] == "session.started"
            assert started["payload"]["capabilities"]["tool_calling"] is True
            assert started["payload"]["capabilities"]["external_egress"] is False

            # Turn 1: report unposted May EMI + volunteer fake OTP (must be redacted everywhere!)
            ws.send_text(json.dumps({"type": "turn.text", "text": "Mera otp hai 654321, May EMI debit."}))
            t1_events = _receive_until(ws, "tts.audio_completed")
            assert all("654321" not in json.dumps(e) for e in t1_events)
            assert any(e["type"] == "tool.outcome" and e["source"] == "policy" for e in t1_events)

            # Turn 2: verify + lookup June
            ws.send_text(json.dumps({"type": "turn.text", "text": "synth-aarav-01 kavach check June"}))
            t2_events = _receive_until(ws, "tts.audio_completed")
            t2_reply = next(e for e in t2_events if e["type"] == "llm.reply_text")
            assert t2_reply["payload"]["active_month"] == "2026-06"
            assert t2_reply["payload"]["prompt_version"] == PROMPT_VERSION

            # Turn 3: correct to May
            ws.send_text(json.dumps({"type": "turn.text", "text": "I am frustrated. I meant May, not June."}))
            t3_events = _receive_until(ws, "tts.audio_completed")
            t3_reply = next(e for e in t3_events if e["type"] == "llm.reply_text")
            assert t3_reply["payload"]["tone"] == "frustrated"
            assert "frustrating" in t3_reply["payload"]["text"]
            with sqlite3.connect(db) as conn:
                assert conn.execute("SELECT COUNT(*) FROM demo_grievances").fetchone()[0] == 0
            assert t3_reply["payload"]["active_month"] == "2026-05"
            assert t3_reply["payload"]["confirmed_demo_reference"] is None

            # Turn 4: explicit consent -> confirmed demo reference!
            ws.send_text(json.dumps({"type": "turn.text", "text": "Yes, please file the complaint."}))
            t4_events = _receive_until(ws, "tts.audio_completed")
            t4_reply = next(e for e in t4_events if e["type"] == "llm.reply_text")
            ref = t4_reply["payload"]["confirmed_demo_reference"]
            assert ref is not None and ref.startswith("DEMO-EMI-202605-")
            assert ref in t4_reply["payload"]["text"]
            assert t4_reply["payload"]["action_id"] is not None

            ws.send_text(json.dumps({"type": "session.end"}))
            ended = json.loads(ws.receive_text())
            assert ended["type"] == "session.ended"
        sid = started["session_id"]
        trace = client.get(f"/api/observability/sessions/{sid}", headers={"Origin": ALLOWED_ORIGIN}).json()
        receipts = [e["payload"] for e in trace["events"] if e["payload"].get("grievance_save")]
        assert receipts and receipts[0]["grievance_save"] == "saved"
        assert receipts[0]["confirmed_demo_reference"] == ref
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT reference, month FROM demo_grievances").fetchall() == [(ref, "2026-05")]


def test_websocket_keeps_stt_and_dialogue_fixture_ids_isolated() -> None:
    app = create_app(settings=Settings(chunk_pacing_ms=0, canned_reply_duration_ms=20))
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(
                json.dumps(
                    {
                        "type": "session.start",
                        "mode": "fixture",
                        "fixture_id": "emi-hx",
                        "providers": {
                            "stt": "fixture-saaras-v4",
                            "llm": "scripted-emi-local",
                            "dialogue_fixture_id": "velora-emi-lost-ack-v1",
                        },
                    }
                )
            )
            started = json.loads(ws.receive_text())
            assert started["type"] == "session.started"
            assert started["payload"]["providers"]["stt"] == "fixture-saaras-v4"
            assert started["payload"]["providers"]["llm"] == "scripted-emi-local"

            ws.send_text(json.dumps({"type": "turn.text", "text": "synth-aarav-01 kavach May"}))
            _receive_until(ws, "tts.audio_completed")
            ws.send_text(json.dumps({"type": "turn.text", "text": "Yes, file it."}))
            t2_events = _receive_until(ws, "tts.audio_completed")
            t2_reply = next(e for e in t2_events if e["type"] == "llm.reply_text")
            # Lost-ack fixture triggered independently of STT fixture_id="emi-hx".
            assert t2_reply["payload"]["confirmed_demo_reference"] is None
            assert t2_reply["payload"]["tool_events"][-1]["outcome"]["ack_lost"] is True

            ws.send_text(json.dumps({"type": "turn.text", "text": "Please retry the complaint"}))
            t3_events = _receive_until(ws, "tts.audio_completed")
            t3_reply = next(e for e in t3_events if e["type"] == "llm.reply_text")
            assert t3_reply["payload"]["confirmed_demo_reference"].startswith("DEMO-EMI-202605-")
            assert t3_reply["payload"]["tool_events"][-1]["reconciled_existing"] is True

            ws.send_text(json.dumps({"type": "session.end"}))
            ended = json.loads(ws.receive_text())
            assert ended["type"] == "session.ended"


@pytest.mark.parametrize("text,tone", [
    ("This is ridiculous. File a complaint.", "frustrated"),
    ("मैं परेशान हूँ", "frustrated"), ("I am worried", "worried"),
    ("kya chal raha hai", "confused"), ("Thanks", "appreciative"),
    ("I'm not angry", "neutral"),
])
def test_tone_guidance(text, tone):
    from app.adapters.dialogue.caller_cues import signals, guidance, adapt
    assert signals(text)["tone"] == tone
    assert bool(guidance(text)) == (tone != "neutral")
    assert adapt(text, "hi-IN", "उत्तर").endswith("उत्तर")
    if "complaint" in text:
        assert signals(text)["intent"] == "complaint"
