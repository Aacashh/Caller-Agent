"""Opt-in paid synthetic Hindi/English regression through the public call socket."""
import argparse
import asyncio
import json
import time
import sys
from threading import Thread, Timer
from dataclasses import replace

from fastapi.testclient import TestClient
from app.adapters.tts.bulbul_v4 import BulbulV4TTSAdapter
from app.adapters.tts.voxtral import VoxtralTTSAdapter
from app.config import load_settings, load_mistral_api_key, load_sarvam_api_key
from app.contracts.audio_frame import AudioFrame, AudioDirection, encode_audio_frame, decode_audio_frame
from app.contracts.session import AudioFormat
from app.main import create_app


async def sample(preset, text, language):
    speaker = (BulbulV4TTSAdapter(api_key=load_sarvam_api_key()) if preset == "in-sarvam-live"
               else VoxtralTTSAdapter(api_key=load_mistral_api_key()))
    return b"".join([c.pcm_bytes async for c in speaker.synthesize(text, AudioFormat(), language=language)])


def check(preset, hands_free=False):
    settings = replace(load_settings(), observability_db_path=None, replay_db_path=None,
                       phoenix_auto_start=False, phoenix_export_enabled=False)
    cases = [("मेरी EMI कट गई है, लेकिन app में overdue क्यों दिख रहा है?", "hi-IN"),
             ("Please explain that in English. What should I do next?", "en-IN")]
    clips = [asyncio.run(sample(preset, *case)) for case in cases]
    with TestClient(create_app(settings=settings)) as client, client.websocket_connect(
        "/ws/call", headers={"Origin": "http://127.0.0.1:5173"}
    ) as ws:
        ws.send_json({"type":"session.start","providers":{"preset_id":preset,"stt_language":"en-hi",
                      "simulation_acknowledged":True,"turn_mode":"shared_vad" if hands_free else "manual_test"}})
        started = ws.receive_json()
        assert started["type"] == "session.started", started.get("code")
        offset = rendered = 0
        for pcm, (_, language) in zip(clips, cases):
            assert pcm
            if hands_free:
                pcm = bytes(6400) + pcm + bytes(64000)
            else:
                ws.send_json({"type":"turn.start"})
            start = time.monotonic()
            def send_audio():
                for pos in range(0, len(pcm), 640):
                    seq = (offset + pos//2)//320 + 1
                    frame = AudioFrame(AudioDirection.INBOUND, seq, 0, offset + pos//2, pcm[pos:pos+640])
                    ws.send_bytes(encode_audio_frame(frame))
                    time.sleep(max(0, start + (pos+640)/32000 - time.monotonic()))
                if not hands_free:
                    ws.send_json({"type":"turn.end"})
            sender = Thread(target=send_audio)
            end = start + len(pcm)/32000 - (2 if hands_free else 0)
            sender.start()
            timer = Timer(35, lambda: ws.send_json({"type":"session.end","reason":"hangup"}))
            timer.daemon = True
            timer.start()
            first = None
            final = None
            while True:
                msg = ws.receive()
                ms = round(1000*(time.monotonic()-end))
                if msg.get("bytes"):
                    # Simulated playback sink. A missing ack means the next
                    # utterance is a continuation of an unheard reply.
                    audio = decode_audio_frame(msg["bytes"])
                    rendered += audio.sample_count
                    if first is None:
                        first = ms
                        ws.send_json({"type":"playback.ack","first_rendered":True,
                                      "playback_generation":audio.playback_generation,
                                      "rendered_sample_offset":audio.sample_offset+audio.sample_count,
                                      "total_rendered_samples":rendered})
                    continue
                event = json.loads(msg["text"])
                kind, payload = event["type"], event.get("payload", {})
                if kind in {"error", "session.ended"}:
                    timer.cancel()
                    raise RuntimeError(event.get("error_code") or payload.get("error_code") or payload.get("code"))
                if kind in {"stt.final", "llm.reply_text"}:
                    print(preset, kind, ms, event.get("language"), payload.get("text"), flush=True)
                    if kind == "stt.final":
                        assert (payload.get("text") or "").strip(), "Empty STT final"
                        final = event.get("language")
                        if language == "en-IN":
                            assert "emi" not in payload["text"].lower(), "Stale turn prefix"
                    elif language == "en-IN":
                        assert event.get("language") == "en-IN", "Reply failed to switch"
                if kind == "tts.audio_completed":
                    timer.cancel()
                    sender.join()
                    if first is not None:
                        ws.send_json({"type":"playback.ack","is_complete":True,
                                      "playback_generation":audio.playback_generation,
                                      "rendered_sample_offset":audio.sample_offset+audio.sample_count,
                                      "total_rendered_samples":rendered})
                    offset += len(pcm)//2
                    print("first PCM ms", first, flush=True)
                    assert first is not None and (final == language or language == "hi-IN" and final == "hi-Latn")
                    break
        ws.send_json({"type":"session.end","reason":"hangup"})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("preset", choices=["in-sarvam-live","mistral-realtime"])
    parser.add_argument("--hands-free", action="store_true")
    args = parser.parse_args()
    check(args.preset, args.hands_free)
