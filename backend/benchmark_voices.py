"""Synthetic, local-only benchmark of first speech, streaming continuity and voice samples."""
import json
import time
import wave
from pathlib import Path
from statistics import median
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.contracts.audio_frame import decode_audio_frame

ROOT = Path(__file__).resolve().parent / "models" / "voice-comparison"
CASES = [
    ("lessac", "local-piper", {}),
    ("heart", "local-kokoro", {}),
    ("emma", "local-kokoro", {"english_voice": "bf_emma"}),
    ("michael", "local-kokoro", {"english_voice": "am_michael"}),
    ("pocket", "local-pocket-indian-english", {}),
    ("pratham", "local-piper", {}),
    ("alpha", "local-kokoro", {}),
    ("beta", "local-kokoro", {"voice": "hf_beta"}),
    ("omega", "local-kokoro", {"voice": "hm_omega"}),
]
EN = ["I can help with your payment.", "Your May payment is still being checked.",
      "Could you tell me which month you mean?", "Please check the payment history in your app."]
HI = ["मैं आपकी मदद कर सकती हूँ।", "मई के भुगतान की जाँच चल रही है।",
      "कृपया बताइए, आप किस महीने की बात कर रहे हैं?", "अपने ऐप में भुगतान की जानकारी देखिए।"]


def trial(ws, request):
    start = time.perf_counter()
    ws.send_json(request)
    data = bytearray()
    first = speech = None
    gap = 0
    while True:
        msg = ws.receive()
        ms = (time.perf_counter() - start) * 1000
        if "bytes" in msg:
            frame = decode_audio_frame(msg["bytes"])
            if first is None:
                first = ms
            gap = max(gap, ms - first - len(data) / 32)
            if speech is None:
                for i, sample in enumerate(memoryview(frame.payload).cast("h")):
                    if abs(sample) > 327:
                        speech = round(max(ms, first + len(data) / 32) + i / 16)
                        break
            data.extend(frame.payload)
        else:
            event = json.loads(msg["text"])
            if event["type"] == "error":
                raise RuntimeError(event.get("code") or event.get("payload", {}).get("code"))
            if event["type"] == "tts.audio_completed":
                assert speech is not None
                return dict(first=round(first), speech=speech, done=round(ms),
                            duration=round(len(data)/32), gap=round(gap)), data


def run(client, name, tts, settings, mode):
    hi = name in {"pratham", "alpha", "omega", "beta"}
    with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
        ws.send_json({"type":"session.start", "providers":{"tts":tts, "llm":mode, "voice_settings":settings,
                                                          "simulation_acknowledged":True}})
        start = ws.receive_json()
        if start["type"] != "session.started":
            raise RuntimeError(start.get("code"))
        if mode == "qwen3:0.6b":
            requests = [dict(type="turn.text", text=q) for q in (
                "Hello, who are you?", "What can you help with?", "What details should I share?", "Can I use a demo name?")]
        else:
            requests = [dict(type="tts.synthesize", text=t, language="hi-IN" if hi else "en-IN") for t in (HI if hi else EN)]
        rows = []
        samples = bytearray()
        for request in requests:
            row, pcm = trial(ws, request)
            rows.append(row)
            if len(rows) in (2, 3):
                samples.extend(pcm + bytes(4800))
        ws.send_json({"type":"session.end", "reason":"hangup"})
        if mode != "qwen3:0.6b":
            with wave.open(str(ROOT / (name + ".wav")), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(samples)
        print(name, mode, "first run", rows[0]["speech"], "warm", [r["speech"] for r in rows[1:]],
              "max gap", max(r["gap"] for r in rows[1:]), flush=True)
        return dict(name=name, mode=mode, rows=rows, median=median(r["speech"] for r in rows[1:]))


if __name__ == "__main__":
    ROOT.mkdir(exist_ok=True)
    results = []
    with TestClient(create_app(settings=Settings())) as client:
        for mode, cases in [("scripted-emi-local", CASES), ("qwen3:0.6b", CASES[:5])]:
            for args in cases:
                try:
                    results.append(run(client, *args, mode))
                    (ROOT / "results.json").write_text(json.dumps(results, indent=2))
                except Exception as exc:
                    print(args[0], type(exc).__name__, str(exc)[:80] if type(exc) == RuntimeError else "", flush=True)
