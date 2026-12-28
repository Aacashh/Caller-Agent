"""Build the public, synthetic walkthrough. No database, call recording or microphone input."""
import argparse
import asyncio
import base64
import json
from pathlib import Path

import httpx

from app.adapters.tts.voxtral import VOXTRAL_SPEECH_URL, VOXTRAL_TTS_MODEL, VOXTRAL_TTS_VOICE
from app.config import load_mistral_api_key
from app.fixtures.voice_call_driver import run_verified_may_emi_voice_call

OUT = Path(__file__).resolve().parents[1] / "frontend" / "public" / "sample"
FIELDS = {
    "stt.final": ("text",),
    "llm.reply_text": ("text", "active_branch", "confirmed_demo_reference"),
    "tool.outcome": ("tool_name", "status", "active_month", "guardrail_blocked", "confirmed_demo_reference"),
}


async def build(render_audio: bool) -> None:
    fixture = await run_verified_may_emi_voice_call(replay_duplicate_last_turn=False)
    rows = []
    for e in fixture.events:
        if e.type not in FIELDS:
            continue
        rows.append({
            "turn_id": e.turn_id, "type": e.type, "language": e.language, "source": e.source,
            "payload": {k: e.payload[k] for k in FIELDS[e.type] if k in e.payload},
        })
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "walkthrough.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not render_audio:
        return
    key = load_mistral_api_key()
    if not key:
        raise SystemExit("Configure MISTRAL_KEY on the backend.")
    async with httpx.AsyncClient(timeout=30) as client:
        for i, text in enumerate(fixture.spoken_texts):
            # Render standalone sample narration, never retain live session audio.
            response = await client.post(VOXTRAL_SPEECH_URL, headers={"Authorization": f"Bearer {key}"},
                json={"model": VOXTRAL_TTS_MODEL, "voice_id": VOXTRAL_TTS_VOICE,
                      "input": text, "response_format": "mp3", "language": "hi" if i in (1, 2) else "en"})
            response.raise_for_status()
            audio = base64.b64decode(response.json()["audio_data"], validate=True)
            if not audio.startswith(b"ID3") and audio[0] != 255:
                raise ValueError("Expected an MP3 response")
            (OUT / f"reply-{i+1}.mp3").write_bytes(audio)
            print(f"Rendered reply {i+1} ({len(audio)} bytes)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render-audio", action="store_true", help="Also run four billable Mistral TTS requests")
    asyncio.run(build(parser.parse_args().render_audio))
