"""Automated WebSocket round-trip tests covering two consecutive calls without restart."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.clock import ManualClock
from app.config import Settings
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    decode_audio_frame,
    encode_audio_frame,
)
from app.fixtures.deterministic_driver import generate_synthetic_speech_pcm
from app.main import create_app

ALLOWED_ORIGIN = "http://127.0.0.1:5173"


def _receive_until(ws, target_event_type: str):
    events: list[dict] = []
    audio_frames: list[AudioFrame] = []
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            audio_frames.append(decode_audio_frame(msg["bytes"]))
        elif msg.get("text") is not None:
            parsed = json.loads(msg["text"])
            events.append(parsed)
            if parsed["type"] == target_event_type:
                return events, audio_frames


def test_two_consecutive_calls_roundtrip_and_cancellation() -> None:
    clock = ManualClock()
    settings = Settings(chunk_pacing_ms=0, canned_reply_duration_ms=100)
    app = create_app(settings=settings, clock=clock)
    session_ids: list[str] = []

    with TestClient(app) as client:
        for call_index in range(2):
            with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
                ws.send_text(
                    json.dumps(
                        {
                            "type": "session.start",
                            "request_id": f"start_{call_index}",
                            "audio": {
                                "encoding": "pcm_s16le",
                                "channels": 1,
                                "sample_rate_hz": 16000,
                                "frame_ms": 20,
                            },
                        }
                    )
                )
                started = json.loads(ws.receive_text())
                assert started["type"] == "session.started"
                assert started["sequence"] == 1
                assert started["payload"]["audio_transient"] is True
                sid = started["session_id"]
                session_ids.append(sid)

                # Send 3 binary inbound frames (60 ms total at 16 kHz = 960 samples).
                pcm = generate_synthetic_speech_pcm(sample_rate_hz=16000, duration_ms=60)
                for seq in range(1, 4):
                    offset = (seq - 1) * 320
                    chunk = pcm[offset * 2 : (offset + 320) * 2]
                    frame = AudioFrame(
                        direction=AudioDirection.INBOUND,
                        sequence=seq,
                        playback_generation=0,
                        sample_offset=offset,
                        payload=chunk,
                        flags=AudioFrameFlags.SYNTHETIC,
                    )
                    ws.send_bytes(encode_audio_frame(frame))

                # End test turn and collect events + outbound canned audio frames.
                clock.advance_ms(60.0)
                ws.send_text(json.dumps({"type": "turn.end", "request_id": f"end_{call_index}"}))
                events, outbound_frames = _receive_until(ws, "tts.audio_completed")
                event_types = [e["type"] for e in events]
                assert "turn.started" in event_types
                assert "turn.audio_started" in event_types
                assert "turn.ended" in event_types
                assert "stt.final" in event_types
                assert "llm.reply_text" in event_types
                assert "tts.audio_started" in event_types
                assert "tts.audio_completed" in event_types
                assert len(outbound_frames) == 5  # 100 ms / 20 ms per frame
                gen = outbound_frames[0].playback_generation
                assert gen == 1
                assert all(f.direction == AudioDirection.OUTBOUND for f in outbound_frames)
                assert all(f.playback_generation == gen for f in outbound_frames)
                assert [f.sample_offset for f in outbound_frames] == [0, 320, 640, 960, 1280]
                assert outbound_frames[-1].flags & AudioFrameFlags.END_OF_STREAM

                # Acknowledge first rendered sample and completion.
                clock.advance_ms(20.0)
                turn_id = events[0]["turn_id"]
                ws.send_text(
                    json.dumps(
                        {
                            "type": "playback.ack",
                            "turn_id": turn_id,
                            "playback_generation": gen,
                            "rendered_sample_offset": 320,
                            "total_rendered_samples": 320,
                            "first_rendered": True,
                            "is_complete": False,
                            "client_monotonic_ms": clock.monotonic_ms(),
                        }
                    )
                )
                pb_started = json.loads(ws.receive_text())
                assert pb_started["type"] == "playback.started"
                assert pb_started["turn_id"] == turn_id

                # Test cancel advances min_valid_generation so stale acks are dropped.
                ws.send_text(
                    json.dumps(
                        {
                            "type": "playback.cancel",
                            "playback_generation": gen,
                            "reason": "operator_stop",
                        }
                    )
                )
                cancelled = json.loads(ws.receive_text())
                assert cancelled["type"] == "playback.cancelled"
                assert cancelled["payload"]["min_valid_generation"] == gen + 1

                # Stale ack for retired generation produces no event.
                ws.send_text(
                    json.dumps(
                        {
                            "type": "playback.ack",
                            "turn_id": turn_id,
                            "playback_generation": gen,
                            "rendered_sample_offset": 1600,
                            "total_rendered_samples": 1600,
                            "first_rendered": False,
                            "is_complete": True,
                        }
                    )
                )

                # Clock sync verifies control messages remain healthy after cancel.
                ws.send_text(
                    json.dumps(
                        {
                            "type": "clock.sync",
                            "sync_id": f"sync_{call_index}",
                            "client_monotonic_ms": 123.4,
                        }
                    )
                )
                synced = json.loads(ws.receive_text())
                assert synced["type"] == "clock.synced"
                assert synced["payload"]["sync_id"] == f"sync_{call_index}"

                ws.send_text(json.dumps({"type": "session.end", "reason": "hangup"}))
                ended = json.loads(ws.receive_text())
                assert ended["type"] == "session.ended"
                assert ended["session_id"] == sid
                assert ended["payload"]["audio_retained"] is False

                # Ordered strictly increasing sequences per session.
                all_events = [started, *events, pb_started, cancelled, synced, ended]
                seqs = [e["sequence"] for e in all_events]
                assert seqs == list(range(1, len(all_events) + 1))

    assert len(session_ids) == 2
    assert session_ids[0] != session_ids[1]


def test_text_turn_input_over_websocket() -> None:
    app = create_app(settings=Settings(chunk_pacing_ms=0, canned_reply_duration_ms=40))
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(json.dumps({"type": "session.start"}))
            started = json.loads(ws.receive_text())
            assert started["type"] == "session.started"

            ws.send_text(
                json.dumps(
                    {
                        "type": "turn.text",
                        "text": "My May EMI was debited but still shows overdue.",
                    }
                )
            )
            events, frames = _receive_until(ws, "tts.audio_completed")
            types = [e["type"] for e in events]
            assert "turn.input_text" in types
            assert "stt.final" in types
            assert "llm.reply_text" in types
            stt_final = next(e for e in events if e["type"] == "stt.final")
            assert stt_final["payload"]["text"] == "My May EMI was debited but still shows overdue."
            assert len(frames) == 2

            ws.send_text(json.dumps({"type": "session.end"}))
            ended = json.loads(ws.receive_text())
            assert ended["type"] == "session.ended"


def test_playback_keeps_originating_turn_id_and_emits_both_events_for_single_ack() -> None:
    app = create_app(settings=Settings(chunk_pacing_ms=0, canned_reply_duration_ms=20))
    with TestClient(app) as client:
        with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
            ws.send_text(json.dumps({"type": "session.start"}))
            started = json.loads(ws.receive_text())
            assert started["type"] == "session.started"

            # Trigger turn_0001 reply (gen 1, 1 frame of 320 samples).
            ws.send_text(json.dumps({"type": "turn.text", "text": "May EMI status?"}))
            t1_events, t1_frames = _receive_until(ws, "tts.audio_completed")
            assert len(t1_frames) == 1
            gen1 = t1_frames[0].playback_generation
            turn1_id = t1_events[0]["turn_id"]
            assert turn1_id == "turn_0001"

            # Inbound audio starts turn_0002 while gen 1 playback is still unacknowledged.
            pcm = generate_synthetic_speech_pcm(sample_rate_hz=16000, duration_ms=20)
            ws.send_bytes(
                encode_audio_frame(
                    AudioFrame(
                        direction=AudioDirection.INBOUND,
                        sequence=1,
                        playback_generation=0,
                        sample_offset=0,
                        payload=pcm,
                        flags=AudioFrameFlags.SYNTHETIC,
                    )
                )
            )
            turn2_events, _ = _receive_until(ws, "turn.audio_started")
            assert turn2_events[0]["turn_id"] == "turn_0002"

            # Send a single-frame combined ack claiming turn_0002; backend must keep turn_0001
            # AND emit BOTH playback.started and playback.completed.
            ws.send_text(
                json.dumps(
                    {
                        "type": "playback.ack",
                        "turn_id": "turn_0002",
                        "playback_generation": gen1,
                        "rendered_sample_offset": 320,
                        "total_rendered_samples": 320,
                        "first_rendered": True,
                        "is_complete": True,
                    }
                )
            )
            pb_started = json.loads(ws.receive_text())
            pb_completed = json.loads(ws.receive_text())
            assert pb_started["type"] == "playback.started"
            assert pb_completed["type"] == "playback.completed"
            assert pb_started["turn_id"] == "turn_0001"
            assert pb_completed["turn_id"] == "turn_0001"

            ws.send_text(json.dumps({"type": "session.end"}))
            ended = json.loads(ws.receive_text())
            assert ended["type"] == "session.ended"
