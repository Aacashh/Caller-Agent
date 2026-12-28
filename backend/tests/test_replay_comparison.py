"""Offline tests for Ticket #9 text-only replay snapshots and side-by-side prompt comparison."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.dialogue.prompts.emi_support import PROMPT_VERSION
from app.adapters.dialogue.state import STATE_SCHEMA_VERSION, DialogueState
from app.config import ProviderAvailability, Settings
from app.fixtures.emi_cases import (
    FIXTURE_ID_DEFAULT,
    FIXTURE_REVISION,
    SYNTHETIC_BORROWER_ALIAS,
    EMIFixtureStore,
)
from app.main import create_app
from app.replay import (
    DEMO_SNAPSHOT_IDS,
    PROMPT_VARIANT_CONCISE_PARAPHRASE,
    PROMPT_VARIANT_PRODUCTION,
    PROMPT_VARIANT_WRONG_MONTH_CONTROL,
    ReplaySnapshotStore,
    compare_prompts_on_snapshot,
    get_prompt_variant,
    list_prompt_variants,
    validate_snapshot_for_replay,
)
from app.replay.snapshot_store import DEMO_SNAPSHOT_EN_ID, DEMO_SNAPSHOT_HI_ID, DEMO_SNAPSHOT_HX_ID

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


def _block_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    real_connect = socket.socket.connect

    def _deny_create(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Unexpected external socket connection during offline replay test!")

    def _deny_external_connect(self: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) and address else address
        # Windows ProactorEventLoop uses an internal loopback socketpair for asyncio self-pipe.
        if host in {"127.0.0.1", "::1"}:
            return real_connect(self, address)
        raise AssertionError(f"Unexpected external socket connect to {address!r}!")

    def _deny_urlopen(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Unexpected HTTP request during offline replay test!")

    monkeypatch.setattr(socket, "create_connection", _deny_create)
    monkeypatch.setattr(socket.socket, "connect", _deny_external_connect)
    monkeypatch.setattr(urllib.request, "urlopen", _deny_urlopen)


def _make_client(
    tmp_path: Path,
    *,
    mistral_key_present: bool = True,
    sarvam_key_present: bool = False,
    seed_defaults: bool = True,
) -> tuple[TestClient, ReplaySnapshotStore]:
    replay_store = ReplaySnapshotStore(tmp_path / "replay.sqlite3", seed_defaults=seed_defaults)
    settings = Settings(
        observability_db_path=None,
        phoenix_export_enabled=False,
        replay_db_path=str(tmp_path / "replay.sqlite3"),
        provider_availability=ProviderAvailability(
            mistral_key_present=mistral_key_present,
            sarvam_key_present=sarvam_key_present,
            external_calls_enabled=sarvam_key_present,
            mistral_authorizes_sarvam=False,
        ),
    )
    app = create_app(settings=settings, replay_store=replay_store)
    return TestClient(app), replay_store


def test_prompt_variants_registry_and_writing_for_agents_contracts() -> None:
    variants = list_prompt_variants()
    ids = {v["prompt_version"] for v in variants}
    assert PROMPT_VARIANT_PRODUCTION == PROMPT_VERSION == "emi-support-v10"
    assert PROMPT_VARIANT_CONCISE_PARAPHRASE in ids
    assert PROMPT_VARIANT_WRONG_MONTH_CONTROL in ids

    prod = get_prompt_variant(PROMPT_VARIANT_PRODUCTION)
    paraphrase = get_prompt_variant(PROMPT_VARIANT_CONCISE_PARAPHRASE)
    wrong_month = get_prompt_variant(PROMPT_VARIANT_WRONG_MONTH_CONTROL)
    assert prod is not None and prod.is_test_variant is False and prod.role == "production"
    assert paraphrase is not None and paraphrase.is_test_variant is True
    assert wrong_month is not None and wrong_month.is_test_variant is True
    assert wrong_month.warning and "2026-06" in wrong_month.warning

    state_summary = {
        "verification_status": "verified",
        "active_month": "2026-06",
        "consent_status": "not_asked",
        "pending_action_id": None,
        "confirmed_actions": [],
        "active_branch": "lookup_reconciliation",
    }
    for spec in (prod, paraphrase, wrong_month):
        rendered = spec.render_system_prompt(state_summary=state_summary)
        assert spec.prompt_version in rendered
        assert "Trigger:" in rendered
        assert "Do:" in rendered
        assert "Done when:" in rendered
        assert "grievanceredressal@velorafinserve.example" in rendered


def test_snapshot_store_scrubs_secrets_rejects_audio_and_persists_deletion(tmp_path: Path) -> None:
    db_file = tmp_path / "snapshots.sqlite3"
    store = ReplaySnapshotStore(db_file, seed_defaults=True)
    listed = store.list()
    assert {s["snapshot_id"] for s in listed} == set(DEMO_SNAPSHOT_IDS)
    assert all(s["contains_audio"] is False for s in listed)

    # Reject raw audio payloads explicitly.
    with pytest.raises(ValueError, match="Audio payloads are prohibited"):
        store.create(
            {
                "label": "bad-audio-snap",
                "caller_turn_text": "My May EMI was debited",
                "audio_base64": "UklGRg==",
            }
        )
    with pytest.raises(ValueError, match="Audio payloads are prohibited"):
        store.create(
            {
                "label": "bad-audio-flag",
                "caller_turn_text": "My May EMI was debited",
                "contains_audio": True,
            }
        )

    # Capture from DialogueState containing synthetic OTPs & secret-like strings.
    state = DialogueState(
        session_id="sess_capture_01",
        model_id="sarvam-105b-conversations",
        fixture=EMIFixtureStore.for_fixture_id(FIXTURE_ID_DEFAULT),
        verification_status="verified",
        verified_alias=SYNTHETIC_BORROWER_ALIAS,
        active_month="2026-06",
        last_language="hi-Latn",
    )
    fake_otp = "482910"
    fake_secret = "sk-replay-secret-1234567890abcdef"
    saved = store.capture_from_state(
        state,
        label=f"Capture OTP {fake_otp}",
        caller_turn_text=f"Mera OTP {fake_otp} hai, Bearer {fake_secret}, May EMI check karo",
        redacted_context={"api_key": fake_secret, "note": f"ओटीपी {fake_otp}"},
    )
    serialized = json.dumps(saved)
    assert fake_otp not in serialized
    assert fake_secret not in serialized
    assert "[REDACTED]" in serialized
    assert saved["schema_version"] == STATE_SCHEMA_VERSION
    assert saved["contains_audio"] is False

    # Verify raw SQLite file bytes contain zero leaked fake OTP or secret strings.
    raw_db_bytes = db_file.read_bytes().decode("latin-1", errors="ignore")
    assert fake_otp not in raw_db_bytes
    assert fake_secret not in raw_db_bytes

    # Deleting a seeded snapshot persists across store reopen.
    assert store.delete(DEMO_SNAPSHOT_EN_ID) is True
    assert store.get(DEMO_SNAPSHOT_EN_ID) is None
    assert store.delete(DEMO_SNAPSHOT_EN_ID) is False
    store.close()

    reopened = ReplaySnapshotStore(db_file, seed_defaults=True)
    reopened_ids = {s["snapshot_id"] for s in reopened.list()}
    assert DEMO_SNAPSHOT_EN_ID not in reopened_ids
    assert saved["snapshot_id"] in reopened_ids

    # Explicit seed restores deleted demo snapshot without removing user snapshots.
    added = reopened.seed_demo_snapshots()
    assert {s["snapshot_id"] for s in added} == {DEMO_SNAPSHOT_EN_ID}
    reopened.close()


@pytest.mark.parametrize(
    "snapshot_id",
    [DEMO_SNAPSHOT_EN_ID, DEMO_SNAPSHOT_HX_ID, DEMO_SNAPSHOT_HI_ID],
)
async def test_paraphrase_passes_behavior_with_wording_only_divergence(
    monkeypatch: pytest.MonkeyPatch,
    snapshot_id: str,
) -> None:
    _block_sockets(monkeypatch)
    store = ReplaySnapshotStore(":memory:", seed_defaults=True)
    snapshot = store.get(snapshot_id)
    assert snapshot is not None

    result = await compare_prompts_on_snapshot(
        snapshot=snapshot,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_CONCISE_PARAPHRASE,
        run_mode="fixture",
    )
    assert result["comparable"] is True
    assert result["run_mode"] == "fixture"
    assert result["uses_test_variant"] is True
    assert result["first_divergence"]["type"] == "wording_only"
    assert result["behavior_match"] is True
    assert result["behavior_passed"] is True
    assert result["wording_differs"] is True
    assert result["run_a"]["final_active_month"] == "2026-05"
    assert result["run_b"]["final_active_month"] == "2026-05"
    assert result["run_a"]["elapsed_ms"] >= 0.0
    assert result["run_b"]["elapsed_ms"] >= 0.0
    assert result["invariants"]["same_pre_turn_digest"] is True
    assert result["invariants"]["same_fixture_clock"] is True
    assert result["invariants"]["same_model_id"] is True
    assert result["invariants"]["same_sampling_settings"] is True
    assert result["invariants"]["original_snapshot_unmutated"] is True
    assert result["invariants"]["original_complaint_count_before"] == 0
    assert result["invariants"]["original_complaint_count_after"] == 0
    store.close()


@pytest.mark.parametrize(
    "snapshot_id",
    [DEMO_SNAPSHOT_EN_ID, DEMO_SNAPSHOT_HX_ID, DEMO_SNAPSHOT_HI_ID],
)
async def test_wrong_month_control_flags_first_tool_call_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    snapshot_id: str,
) -> None:
    _block_sockets(monkeypatch)
    store = ReplaySnapshotStore(":memory:", seed_defaults=True)
    snapshot = store.get(snapshot_id)
    assert snapshot is not None

    result = await compare_prompts_on_snapshot(
        snapshot=snapshot,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_WRONG_MONTH_CONTROL,
        run_mode="fixture",
    )
    assert result["first_divergence"]["type"] == "tool_args_mismatch"
    assert result["first_divergence"]["index"] == 0
    assert result["first_divergence"]["tool_name"] == "lookup_emi_record"
    assert result["first_divergence"]["diff_keys"] == ["month"]
    assert result["run_a"]["tool_calls"][0]["arguments"]["month"] == "2026-05"
    assert result["run_b"]["tool_calls"][0]["arguments"]["month"] == "2026-06"
    assert result["run_a"]["expected_action_check"]["passed"] is True
    assert result["run_b"]["expected_action_check"]["passed"] is False
    assert result["behavior_match"] is False
    assert result["behavior_passed"] is False
    assert result["wording_differs"] is True
    store.close()


async def test_reversing_run_order_and_complaint_isolation_preserve_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _block_sockets(monkeypatch)
    store = ReplaySnapshotStore(":memory:", seed_defaults=True)

    # 1. Wrong-month control: (A, B) vs (B, A) order invariance.
    may_snap = store.get(DEMO_SNAPSHOT_EN_ID)
    assert may_snap is not None
    res_ab = await compare_prompts_on_snapshot(
        snapshot=may_snap,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_WRONG_MONTH_CONTROL,
        run_mode="fixture",
        execution_order="a_then_b",
    )
    res_ba = await compare_prompts_on_snapshot(
        snapshot=may_snap,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_WRONG_MONTH_CONTROL,
        run_mode="fixture",
        execution_order="b_then_a",
    )
    assert res_ab["run_a"]["tool_calls"] == res_ba["run_a"]["tool_calls"]
    assert res_ab["run_b"]["tool_calls"] == res_ba["run_b"]["tool_calls"]
    assert res_ab["run_a"]["reply_text"] == res_ba["run_a"]["reply_text"]
    assert res_ab["run_b"]["reply_text"] == res_ba["run_b"]["reply_text"]
    assert res_ab["first_divergence"] == res_ba["first_divergence"]

    # 2. Complaint write isolation: both runs independently write 1 complaint; original stays 0.
    state = DialogueState(
        session_id="sess_consent_iso",
        model_id="sarvam-105b-conversations",
        fixture=EMIFixtureStore.for_fixture_id(FIXTURE_ID_DEFAULT),
        verification_status="verified",
        verified_alias=SYNTHETIC_BORROWER_ALIAS,
        active_month="2026-05",
        consent_status="pending",
        active_branch="consent_needed",
        last_language="en-IN",
    )
    consent_snap = store.capture_from_state(
        state,
        label="Pre-consent complaint isolation",
        caller_turn_text="Yes, please file the simulated complaint.",
        expected_action={"tool_name": "reconcile_or_create_complaint", "max_new_complaints": 1},
    )
    iso_ab = await compare_prompts_on_snapshot(
        snapshot=consent_snap,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_CONCISE_PARAPHRASE,
        run_mode="fixture",
        execution_order="a_then_b",
    )
    iso_ba = await compare_prompts_on_snapshot(
        snapshot=consent_snap,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_CONCISE_PARAPHRASE,
        run_mode="fixture",
        execution_order="b_then_a",
    )
    for res in (iso_ab, iso_ba):
        assert res["run_a"]["final_complaint_count"] == 1
        assert res["run_b"]["final_complaint_count"] == 1
        assert res["run_a"]["confirmed_demo_reference"] == "DEMO-EMI-202605-001"
        assert res["run_b"]["confirmed_demo_reference"] == "DEMO-EMI-202605-001"
        assert res["invariants"]["original_complaint_count_before"] == 0
        assert res["invariants"]["original_complaint_count_after"] == 0
        assert res["invariants"]["original_snapshot_unmutated"] is True
        assert res["behavior_match"] is True
        assert res["behavior_passed"] is True
        assert res["wording_differs"] is True
    assert len(consent_snap["fixture_snapshot"]["complaints"]) == 0
    store.close()


async def test_identical_prompts_report_no_divergence(monkeypatch: pytest.MonkeyPatch) -> None:
    _block_sockets(monkeypatch)
    store = ReplaySnapshotStore(":memory:", seed_defaults=True)
    snap = store.get(DEMO_SNAPSHOT_EN_ID)
    assert snap is not None
    res = await compare_prompts_on_snapshot(
        snapshot=snap,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_PRODUCTION,
        run_mode="fixture",
    )
    assert res["first_divergence"]["type"] == "none"
    assert res["first_divergence"]["index"] is None
    assert res["behavior_match"] is True
    assert res["behavior_passed"] is True
    assert res["wording_differs"] is False
    store.close()


async def test_live_replay_uses_variant_prompts_with_constant_sampling_and_redacts_key() -> None:
    store = ReplaySnapshotStore(":memory:", seed_defaults=True)
    snap = store.get(DEMO_SNAPSHOT_EN_ID)
    assert snap is not None
    captured_payloads: list[dict[str, Any]] = []
    fake_api_key = "sarvam-test-key-0000111122223333"

    async def fake_http_post(
        _url: str,
        _headers: dict[str, str],
        payload: dict[str, Any],
        _timeout: float,
    ) -> dict[str, Any]:
        captured_payloads.append(payload)
        system_msg = payload["messages"][0]["content"]
        # First round asks to look up May for prod and June for wrong-month control.
        has_tool_msg = any(m.get("role") == "tool" for m in payload["messages"])
        if not has_tool_msg:
            month = "2026-06" if PROMPT_VARIANT_WRONG_MONTH_CONTROL in system_msg else "2026-05"
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "lookup_emi_record",
                                        "arguments": json.dumps({"month": month}),
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            }
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Simulated check complete; please wait for reconciliation.",
                    }
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 15, "total_tokens": 135},
        }

    res = await compare_prompts_on_snapshot(
        snapshot=snap,
        prompt_a=PROMPT_VARIANT_PRODUCTION,
        prompt_b=PROMPT_VARIANT_WRONG_MONTH_CONTROL,
        run_mode="live",
        sarvam_api_key=fake_api_key,
        sarvam_http_post=fake_http_post,
    )
    assert res["run_mode"] == "live"
    assert res["first_divergence"]["type"] == "tool_args_mismatch"
    assert res["first_divergence"]["index"] == 0
    assert res["behavior_passed"] is False
    assert fake_api_key not in json.dumps(res)
    assert len(captured_payloads) == 4
    # Constant model & sampling across both runs; only system prompt differs.
    assert {p["model"] for p in captured_payloads} == {snap["model_id"]}
    assert {p["temperature"] for p in captured_payloads} == {snap["sampling_settings"]["temperature"]}
    assert {p["max_tokens"] for p in captured_payloads} == {snap["sampling_settings"]["max_tokens"]}
    assert PROMPT_VARIANT_PRODUCTION in captured_payloads[0]["messages"][0]["content"]
    assert PROMPT_VARIANT_WRONG_MONTH_CONTROL in captured_payloads[2]["messages"][0]["content"]
    store.close()


def test_replay_api_endpoints_and_a13_rejection_and_live_blocker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _block_sockets(monkeypatch)
    monkeypatch.setenv("CALLER_AGENT_DISABLE_DOTENV", "1")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("MISTRAL_KEY", "mistral-not-for-sarvam-placeholder")

    client, store = _make_client(tmp_path, mistral_key_present=True, sarvam_key_present=False)

    # 1. GET /api/replay/prompts clearly distinguishes production, test variants, and blocked live.
    prompts_resp = client.get("/api/replay/prompts", headers={"Origin": ALLOWED_ORIGIN})
    assert prompts_resp.status_code == 200
    prompts_data = prompts_resp.json()
    assert prompts_data["audio_supported"] is False
    assert prompts_data["mistral_key_present"] is True
    assert prompts_data["sarvam_key_present"] is False
    assert prompts_data["mistral_authorizes_sarvam"] is False
    live_mode = next(m for m in prompts_data["run_modes"] if m["id"] == "live")
    assert live_mode["ready"] is False
    assert "MISTRAL_KEY" in live_mode["blocker"]

    # 2. Live compare explicitly blocked with 503 when SARVAM_API_KEY is missing.
    blocked_resp = client.post(
        "/api/replay/compare",
        headers={"Origin": ALLOWED_ORIGIN},
        json={
            "snapshot_id": DEMO_SNAPSHOT_EN_ID,
            "prompt_a": PROMPT_VARIANT_PRODUCTION,
            "prompt_b": PROMPT_VARIANT_CONCISE_PARAPHRASE,
            "run_mode": "live",
        },
    )
    assert blocked_resp.status_code == 503
    blocked_data = blocked_resp.json()
    assert blocked_data["status"] == "blocked"
    assert blocked_data["code"] == "missing_sarvam_api_key"
    assert blocked_data["mistral_authorizes_sarvam"] is False
    assert "mistral-not-for-sarvam-placeholder" not in blocked_resp.text

    # 3. Fixture compare succeeds with reproducible output.
    cmp_resp = client.post(
        "/api/replay/compare",
        headers={"Origin": ALLOWED_ORIGIN},
        json={
            "snapshot_id": DEMO_SNAPSHOT_EN_ID,
            "prompt_a": PROMPT_VARIANT_PRODUCTION,
            "prompt_b": PROMPT_VARIANT_WRONG_MONTH_CONTROL,
            "run_mode": "fixture",
        },
    )
    assert cmp_resp.status_code == 200
    cmp_data = cmp_resp.json()
    assert cmp_data["first_divergence"]["type"] == "tool_args_mismatch"
    assert cmp_data["behavior_passed"] is False

    # 4. A13 incompatible schema / missing context / bad revision rejected with 422.
    bad_snap = store.get(DEMO_SNAPSHOT_EN_ID)
    assert bad_snap is not None
    incompatible = dict(bad_snap)
    incompatible["schema_version"] = "dialogue-state-v0"
    incompatible["fixture_revision"] = "1999-01-01.r0"
    del incompatible["caller_turn_text"]
    assert validate_snapshot_for_replay(incompatible)

    inc_resp = client.post(
        "/api/replay/compare",
        headers={"Origin": ALLOWED_ORIGIN},
        json={
            "snapshot": incompatible,
            "prompt_a": PROMPT_VARIANT_PRODUCTION,
            "prompt_b": PROMPT_VARIANT_CONCISE_PARAPHRASE,
            "run_mode": "fixture",
        },
    )
    assert inc_resp.status_code == 422
    inc_data = inc_resp.json()
    assert inc_data["comparable"] is False
    assert inc_data["status"] == "non_comparable"
    assert inc_data["code"] == "incompatible_snapshot"
    reason_codes = {r["code"] for r in inc_data["reasons"]}
    assert "incompatible_schema_version" in reason_codes
    assert "unrecognized_fixture_revision" in reason_codes
    assert "missing_required_context" in reason_codes

    # 5. Create snapshot with fake OTP -> scrubbed; delete removes from list & blocks compare.
    create_resp = client.post(
        "/api/replay/snapshots",
        headers={"Origin": ALLOWED_ORIGIN},
        json={
            "label": "Custom test snapshot",
            "caller_turn_text": "My OTP is 987654, check May EMI please.",
            "caller_language": "en-IN",
            "verification_status": "verified",
            "active_month": "2026-06",
            "fixture_id": FIXTURE_ID_DEFAULT,
            "fixture_revision": FIXTURE_REVISION,
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert "987654" not in json.dumps(created)
    assert "[REDACTED]" in created["caller_turn_text"]

    del_resp = client.delete(
        f"/api/replay/snapshots/{created['snapshot_id']}",
        headers={"Origin": ALLOWED_ORIGIN},
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True

    list_ids = {s["snapshot_id"] for s in client.get("/api/replay/snapshots").json()["snapshots"]}
    assert created["snapshot_id"] not in list_ids

    missing_cmp = client.post(
        "/api/replay/compare",
        headers={"Origin": ALLOWED_ORIGIN},
        json={
            "snapshot_id": created["snapshot_id"],
            "prompt_a": PROMPT_VARIANT_PRODUCTION,
            "prompt_b": PROMPT_VARIANT_CONCISE_PARAPHRASE,
            "run_mode": "fixture",
        },
    )
    assert missing_cmp.status_code == 404

    store.close()
