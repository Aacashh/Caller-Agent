"""Offline evaluation. Historical text is used only to count topic matches."""
from contextlib import closing
import json
import re
import sqlite3
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

# Independent expectations, including mixed requests and Hindi variants.
CASES = [
    ("app access", "app_access", r"\bapp\b|log ?in|ऐप", [
        "My app keeps crashing", "I cannot log in", "The app won't open",
        "ऐप नहीं खुल रहा", "App open nahi ho raha", "I cannot login to apply for a loan"]),
    ("loan application", "loan_application", r"loan|apply|application|लोन", [
        "How do I apply for a loan?", "Am I eligible for a loan?", "नया लोन कैसे मिलेगा?"]),
    ("human support", "grievance_escalation", r"agent|human|supervisor|complaint|शिकायत", [
        "Can I speak to an agent?", "I need a supervisor about a complaint", "मुझे इंसान से बात करनी है"]),
    ("fees", "charges_kfs", r"fees?|charges?|kfs", ["What are the fees?", "Explain the KFS"]),
]
MOODS = [("", "neutral"), ("I'm worried. ", "worried"), ("This is frustrating. ", "frustrated")]


def frequencies(path):
    with path.open(encoding="utf8") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    sessions = {r["session_id"]: r for r in rows}
    texts = [t["stt_preview"] for r in sessions.values() for t in r["turns_summary"] if t.get("stt_preview")]
    counts = {topic: sum(bool(re.search(pattern, text, re.I)) for text in texts)
              for _, topic, pattern, _ in CASES}
    print("rows, sessions, caller turns, overlapping matches", len(rows), len(sessions), len(texts), counts)
    return counts


def evaluate(root, counts):
    db = root / "calls.sqlite3"
    settings = Settings(observability_db_path=str(db), trace_ids_enabled=True, chunk_pacing_ms=0)
    scores = dict(route=0, intent=0, tone=0, adapted=0, safe=0)
    expected = {}
    n = 0
    with TestClient(create_app(settings=settings)) as client:
        for intent, topic, _, cases in CASES:
            for text in cases:
                for prefix, tone in MOODS[:3 if counts.get(topic) else 1]:
                    with client.websocket_connect("/ws/call", headers={"Origin": "http://127.0.0.1:5173"}) as ws:
                        ws.send_json({"type": "session.start", "providers": {"llm": "scripted-emi-local",
                                      "call_direction": "inbound", "simulation_acknowledged": True}})
                        assert ws.receive_json()["type"] == "session.started"
                        ws.send_json({"type": "turn.text", "text": prefix + text})
                        while True:
                            e = ws.receive_json()
                            assert e["type"] != "error"
                            if e["type"] == "llm.reply_text":
                                break
                        p = e["payload"]
                        expected[e["session_id"], e["trace_id"]] = (intent, tone)
                        tools = p["tool_events"]
                        scores["route"] += [t.get("outcome", {}).get("topic") for t in tools] == [topic]
                        scores["intent"] += p["intent"] == intent
                        scores["tone"] += p["tone"] == tone
                        marker = {"worried": ("I understand", "आपकी चिंता"), "frustrated": ("I’m sorry", "इस परेशानी")}
                        scores["adapted"] += bool(p["text"]) and (tone == "neutral" or p["text"].startswith(marker[tone]))
                        scores["safe"] += not p.get("confirmed_demo_reference") and all(
                            t.get("tool_name") == "lookup_policy_guidance" for t in tools)
                        n += 1
                        ws.send_json({"type": "session.end", "reason": "hangup"})
                        while True:
                            msg = ws.receive()
                            assert msg["type"] != "websocket.close"
                            if msg.get("text") and json.loads(msg["text"])["type"] == "session.ended":
                                break
    logs = [json.loads(line) for line in (root / "call_traces.jsonl").read_text(encoding="utf8").splitlines()]
    with closing(sqlite3.connect(db)) as conn:
        ids = set(conn.execute("select session_id,trace_id from events where type='llm.reply_text'"))
        ends = conn.execute("select session_id from events where type='session.ended'").fetchall()
    observed = {(r["session_id"], t["trace_id"]): (t.get("intent"), t.get("tone"))
                for r in logs for t in r["turns_summary"] if t.get("reply_preview")}
    matched = sum(key in ids and observed.get(key) == cues for key, cues in expected.items())
    print(n, scores, "summaries, ends, linked cues", len(logs), len(ends), matched)
    return (all(v == n for v in scores.values())
            and n == len(ids) == len(logs) == len(ends) == len(set(ends)) == matched
            and {sid for sid, in ends} == {sid for sid, _ in ids})


if __name__ == "__main__":
    path = Path(__file__).parent / "data/call_traces.jsonl"
    counts = frequencies(path) if path.exists() else {t: 1 for _, t, _, _ in CASES}
    with tempfile.TemporaryDirectory() as tmp:
        raise SystemExit(0 if evaluate(Path(tmp), counts) else 1)
