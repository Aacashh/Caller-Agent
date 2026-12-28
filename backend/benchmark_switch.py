"""Run only on an approved demo clip. --live sends that excerpt to Sarvam and Mistral."""
import argparse
import asyncio
import statistics
import sys
import time
import wave
from pathlib import Path

from app.adapters.stt.saaras_v4 import SaarasV4STTAdapter
from app.adapters.stt.voxtral import VoxtralRealtimeSTTAdapter
from app.adapters.stt.sravaani import SraVaaniAdapter
from app.config import load_mistral_api_key, load_sarvam_api_key, load_settings
from app.contracts.session import AudioFormat
from app.voice_catalog import local_dir


async def run(adapter, pcm, count):
    timings = []
    for turn in range(count):
        t = time.perf_counter
        start = t()
        await adapter.start_turn("demo", str(turn), AudioFormat())
        ready = t()
        first = None
        for i in range(0, len(pcm), 640):
            await asyncio.sleep(max(0, ready + (i+640)/32000 - t()))
            partials = await adapter.push_audio(pcm[i:i+640], i//2)
            if hasattr(adapter, "observe_vad"):
                adapter.observe_vad(True, 0)
            if first is None and any(p.text for p in partials):
                first = round(1000*(t()-ready))
        sent = t()
        result = await adapter.end_turn()
        final = t()
        timings.append(round(1000*(final-sent)))
        print(adapter.provider_id, "setup", round(1000*(ready-start)), "feed", round(1000*(sent-ready)),
              "partial", first, "final", timings[-1], result.text, flush=True)
    if hasattr(adapter, "close"):
        await adapter.close()
    else:
        await adapter.cancel()
    print("median final ms", statistics.median(timings), flush=True)


def check_public(pcm):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    from app.contracts.audio_frame import AudioFrame, AudioDirection, encode_audio_frame

    with TestClient(create_app(settings=Settings(phoenix_auto_start=False, phoenix_export_enabled=False,
                                                replay_db_path=None, observability_db_path=None))) as client:
        assert not client.get("/api/health").json()["model_blockers"].get("local-sravaani-15")
        with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
            ws.send_json({"type": "session.start", "providers": {
                "stt": "local-sravaani-15", "stt_language": "en-hi", "turn_mode": "manual_test",
                "llm": "canned-local", "tts": "canned-pcm-local", "simulation_acknowledged": True}})
            started = ws.receive_json()
            assert started["type"] == "session.started", started.get("code")
            ws.send_json({"type": "turn.start"})
            for pos in range(0, len(pcm), 640):
                frame = AudioFrame(AudioDirection.INBOUND, pos//640+1, 0, pos//2, pcm[pos:pos+640])
                ws.send_bytes(encode_audio_frame(frame))
            ws.send_json({"type": "turn.end"})
            while True:
                event = ws.receive_json()
                assert event["type"] != "error", event.get("code")
                if event["type"] == "stt.final":
                    assert event["payload"]["text"]
                    print("/ws/call", event.get("language"), event["payload"]["text"])
                    ws.send_json({"type":"session.end", "reason":"hangup"})
                    return


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clip", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--hi", action="store_true", help="Additional Voxtral Hindi-pinned test")
    args = parser.parse_args()
    with wave.open(str(args.clip), "rb") as f:
        assert (f.getframerate(), f.getnchannels(), f.getsampwidth()) == (16000, 1, 2)
        pcm = f.readframes(150400)
        assert len(pcm) == 300800
    if args.live:
        load_settings()
        if args.hi:
            await run(VoxtralRealtimeSTTAdapter(api_key=load_mistral_api_key(), language="hi-IN"), pcm, 1)
            return
        await run(SaarasV4STTAdapter(api_key_loader=load_sarvam_api_key), pcm, 3)
        await run(VoxtralRealtimeSTTAdapter(api_key=load_mistral_api_key(), language="en-hi"), pcm, 3)
    else:
        adapter = SraVaaniAdapter(local_dir("local-sravaani-15"), "en-hi")
        start = time.perf_counter()
        await asyncio.to_thread(adapter.preload)
        print("prewarm", round(1000*(time.perf_counter()-start)), flush=True)
        await run(adapter, pcm, 3)
        await asyncio.to_thread(check_public, pcm)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
