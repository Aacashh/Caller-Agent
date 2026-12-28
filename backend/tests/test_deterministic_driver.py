"""Tests verifying the deterministic call driver makes zero external requests and matches the contract."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from app.clock import ManualClock
from app.fixtures.deterministic_driver import DeterministicCallDriver

EXAMPLE_PATH = Path(__file__).resolve().parent.parent / "app" / "fixtures" / "examples" / "canned_call_sample.json"


@pytest.mark.asyncio
async def test_deterministic_driver_zero_external_requests_and_ordered_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbid_network(*args, **kwargs):
        raise AssertionError(f"Unexpected external network attempt: {args} {kwargs}")

    driver = DeterministicCallDriver(clock=ManualClock(start_monotonic_ms=1000.0))
    # Scope the socket block to driver.run() so Windows asyncio teardown self-pipe stays intact.
    with monkeypatch.context() as mp:
        mp.setattr(socket, "create_connection", forbid_network)
        mp.setattr(socket.socket, "connect", forbid_network)
        result = await driver.run()

    events = result.events
    assert len(events) >= 10
    assert result.total_inbound_samples == 1920  # 120 ms @ 16 kHz
    assert result.total_outbound_samples == 1920
    assert len(result.outbound_frames) == 6  # 6 x 20 ms frames

    # Shared session ID, strictly ordered sequences, non-decreasing monotonic offsets.
    assert {event.session_id for event in events} == {result.session_id}
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    offsets = [event.monotonic_offset_ms for event in events]
    assert offsets == sorted(offsets)

    types = [event.type for event in events]
    assert types[0] == "session.started"
    assert "turn.started" in types
    assert "turn.audio_started" in types
    assert "stt.partial" in types
    assert "turn.ended" in types
    assert "stt.final" in types
    assert "llm.reply_text" in types
    assert "tts.audio_started" in types
    assert "tts.audio_completed" in types
    assert "playback.started" in types
    assert "playback.completed" in types
    assert types[-1] == "session.ended"

    # First rendered sample shares turn_id and session_id with turn start and session end.
    start_evt = events[0]
    turn_evt = next(e for e in events if e.type == "turn.started")
    pb_first = next(e for e in events if e.type == "playback.started")
    end_evt = events[-1]
    assert start_evt.session_id == turn_evt.session_id == pb_first.session_id == end_evt.session_id
    assert pb_first.turn_id == turn_evt.turn_id
    assert pb_first.monotonic_offset_ms > turn_evt.monotonic_offset_ms
    assert end_evt.monotonic_offset_ms >= pb_first.monotonic_offset_ms

    # Ensure no raw audio bytes or secrets leaked into event JSON.
    serialized = json.dumps(result.to_example_dict())
    assert "pcm_bytes" not in serialized
    assert "raw_audio" not in serialized

    # Verify committed passing example matches deterministic output if present.
    if EXAMPLE_PATH.exists():
        saved = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        assert saved == result.to_example_dict()
