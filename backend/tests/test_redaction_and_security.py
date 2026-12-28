"""Security and redaction regression tests for events, payloads, and config."""

from __future__ import annotations

import pytest

from app.clock import ManualClock
from app.contracts.events import SessionStartRequest
from app.observability.event_bus import EventBus
from app.orchestrator.session_manager import CallOrchestrator
from app.redaction import REDACTED_VALUE, redact_payload


def test_redaction_scrubs_secrets_otps_and_binary_bytes() -> None:
    raw = {
        "api_key": "sk-supersecretvalue1234567890",
        "nested": {
            "otp": "482910",
            "note": "Caller shared OTP 991122 and Authorization Bearer abc.def.ghi",
            "account": "My number is 123456789012",
            "raw_audio": b"\x00\x01\x02\x03",
            "blob": b"abcd",
        },
        "safe": "May EMI disputed",
    }
    sanitized = redact_payload(raw)
    assert sanitized["api_key"] == REDACTED_VALUE
    assert sanitized["nested"]["otp"] == REDACTED_VALUE
    assert "991122" not in sanitized["nested"]["note"]
    assert "abc.def.ghi" not in sanitized["nested"]["note"]
    assert "123456789012" not in sanitized["nested"]["account"]
    assert sanitized["nested"]["raw_audio"] == REDACTED_VALUE
    assert sanitized["nested"]["blob"] == "[binary_omitted:4_bytes]"
    assert sanitized["safe"] == "May EMI disputed"
    # Original input must not be mutated.
    assert raw["api_key"] == "sk-supersecretvalue1234567890"


@pytest.mark.asyncio
async def test_orchestrator_redacts_text_turn_and_isolates_failing_event_sink() -> None:
    class FailingSink:
        async def handle_event(self, event) -> None:
            raise RuntimeError("phoenix offline")

    bus = EventBus()
    bus.subscribe(FailingSink())
    orchestrator = CallOrchestrator(clock=ManualClock(), event_bus=bus)
    await orchestrator.start_session(SessionStartRequest(type="session.start"))
    await orchestrator.submit_text_turn(
        text="My fake OTP is 654321 for testing.",
        wait_for_audio=True,
    )
    await orchestrator.end_session()

    text_events = [e for e in bus.history if e.type in {"turn.input_text", "stt.final"}]
    assert text_events
    for event in text_events:
        assert "654321" not in str(event.payload)
        assert REDACTED_VALUE in str(event.payload)
