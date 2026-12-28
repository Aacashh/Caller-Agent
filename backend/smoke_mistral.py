"""Opt-in billable synthetic voice round trip via /ws/call, no files or microphone."""
import argparse
import asyncio
import json
from dataclasses import replace

from fastapi.testclient import TestClient
from app.adapters.tts.voxtral import VoxtralTTSAdapter
from app.config import load_mistral_api_key, load_settings
from app.contracts.audio_frame import AudioFrame, AudioDirection, encode_audio_frame
from app.contracts.session import AudioFormat
from app.main import create_app
from app.observability.cost_tracker import compute_session_usage_and_cost


async def caller_audio() -> bytes:
    speaker = VoxtralTTSAdapter(api_key=load_mistral_api_key())
    return b"".join([chunk.pcm_bytes async for chunk in speaker.synthesize(
        "My May EMI was debited, but the app still says overdue. What should I do?", AudioFormat()
    )])


def check(realtime: bool) -> None:
    settings = replace(load_settings(), observability_db_path=None, replay_db_path=None,
                       phoenix_auto_start=False, phoenix_export_enabled=False)
    preset = "mistral-realtime" if realtime else "mistral-voice"
    events = []
    frames = 0
    with TestClient(create_app(settings=settings)) as client, client.websocket_connect(
        "/ws/call", headers={"Origin": "http://127.0.0.1:5173"}
    ) as ws:
        ws.send_json({"type": "session.start", "providers": {
            "preset_id": preset, "simulation_acknowledged": True, "turn_mode": "manual_test"
        }})
        started = ws.receive_json()
        assert started["type"] == "session.started", started.get("code")
        events.append(started)
        pcm = asyncio.run(caller_audio())
        assert pcm
        ws.send_json({"type": "turn.start"})
        for pos in range(0, len(pcm), 640):
            frame = AudioFrame(AudioDirection.INBOUND, pos // 640 + 1, 0, pos // 2, pcm[pos:pos+640])
            ws.send_bytes(encode_audio_frame(frame))
        ws.send_json({"type": "turn.end"})
        while True:
            msg = ws.receive()
            if msg.get("bytes"):
                frames += 1
                continue
            event = json.loads(msg["text"])
            events.append(event)
            kind = event["type"]
            payload = event.get("payload", {})
            if kind == "error":
                raise RuntimeError((payload.get("code"), payload.get("message")))
            if kind in {"stt.final", "llm.reply_text"}:
                print(kind, payload["text"])
                assert payload["text"]
                if kind == "stt.final":
                    assert all(word in payload["text"].lower() for word in ("may", "emi", "overdue"))
            if kind == "tts.audio_completed":
                ws.send_json({"type": "session.end", "reason": "hangup"})
            if kind == "session.ended":
                break
    usage = compute_session_usage_and_cost(events)
    print(preset, frames, "PCM frames", usage["cost_usd"], usage["latency_ms"])
    assert frames and all(usage["cost_usd"].values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true", help="Allow paid Mistral inference")
    parser.add_argument("--realtime", action="store_true")
    check(parser.parse_args().realtime)
