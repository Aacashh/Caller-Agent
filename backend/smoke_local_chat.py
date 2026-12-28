"""Synthetic websocket check for the local dialogue models and Kokoro."""
import json
import sys
import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts.audio_frame import decode_audio_frame
from app.main import create_app


def smoke(model):
    import os
    if model not in {"qwen3:0.6b", "qwen3.5:4b"}:
        raise ValueError("Choose an installed local Qwen model.")
    os.environ["LOCAL_OLLAMA_PRELOAD"] = model
    startup = time.perf_counter()
    with TestClient(create_app(settings=Settings(), preload_models=True)) as client:
        blockers = client.get("/api/health").json()["model_blockers"]
        for key in (model, "local-kokoro"):
            if blockers[key]:
                raise RuntimeError(blockers[key])
        while True:
            status = client.get("/api/health").json()["model_warmup"]
            if "warming" not in status.values():
                print("startup", round(time.perf_counter() - startup, 2), "s", status, flush=True)
                assert status[model] == status["local-kokoro"] == "ready"
                break
            if time.perf_counter() - startup > 600:
                raise TimeoutError(status)
            time.sleep(1)
        with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
            ws.send_json({"type": "session.start", "providers": {"llm": model, "tts": "local-kokoro",
                                                                  "simulation_acknowledged": True}})
            start = ws.receive_json()
            assert start["type"] == "session.started", start.get("code")
            for index in range(2):
                then = time.perf_counter()
                ws.send_json({"type": "turn.text", "text": "Hello. Who are you? What can you help with?"})
                first = True
                audible = False
                complete = False
                while True:
                    item = ws.receive()
                    elapsed = round((time.perf_counter() - then) * 1000)
                    if "bytes" in item:
                        if first:
                            print(model, index, "first PCM", elapsed, "ms", flush=True)
                            first = False
                        if not audible:
                            frame = decode_audio_frame(item["bytes"])
                            samples = memoryview(frame.payload).cast("h")
                            if any(abs(value) >= 328 for value in samples):
                                audible = True
                                print(model, index, "first speech frame", elapsed, "ms",
                                      "before final reply", not complete, flush=True)
                        continue
                    event = json.loads(item["text"])
                    if event["type"] == "llm.reply_text":
                        complete = True
                    if event["type"] == "error":
                        raise RuntimeError(event["payload"].get("message"))
                    if event["type"] in {"llm.reply_text", "tts.requested", "tts.audio_completed"}:
                        print(model, index, event["type"], elapsed, "ms", flush=True)
                    if event["type"] == "tts.audio_completed":
                        assert not first and audible and complete
                        break
            ws.send_json({"type": "session.end", "reason": "hangup"})
            assert ws.receive_json()["type"] == "session.ended"


if __name__ == "__main__":
    smoke(sys.argv[1])
