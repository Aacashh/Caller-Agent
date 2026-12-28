"""Run with backend's Python. Synthetic, local-only, no browser playback."""
import argparse
import asyncio
import json
import time

from fastapi.testclient import TestClient

from app.adapters.stt.local_whisper import LocalWhisperSTTAdapter
from app.adapters.tts.local_kokoro import LocalKokoroTTSAdapter
from app.config import Settings
from app.contracts.audio_frame import AudioDirection, AudioFrame, AudioFrameFlags, encode_audio_frame
from app.contracts.session import AudioFormat
from app.main import create_app
from app.voice_catalog import local_dir, model_blocker


async def make_clip(long_query):
    voice = LocalKokoroTTSAdapter(local_dir("local-kokoro"))
    voice.preload()
    phrase = "I paid my May installment. Please check the payment record."
    start = time.perf_counter()
    chunks = []
    async for chunk in voice.synthesize(phrase, AudioFormat(), language="en-IN"):
        if not chunks:
            print("Kokoro first PCM ms", round(1000 * (time.perf_counter() - start)))
        chunks.append(chunk.pcm_bytes)
    print("Kokoro complete ms", round(1000 * (time.perf_counter() - start)))
    if long_query:
        return b"".join(chunks)
    return b"".join([chunk.pcm_bytes async for chunk in voice.synthesize(
        "Please check the payment record for my May installment.", AudioFormat(), language="en-IN"
    )])


def trial(client, mid, clip, pause):
    with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
        ws.send_json({"type": "session.start", "providers": {
            "stt": mid, "llm": "scripted-emi-local", "tts": "local-kokoro",
            "turn_mode": "shared_vad", "complete_silence_ms": pause, "unfinished_silence_ms": 800,
            "call_direction": "inbound", "simulation_acknowledged": True,
        }})
        assert ws.receive_json()["type"] == "session.started"
        # Skip the welcome for timing. Send synthetic audio at microphone speed.
        start = time.perf_counter()
        audio = clip + bytes(76800)
        for i in range(0, len(audio), 640):
            time.sleep(max(0, start + i / 32000 - time.perf_counter()))
            ws.send_bytes(encode_audio_frame(AudioFrame(
                AudioDirection.INBOUND, i // 640 + 1, 0, i // 2, audio[i:i + 640], AudioFrameFlags.SYNTHETIC,
            )))
        ws.send_json({"type": "session.end", "reason": "hangup"})
        partials = 0
        while True:
            msg = ws.receive()
            if "bytes" in msg:
                continue
            event = json.loads(msg["text"])
            kind, data = event["type"], event.get("payload", {})
            if kind == "stt.partial":
                partials += 1
            if kind == "stt.final":
                print(mid, "partials", partials, "May", "may" in (data["text"] or "").lower(),
                      "finalize ms", data["finalize_ms"], "reuse", data["metadata"].get("reused_pause", False))
            if kind == "tts.first_audio_received":
                print("first PCM ms from commit", round(event["monotonic_offset_ms"] - commit))
            if kind == "turn.ended":
                commit = event["monotonic_offset_ms"]
            if kind == "error":
                print(data.get("code"))
            if kind == "session.ended":
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--long-query", action="store_true")
    parser.add_argument("--pause", type=int, default=450)
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    settings = Settings()
    LocalWhisperSTTAdapter("tiny", local_dir("local-whisper-tiny")).preload()
    clip = asyncio.run(make_clip(args.long_query))
    with TestClient(create_app(settings=settings)) as client:
        for size in ("tiny", "base-en", "small"):
            mid = f"local-whisper-{size}"
            if model_blocker(mid, settings):
                print(mid, "unavailable")
                continue
            LocalWhisperSTTAdapter(size, local_dir(mid)).preload()
            for _ in range(args.trials):
                trial(client, mid, clip, args.pause)
