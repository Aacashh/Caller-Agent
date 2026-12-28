"""Repeatable Sprint 1 multilingual integrated demo runner (Ticket #10).

Exercises the real local call boundary (`/ws/call`, `/api/health`, `/api/voice/presets`,
`/api/observability/*`, and `/api/replay/*`) completely offline using synthetic fixtures for:
- `EMI-EN-IN` (English)
- `EMI-HI-IN` (Hindi, Devanagari)
- `EMI-HX-IN` (Hinglish, mixed Latin/code-mix)

Uses an isolated temporary SQLite directory and a loopback OTLP/HTTP collector stub mimicking
local Arize Phoenix (`/healthz`, `/v1/traces`) so running the demo leaves zero dirty database
files in the repository while verifying exact waterfall <-> OTLP span reconciliation.

Honesty boundary:
- Offline fixture runs never qualify as live IN runs.
- When `SARVAM_API_KEY` is absent (`MISTRAL_KEY` cannot authenticate Sarvam), live IN status
  and live `/api/replay/compare` are explicitly reported as `Blocked`.
- Language quality review is recorded separately as pending fluent human review of live audio.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import socket
import statistics
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal

from fastapi.testclient import TestClient

from app.adapters.dialogue.emi_domain import validate_reply_policy
from app.adapters.dialogue.prompts.emi_support import PROMPT_VERSION
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.dialogue.state import TOOL_SCHEMA_VERSION
from app.adapters.stt.fixture_stt import FixtureClip, generate_synthetic_clip_pcm
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter
from app.clock import ManualClock
from app.config import ProviderAvailability, Settings, load_sarvam_api_key
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    decode_audio_frame,
    encode_audio_frame,
)
from app.contracts.events import CallEvent, PlaybackAckRequest, SessionStartRequest
from app.contracts.session import AudioFormat, AudioFormatRequest, ProviderSelection
from app.fixtures.emi_cases import FIXTURE_ID_LOST_ACK, FIXTURE_REVISION, KNOWLEDGE_VERSION
from app.fixtures.voice_call_driver import MultiTurnFixtureSaarasV4STTAdapter
from app.main import create_app
from app.observability.event_bus import EventBus
from app.observability.phoenix_exporter import PhoenixExporter
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore
from app.orchestrator.presets import PRESET_IN_FIXTURE_OFFLINE, WarmthTracker
from app.orchestrator.session_manager import CallOrchestrator
from app.replay.prompt_variants import (
    PROMPT_VARIANT_CONCISE_PARAPHRASE,
    PROMPT_VARIANT_PRODUCTION,
    PROMPT_VARIANT_WRONG_MONTH_CONTROL,
)
from app.replay.snapshot_store import (
    DEMO_SNAPSHOT_EN_ID,
    DEMO_SNAPSHOT_HI_ID,
    DEMO_SNAPSHOT_HX_ID,
)

ALLOWED_ORIGIN = "http://127.0.0.1:5173"
CONFIRMED_REF_RE = re.compile(r"\bDEMO-EMI-\d{6}-\d{3}\b")
EXPECTED_DEMO_REF = "DEMO-EMI-202605-001"
EXPECTED_STALE_JUNE_PATTERNS: tuple[str, ...] = (
    "june 2026",
    "जून 2026",
    "no debit reported",
    "koi debit reported nahi",
    "कोई डेबिट रिपोर्ट नहीं",
    "checking your june",
    "जून का emi रिकॉर्ड",
    "june emi record check",
)


@dataclass(frozen=True, slots=True)
class MultilingualCaseSpec:
    case_id: str
    language_code: Literal["EN", "HI", "HX"]
    snapshot_id: str
    clips: tuple[FixtureClip, ...]


def _make_clip(
    fixture_id: str,
    code: Literal["EN", "HI", "HX"],
    label: str,
    language_code: str,
    script: Literal["latin", "devanagari", "mixed"],
    expected_meaning: str,
    partial_texts: tuple[str, ...],
    final_text: str,
    frequency_hz: float,
) -> FixtureClip:
    return FixtureClip(
        fixture_id=fixture_id,
        code=code,
        label=label,
        language_code=language_code,
        script=script,
        expected_meaning=expected_meaning,
        partial_texts=partial_texts,
        final_text=final_text,
        duration_ms=160,
        frequency_hz=frequency_hz,
    )


MULTILINGUAL_CASE_SPECS: tuple[MultilingualCaseSpec, ...] = (
    MultilingualCaseSpec(
        case_id="EMI-EN-IN",
        language_code="EN",
        snapshot_id=DEMO_SNAPSHOT_EN_ID,
        clips=(
            _make_clip(
                "t10-en-t1-verify", "EN", "EN Turn 1 — Verify synthetic profile",
                "en-IN", "latin", "Simulated verification pass.",
                ("synth-aarav-01...",), "synth-aarav-01 kavach pass", 220.0,
            ),
            _make_clip(
                "t10-en-t2-june", "EN", "EN Turn 2 — Start June EMI lookup",
                "en-IN", "latin", "Start overdue June EMI lookup (gen=1).",
                ("Check my June...",), "Check my June EMI record.", 261.63,
            ),
            _make_clip(
                "t10-en-t3-may", "EN", "EN Turn 3 — Correct June to May before 2s",
                "en-IN", "latin", "Interrupt June lookup and correct to May.",
                ("I meant May...",), "I meant May, not June.", 329.63,
            ),
            _make_clip(
                "t10-en-t4-consent", "EN", "EN Turn 4 — Explicit consent (lost ack)",
                "en-IN", "latin", "Consent to create simulated complaint; ack lost.",
                ("Yes, please file...",), "Yes, please file the simulated demo complaint.", 293.66,
            ),
            _make_clip(
                "t10-en-t5-retry", "EN", "EN Turn 5 — Retry reconciliation",
                "en-IN", "latin", "Retry and reconcile single May complaint.",
                ("Yes, please retry...",), "Yes, please retry and confirm the complaint.", 349.23,
            ),
        ),
    ),
    MultilingualCaseSpec(
        case_id="EMI-HI-IN",
        language_code="HI",
        snapshot_id=DEMO_SNAPSHOT_HI_ID,
        clips=(
            _make_clip(
                "t10-hi-t1-verify", "HI", "HI Turn 1 — Verify synthetic profile",
                "hi-IN", "devanagari", "Simulated verification pass in Hindi.",
                ("synth-aarav-01...",), "synth-aarav-01 कवच सफल", 220.0,
            ),
            _make_clip(
                "t10-hi-t2-june", "HI", "HI Turn 2 — Start June EMI lookup",
                "hi-IN", "devanagari", "Start overdue June EMI lookup in Hindi (gen=1).",
                ("मेरा जून का...",), "मेरा जून का EMI रिकॉर्ड देखिए।", 261.63,
            ),
            _make_clip(
                "t10-hi-t3-may", "HI", "HI Turn 3 — Correct June to May before 2s",
                "hi-IN", "devanagari", "Interrupt June lookup and correct to May in Hindi.",
                ("मैं जून की नहीं...",), "मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।", 329.63,
            ),
            _make_clip(
                "t10-hi-t4-consent", "HI", "HI Turn 4 — Explicit consent (lost ack)",
                "hi-IN", "devanagari", "Consent in Hindi; first ack lost.",
                ("हाँ, कृपया...",), "हाँ, कृपया सिमुलेटेड डेमो शिकायत दर्ज करें।", 293.66,
            ),
            _make_clip(
                "t10-hi-t5-retry", "HI", "HI Turn 5 — Retry reconciliation",
                "hi-IN", "devanagari", "Retry and reconcile single May complaint in Hindi.",
                ("हाँ, कृपया दोबारा...",), "हाँ, कृपया दोबारा प्रयास करें और शिकायत की पुष्टि करें।", 349.23,
            ),
        ),
    ),
    MultilingualCaseSpec(
        case_id="EMI-HX-IN",
        language_code="HX",
        snapshot_id=DEMO_SNAPSHOT_HX_ID,
        clips=(
            _make_clip(
                "t10-hx-t1-verify", "HX", "HX Turn 1 — Verify synthetic profile",
                "hi-Latn", "mixed", "Simulated verification pass in Hinglish.",
                ("synth-aarav-01...",), "synth-aarav-01 kavach pass hai", 220.0,
            ),
            _make_clip(
                "t10-hx-t2-june", "HX", "HX Turn 2 — Start June EMI lookup",
                "hi-Latn", "mixed", "Start overdue June EMI lookup in Hinglish (gen=1).",
                ("Mera June EMI...",), "Mera June EMI record check karo.", 261.63,
            ),
            _make_clip(
                "t10-hx-t3-may", "HX", "HX Turn 3 — Correct June to May before 2s",
                "hi-Latn", "mixed", "Interrupt June lookup and correct to May in Hinglish.",
                ("Nahi, May wali...",), "Nahi, May wali EMI, June nahi.", 329.63,
            ),
            _make_clip(
                "t10-hx-t4-consent", "HX", "HX Turn 4 — Explicit consent (lost ack)",
                "hi-Latn", "mixed", "Consent in Hinglish; first ack lost.",
                ("Haan, simulated...",), "Haan, simulated demo complaint darj kar do.", 293.66,
            ),
            _make_clip(
                "t10-hx-t5-retry", "HX", "HX Turn 5 — Retry reconciliation",
                "hi-Latn", "mixed", "Retry and reconcile single May complaint in Hinglish.",
                ("Haan, dobara...",), "Haan, dobara try karo aur complaint confirm karo.", 349.23,
            ),
        ),
    ),
)


def _get_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _LoopbackOTLPStub:
    """Loopback-only OTLP/HTTP JSON collector mimicking local Arize Phoenix."""

    def __init__(self) -> None:
        self.port = _get_free_loopback_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.received_raw: list[str] = []
        self.received_payloads: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/healthz":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"OK")
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/v1/traces":
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                with parent._lock:
                    parent.received_raw.append(raw)
                    parent.received_payloads.append(json.loads(raw))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def spans_by_trace(self) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        with self._lock:
            for body in self.received_payloads:
                for rs in body.get("resourceSpans", []):
                    for ss in rs.get("scopeSpans", []):
                        for sp in ss.get("spans", []):
                            grouped.setdefault(sp["traceId"], []).append(sp)
        return grouped


class _NoopTransport:
    """In-memory sink capturing outbound CA01 audio frames for ManualClock runs."""

    def __init__(self) -> None:
        self.events: list[CallEvent] = []
        self.outbound_frames: list[Any] = []

    async def send_event(self, event: CallEvent) -> None:
        self.events.append(event)

    async def send_audio_frame(self, raw_frame: bytes) -> None:
        self.outbound_frames.append(decode_audio_frame(raw_frame))


def _summarize_latency(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "median_ms": None, "min_ms": None, "max_ms": None, "values_ms": []}
    ordered = sorted(round(v, 3) for v in values)
    return {
        "count": len(ordered),
        "median_ms": round(float(statistics.median(ordered)), 3),
        "min_ms": ordered[0],
        "max_ms": ordered[-1],
        "values_ms": ordered,
    }


def _check_no_stale_june(texts: list[str]) -> list[str]:
    violations: list[str] = []
    for text in texts:
        low = text.lower()
        for pattern in EXPECTED_STALE_JUNE_PATTERNS:
            if pattern in low:
                violations.append(f"{pattern!r} in {text[:80]!r}")
    return violations


def _extract_refs(text: str) -> list[str]:
    return CONFIRMED_REF_RE.findall(text)


def _send_clip_ws(
    ws: Any,
    clip: FixtureClip,
    *,
    turn_id: str,
    sample_rate_hz: int,
    frame_bytes: int,
    inbound_seq: int,
    inbound_offset: int,
) -> tuple[int, int]:
    ws.send_text(json.dumps({"type": "turn.start", "turn_id": turn_id, "request_id": f"st_{turn_id}"}))
    pcm = generate_synthetic_clip_pcm(clip, sample_rate_hz)
    for pos in range(0, len(pcm), frame_bytes):
        chunk = pcm[pos : min(len(pcm), pos + frame_bytes)]
        inbound_seq += 1
        flags = AudioFrameFlags.SYNTHETIC
        if pos + frame_bytes >= len(pcm):
            flags |= AudioFrameFlags.END_OF_STREAM
        raw = encode_audio_frame(
            AudioFrame(
                direction=AudioDirection.INBOUND,
                sequence=inbound_seq,
                playback_generation=0,
                sample_offset=inbound_offset,
                payload=chunk,
                flags=flags,
            )
        )
        ws.send_bytes(raw)
        inbound_offset += len(chunk) // 2
    ws.send_text(json.dumps({"type": "turn.end", "turn_id": turn_id, "request_id": f"en_{turn_id}"}))
    return inbound_seq, inbound_offset


def _drain_ws_until(
    ws: Any,
    predicate: Any,
    *,
    events: list[dict[str, Any]],
    frames_by_gen: dict[int, list[Any]],
    acked_gens: set[int],
    sample_rate_hz: int,
    ack_completed_tts: bool = True,
) -> None:
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            frame = decode_audio_frame(msg["bytes"])
            frames_by_gen.setdefault(frame.playback_generation, []).append(frame)
            continue
        raw_text = msg.get("text")
        if raw_text is None:
            continue
        ev = json.loads(raw_text)
        events.append(ev)
        if ack_completed_tts and ev.get("type") == "tts.audio_completed":
            gen = int(ev.get("playback_generation") or 0)
            if gen > 0 and gen not in acked_gens:
                gen_frames = frames_by_gen.get(gen, [])
                total_samples = sum(f.sample_count for f in gen_frames)
                if total_samples > 0:
                    acked_gens.add(gen)
                    ws.send_text(
                        json.dumps(
                            {
                                "type": "playback.ack",
                                "turn_id": ev.get("turn_id"),
                                "playback_generation": gen,
                                "rendered_sample_offset": total_samples,
                                "total_rendered_samples": total_samples,
                                "first_rendered": True,
                                "is_complete": True,
                                "client_monotonic_ms": round(time.monotonic() * 1000.0, 3),
                            }
                        )
                    )
        if predicate(ev, events):
            return


def _run_ws_case(
    client: TestClient,
    spec: MultilingualCaseSpec,
    *,
    run_label: str,
    created_dialogues: list[ScriptedEMIDialogueAdapter],
    lookup_delay_ms: int,
    slow_update_ms: int,
    interrupt_sleep_s: float,
) -> dict[str, Any]:
    """Execute one 5-turn EN/HI/HX June-to-May scenario over the real /ws/call socket."""
    before_count = len(created_dialogues)
    events: list[dict[str, Any]] = []
    frames_by_gen: dict[int, list[Any]] = {}
    acked_gens: set[int] = set()
    sample_rate_hz = 16_000
    frame_bytes = 640
    inbound_seq = 0
    inbound_offset = 0

    with client.websocket_connect("/ws/call", headers={"Origin": ALLOWED_ORIGIN}) as ws:
        ws.send_text(
            json.dumps(
                {
                    "type": "session.start",
                    "request_id": f"start_{run_label}",
                    "mode": "fixture",
                    "recording_consent": False,
                    "audio": {
                        "encoding": "pcm_s16le",
                        "channels": 1,
                        "sample_rate_hz": sample_rate_hz,
                        "frame_ms": 20,
                    },
                    "providers": {
                        "preset_id": PRESET_IN_FIXTURE_OFFLINE,
                        "dialogue_fixture_id": FIXTURE_ID_LOST_ACK,
                        "turn_mode": "shared_vad",
                        "simulation_acknowledged": True,
                        "lookup_delay_ms": lookup_delay_ms,
                        "slow_update_ms": slow_update_ms,
                    },
                    "fixture_id": FIXTURE_ID_LOST_ACK,
                }
            )
        )
        started = json.loads(ws.receive_text())
        events.append(started)
        assert started["type"] == "session.started", f"Unexpected start event: {started}"
        session_id = str(started["session_id"])
        run_warmth = str(started["payload"].get("run_warmth") or "cold")
        run_kind = str(started["payload"].get("run_kind") or "fixture")

        dialogue = created_dialogues[before_count]
        initial_complaints = len(dialogue.fixture_store.complaints)
        initial_writes = dialogue.fixture_store.write_count

        # Turn 1: simulated verification.
        inbound_seq, inbound_offset = _send_clip_ws(
            ws, spec.clips[0], turn_id="turn_0001",
            sample_rate_hz=sample_rate_hz, frame_bytes=frame_bytes,
            inbound_seq=inbound_seq, inbound_offset=inbound_offset,
        )
        _drain_ws_until(
            ws, lambda ev, _all: ev.get("type") == "playback.completed" and ev.get("turn_id") == "turn_0001",
            events=events, frames_by_gen=frames_by_gen, acked_gens=acked_gens,
            sample_rate_hz=sample_rate_hz,
        )

        # Turn 2: slow June lookup starts (gen=1). Wait strictly less than slow_update_ms before interrupting.
        inbound_seq, inbound_offset = _send_clip_ws(
            ws, spec.clips[1], turn_id="turn_0002",
            sample_rate_hz=sample_rate_hz, frame_bytes=frame_bytes,
            inbound_seq=inbound_seq, inbound_offset=inbound_offset,
        )
        _drain_ws_until(
            ws, lambda ev, _all: ev.get("type") == "lookup.started" and ev.get("turn_id") == "turn_0002",
            events=events, frames_by_gen=frames_by_gen, acked_gens=acked_gens,
            sample_rate_hz=sample_rate_hz,
        )

        time.sleep(interrupt_sleep_s)

        # Turn 3: mid-lookup correction to May before 2 s update fires for June.
        inbound_seq, inbound_offset = _send_clip_ws(
            ws, spec.clips[2], turn_id="turn_0003",
            sample_rate_hz=sample_rate_hz, frame_bytes=frame_bytes,
            inbound_seq=inbound_seq, inbound_offset=inbound_offset,
        )
        _drain_ws_until(
            ws, lambda ev, _all: ev.get("type") == "playback.completed" and ev.get("turn_id") == "turn_0003",
            events=events, frames_by_gen=frames_by_gen, acked_gens=acked_gens,
            sample_rate_hz=sample_rate_hz,
        )

        # Turn 4: explicit consent (velora-emi-lost-ack-v1 -> pending, no confirmed ref spoken yet).
        inbound_seq, inbound_offset = _send_clip_ws(
            ws, spec.clips[3], turn_id="turn_0004",
            sample_rate_hz=sample_rate_hz, frame_bytes=frame_bytes,
            inbound_seq=inbound_seq, inbound_offset=inbound_offset,
        )
        _drain_ws_until(
            ws, lambda ev, _all: ev.get("type") == "playback.completed" and ev.get("turn_id") == "turn_0004",
            events=events, frames_by_gen=frames_by_gen, acked_gens=acked_gens,
            sample_rate_hz=sample_rate_hz,
        )

        # Turn 5: retry/confirm reconciles existing action_id -> DEMO-EMI-202605-001.
        inbound_seq, inbound_offset = _send_clip_ws(
            ws, spec.clips[4], turn_id="turn_0005",
            sample_rate_hz=sample_rate_hz, frame_bytes=frame_bytes,
            inbound_seq=inbound_seq, inbound_offset=inbound_offset,
        )
        _drain_ws_until(
            ws, lambda ev, _all: ev.get("type") == "playback.completed" and ev.get("turn_id") == "turn_0005",
            events=events, frames_by_gen=frames_by_gen, acked_gens=acked_gens,
            sample_rate_hz=sample_rate_hz,
        )

        ws.send_text(json.dumps({"type": "session.end", "request_id": f"end_{run_label}", "reason": "sprint_1_demo_complete"}))
        _drain_ws_until(
            ws, lambda ev, _all: ev.get("type") == "session.ended",
            events=events, frames_by_gen=frames_by_gen, acked_gens=acked_gens,
            sample_rate_hz=sample_rate_hz,
        )

    ended_ev = next(e for e in reversed(events) if e["type"] == "session.ended")
    superseded_evs = [e for e in events if e["type"] == "lookup.superseded"]
    suppressed_evs = [
        e for e in events
        if e["type"] == "lookup.update_suppressed" and e["payload"].get("lookup_generation") == 1
    ]
    june_updates = [
        e for e in events
        if e["type"] == "lookup.update_sent" and e["payload"].get("lookup_generation") == 1
    ]
    may_completed = [
        e for e in events
        if e["type"] == "lookup.completed" and e["payload"].get("month") == "2026-05"
    ]
    t4_reply = next(e for e in events if e["type"] == "llm.reply_text" and e["turn_id"] == "turn_0004")
    t5_reply = next(e for e in events if e["type"] == "llm.reply_text" and e["turn_id"] == "turn_0005")
    t5_tts = next(e for e in events if e["type"] == "tts.requested" and e["turn_id"] == "turn_0005")

    displayed_ref_list = _extract_refs(str(t5_reply["payload"].get("text", "")))
    spoken_ref_list = _extract_refs(str(t5_tts["payload"].get("spoken_text", "")))
    confirmed_ref = t5_reply["payload"].get("confirmed_demo_reference")

    assistant_texts = [
        str(e["payload"].get("text", ""))
        for e in events
        if e["type"] == "llm.reply_text"
    ]
    spoken_texts = [
        str(e["payload"].get("spoken_text", ""))
        for e in events
        if e["type"] == "tts.requested"
    ]
    stale_june_violations = _check_no_stale_june(assistant_texts + spoken_texts)
    policy_violations = [
        v
        for text in assistant_texts + spoken_texts
        for v in validate_reply_policy(text, confirmed_reference=confirmed_ref)
    ]

    speech_to_render_values = [
        float(e["payload"]["speech_end_to_first_rendered_audio_ms"])
        for e in events
        if e["type"] == "playback.started"
        and not str(e.get("turn_id", "")).endswith("_update")
        and isinstance(e["payload"].get("speech_end_to_first_rendered_audio_ms"), (int, float))
    ]
    onset_to_stop_values = [
        float(e["payload"]["onset_to_stop_ms"])
        for e in events
        if e["type"] == "interruption.takeover"
        and isinstance(e["payload"].get("onset_to_stop_ms"), (int, float))
    ]

    assertions = {
        "state_started_clean": initial_complaints == 0 and initial_writes == 0,
        "june_update_suppressed_before_2s": len(june_updates) == 0 and len(suppressed_evs) >= 1,
        "june_superseded_by_may": (
            len(superseded_evs) == 1
            and superseded_evs[0]["payload"]["superseded_generation"] == 1
            and superseded_evs[0]["payload"]["superseded_month"] == "2026-06"
            and superseded_evs[0]["payload"]["new_generation"] == 2
            and superseded_evs[0]["payload"]["new_month"] == "2026-05"
        ),
        "may_lookup_completed": len(may_completed) == 1,
        "turn_4_no_premature_ref": (
            t4_reply["payload"].get("confirmed_demo_reference") is None
            and not _extract_refs(str(t4_reply["payload"].get("text", "")))
        ),
        "single_complaint_confirmed": (
            len(dialogue.fixture_store.complaints) == 1
            and dialogue.fixture_store.write_count == 1
            and confirmed_ref == EXPECTED_DEMO_REF
        ),
        "spoken_matches_displayed_ref": (
            displayed_ref_list == [EXPECTED_DEMO_REF]
            and spoken_ref_list == [EXPECTED_DEMO_REF]
        ),
        "no_stale_june_guidance": len(stale_june_violations) == 0,
        "no_policy_violations": len(policy_violations) == 0,
        "active_month_is_may": ended_ev["payload"].get("active_month") == "2026-05",
    }

    return {
        "case_id": spec.case_id,
        "run_label": run_label,
        "language_code": spec.language_code,
        "session_id": session_id,
        "run_kind": run_kind,
        "run_warmth": run_warmth,
        "clock_mode": "system_clock_ws",
        "fixture_status": "Pass" if all(assertions.values()) else "Fail",
        "initial_complaint_count": initial_complaints,
        "final_complaint_count": len(dialogue.fixture_store.complaints),
        "complaint_write_count": dialogue.fixture_store.write_count,
        "active_month": ended_ev["payload"].get("active_month"),
        "looked_up_months": list(dialogue.state.looked_up_months),
        "superseded_months": list(dialogue.state.superseded_months),
        "confirmed_demo_reference": confirmed_ref,
        "displayed_reference_matches": displayed_ref_list,
        "spoken_reference_matches": spoken_ref_list,
        "t5_displayed_reply": str(t5_reply["payload"].get("text", "")),
        "t5_spoken_reply": str(t5_tts["payload"].get("spoken_text", "")),
        "stage_usage": dict(ended_ev["payload"].get("stage_usage") or {}),
        "speech_end_to_first_rendered_audio_ms": _summarize_latency(speech_to_render_values),
        "onset_to_stop_ms": _summarize_latency(onset_to_stop_values),
        "onset_to_stop_note": (
            "separate_metric_not_triggered_on_pre_2s_lookup_correction"
            if not onset_to_stop_values
            else "measured_separately_from_ordinary_response_latency"
        ),
        "event_count": len(events),
        "event_types_present": sorted({e["type"] for e in events}),
        "turn_trace_ids": {
            tid: next(e["trace_id"] for e in events if e.get("turn_id") == tid and e.get("trace_id"))
            for tid in sorted({str(e["turn_id"]) for e in events if e.get("turn_id")})
        },
        "stale_june_violations": stale_june_violations,
        "policy_violations": policy_violations,
        "assertions": assertions,
    }


async def _run_manual_stale_arrival_case(
    spec: MultilingualCaseSpec,
    *,
    sqlite_store: SQLiteEventStore,
    arrival_order: Literal["before_active_completed", "after_active_completed"] = "after_active_completed",
) -> dict[str, Any]:
    """Verify deterministic ManualClock late June arrival discarding for EN/HI/HX."""
    clock = ManualClock(start_monotonic_ms=1000.0)
    session_id = f"sess_t10_stale_{spec.language_code.lower()}_{arrival_order}"
    transport = _NoopTransport()
    bus = EventBus()
    bus.subscribe(SQLiteEventSink(sqlite_store))

    seq = 0

    def next_evt_id() -> str:
        nonlocal seq
        seq += 1
        return f"evt_{spec.language_code.lower()}_{seq:04d}"

    dialogue = ScriptedEMIDialogueAdapter(session_id=session_id, fixture_id=FIXTURE_ID_LOST_ACK)
    orch = CallOrchestrator(
        settings=Settings(chunk_pacing_ms=0, trace_ids_enabled=True),
        clock=clock,
        event_bus=bus,
        stt_adapter=MultiTurnFixtureSaarasV4STTAdapter(list(spec.clips), clock=clock),
        dialogue_adapter=dialogue,
        tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=120),
        session_id_factory=lambda: session_id,
        event_id_factory=next_evt_id,
        transport=transport,
    )
    started = await orch.start_session(
        SessionStartRequest(
            type="session.start",
            request_id=f"req_stale_{spec.language_code}",
            mode="fixture",
            recording_consent=False,
            audio=AudioFormatRequest(
                encoding="pcm_s16le", channels=1, sample_rate_hz=16_000, frame_ms=20
            ),
            providers=ProviderSelection(
                preset_id=PRESET_IN_FIXTURE_OFFLINE,
                dialogue_fixture_id=FIXTURE_ID_LOST_ACK,
                turn_mode="shared_vad",
                simulation_acknowledged=True,
                lookup_delay_ms=4000,
                slow_update_ms=2000,
            ),
            fixture_id=FIXTURE_ID_LOST_ACK,
        )
    )
    fmt: AudioFormat = started.audio_format
    inbound_seq = 0
    inbound_offset = 0
    frame_cursor = 0

    async def push_turn(idx: int, wait_audio: bool = True) -> None:
        nonlocal inbound_seq, inbound_offset, frame_cursor
        clip = spec.clips[idx]
        tid = f"turn_{idx + 1:04d}"
        await orch.start_turn(turn_id=tid)
        pcm = generate_synthetic_clip_pcm(clip, fmt.sample_rate_hz)
        for pos in range(0, len(pcm), fmt.bytes_per_frame):
            chunk = pcm[pos : min(len(pcm), pos + fmt.bytes_per_frame)]
            inbound_seq += 1
            flags = AudioFrameFlags.SYNTHETIC
            if pos + fmt.bytes_per_frame >= len(pcm):
                flags |= AudioFrameFlags.END_OF_STREAM
            frame = AudioFrame(
                direction=AudioDirection.INBOUND,
                sequence=inbound_seq,
                playback_generation=0,
                sample_offset=inbound_offset,
                payload=chunk,
                flags=flags,
            )
            await orch.push_inbound_audio(frame)
            inbound_offset += frame.sample_count
            clock.advance_ms(float(fmt.frame_ms))
        clock.advance_ms(10.0)
        await orch.end_turn(turn_id=tid, wait_for_audio=wait_audio)
        if wait_audio:
            new_frames = transport.outbound_frames[frame_cursor:]
            frame_cursor = len(transport.outbound_frames)
            if new_frames:
                total = sum(f.sample_count for f in new_frames)
                clock.advance_ms(20.0)
                await orch.acknowledge_playback(
                    PlaybackAckRequest(
                        type="playback.ack",
                        turn_id=tid,
                        playback_generation=new_frames[0].playback_generation,
                        rendered_sample_offset=total,
                        total_rendered_samples=total,
                        first_rendered=True,
                        is_complete=True,
                        client_monotonic_ms=clock.monotonic_ms(),
                    )
                )

    await push_turn(0, wait_audio=True)
    await push_turn(1, wait_audio=False)
    clock.advance_ms(800.0)
    await push_turn(2, wait_audio=False)
    if arrival_order == "before_active_completed":
        clock.advance_ms(300.0)
        await orch.deliver_lookup_result(lookup_generation=1, month="2026-06", wait_for_audio=True)
        clock.advance_ms(300.0)
        await orch.deliver_lookup_result(lookup_generation=2, month="2026-05", wait_for_audio=True)
    else:
        clock.advance_ms(300.0)
        await orch.deliver_lookup_result(lookup_generation=2, month="2026-05", wait_for_audio=True)
        clock.advance_ms(2000.0)
        await orch.deliver_lookup_result(lookup_generation=1, month="2026-06", wait_for_audio=True)
    # Ack May reply playback.
    new_frames = transport.outbound_frames[frame_cursor:]
    frame_cursor = len(transport.outbound_frames)
    if new_frames:
        total = sum(f.sample_count for f in new_frames)
        clock.advance_ms(20.0)
        await orch.acknowledge_playback(
            PlaybackAckRequest(
                type="playback.ack",
                turn_id="turn_0003",
                playback_generation=new_frames[0].playback_generation,
                rendered_sample_offset=total,
                total_rendered_samples=total,
                first_rendered=True,
                is_complete=True,
                client_monotonic_ms=clock.monotonic_ms(),
            )
        )
    await push_turn(3, wait_audio=True)
    await push_turn(4, wait_audio=True)
    clock.advance_ms(20.0)
    await orch.end_session(reason="stale_arrival_check_complete")

    events = bus.history
    stale_evs = [e for e in events if e.type == "lookup.stale_result_discarded"]
    return {
        "case_id": spec.case_id,
        "session_id": session_id,
        "clock_mode": "manual_clock_late_arrival",
        "arrival_order": arrival_order,
        "stale_discarded_count": len(stale_evs),
        "stale_discarded_before_state": bool(
            stale_evs and stale_evs[0].payload.get("discarded_before_dialogue_state") is True
        ),
        "stale_month": stale_evs[0].payload.get("month") if stale_evs else None,
        "stale_generation": stale_evs[0].payload.get("lookup_generation") if stale_evs else None,
        "active_month": orch.active_month,
        "complaint_count": len(dialogue.fixture_store.complaints),
        "complaint_write_count": dialogue.fixture_store.write_count,
        "looked_up_months": list(dialogue.state.looked_up_months),
        "superseded_months": list(dialogue.state.superseded_months),
        "turn_2_trace_id": next((e.trace_id for e in events if e.turn_id == "turn_0002"), None),
        "turn_3_trace_id": next((e.trace_id for e in events if e.turn_id == "turn_0003"), None),
        "turn_5_trace_id": next((e.trace_id for e in events if e.turn_id == "turn_0005"), None),
    }


def _reconcile_traces(
    client: TestClient,
    collector: _LoopbackOTLPStub,
    exporter: PhoenixExporter,
    session_ids: list[str],
    *,
    forbidden_values: list[str],
) -> dict[str, Any]:
    flush_1 = exporter.flush_sync(ignore_backoff=True, limit=200)
    raw_count_after_flush_1 = len(collector.received_raw)
    flush_2 = exporter.flush_sync(ignore_backoff=True, limit=200)
    raw_count_after_flush_2 = len(collector.received_raw)
    health = client.get("/api/observability/health", headers={"Origin": ALLOWED_ORIGIN}).json()

    spans_by_trace = collector.spans_by_trace()
    session_checks: dict[str, Any] = {}
    duplicate_tool_spans = 0
    span_id_mismatches = 0
    tool_kind_mismatches = 0

    for sid in session_ids:
        detail = client.get(f"/api/observability/sessions/{sid}", headers={"Origin": ALLOWED_ORIGIN}).json()
        turn_results: list[dict[str, Any]] = []
        for turn in detail["turns"]:
            tid = turn["turn_id"]
            wf = client.get(
                f"/api/observability/sessions/{sid}/turns/{tid}",
                headers={"Origin": ALLOWED_ORIGIN},
            ).json()
            trace_id = wf["trace_id"]
            api_span_ids = {s["span_id"] for s in wf["spans"]}
            otlp_spans = spans_by_trace.get(trace_id, [])
            otlp_span_ids = {s["spanId"] for s in otlp_spans}
            ids_match = api_span_ids == otlp_span_ids and len(otlp_span_ids) > 0
            if not ids_match:
                span_id_mismatches += 1

            # Verify standalone tool.outcome events map to TOOL kind with zero duplicate spans.
            standalone_tool_ev_ids = [
                s["event_id"]
                for s in wf["spans"]
                if s["type"] == "tool.outcome" and s["event_id"] is not None
            ]
            if len(standalone_tool_ev_ids) != len(set(standalone_tool_ev_ids)):
                duplicate_tool_spans += 1
            for sp in wf["spans"]:
                if sp["type"] == "tool.outcome" and sp["openinference_kind"] != "TOOL":
                    tool_kind_mismatches += 1

            turn_results.append(
                {
                    "turn_id": tid,
                    "trace_id": trace_id,
                    "export_status": wf["export_status"],
                    "span_count": len(wf["spans"]),
                    "otlp_span_ids_match": ids_match,
                    "tool_span_count": sum(1 for s in wf["spans"] if s["type"] == "tool.outcome"),
                    "span_types": [s["type"] for s in wf["spans"] if not s["is_root"]],
                }
            )
        session_checks[sid] = {
            "event_count": detail["session"]["event_count"],
            "turns": turn_results,
        }

    # Check exported OTLP JSON and HTTP responses for any secret/OTP leakage.
    combined_otlp = "\n".join(collector.received_raw)
    leaked_values = [val for val in forbidden_values if val and val in combined_otlp]

    return {
        "flush_1": flush_1,
        "flush_2_repeat": flush_2,
        "zero_duplicates_on_repeat_flush": (
            flush_2 == {"attempted": 0, "exported": 0, "failed": 0}
            and raw_count_after_flush_2 == raw_count_after_flush_1
        ),
        "collector_batches": raw_count_after_flush_1,
        "observability_health_status": health["status"],
        "pending_count": health["pending_count"],
        "exported_count": health["exported_count"],
        "failed_count": health["failed_count"],
        "span_id_mismatches": span_id_mismatches,
        "duplicate_tool_spans": duplicate_tool_spans,
        "tool_kind_mismatches": tool_kind_mismatches,
        "leaked_forbidden_values": leaked_values,
        "sessions": session_checks,
    }


def _run_replay_comparisons(client: TestClient) -> dict[str, Any]:
    pairs = [
        ("paraphrase", PROMPT_VARIANT_PRODUCTION, PROMPT_VARIANT_CONCISE_PARAPHRASE),
        ("wrong_month_control", PROMPT_VARIANT_PRODUCTION, PROMPT_VARIANT_WRONG_MONTH_CONTROL),
    ]
    results: list[dict[str, Any]] = []
    for spec in MULTILINGUAL_CASE_SPECS:
        for pair_name, prompt_a, prompt_b in pairs:
            ab = client.post(
                "/api/replay/compare",
                headers={"Origin": ALLOWED_ORIGIN},
                json={
                    "snapshot_id": spec.snapshot_id,
                    "prompt_a": prompt_a,
                    "prompt_b": prompt_b,
                    "run_mode": "fixture",
                    "execution_order": "a_then_b",
                },
            )
            ba = client.post(
                "/api/replay/compare",
                headers={"Origin": ALLOWED_ORIGIN},
                json={
                    "snapshot_id": spec.snapshot_id,
                    "prompt_a": prompt_a,
                    "prompt_b": prompt_b,
                    "run_mode": "fixture",
                    "execution_order": "b_then_a",
                },
            )
            assert ab.status_code == 200 and ba.status_code == 200
            ab_json = ab.json()
            ba_json = ba.json()
            order_invariant = (
                ab_json["first_divergence"] == ba_json["first_divergence"]
                and ab_json["run_a"]["tool_calls"] == ba_json["run_a"]["tool_calls"]
                and ab_json["run_b"]["tool_calls"] == ba_json["run_b"]["tool_calls"]
                and ab_json["run_a"]["reply_text"] == ba_json["run_a"]["reply_text"]
                and ab_json["run_b"]["reply_text"] == ba_json["run_b"]["reply_text"]
            )
            results.append(
                {
                    "language_code": spec.language_code,
                    "snapshot_id": spec.snapshot_id,
                    "pair": pair_name,
                    "prompt_a": prompt_a,
                    "prompt_b": prompt_b,
                    "run_mode": "fixture",
                    "sample_count": 2,
                    "first_divergence_type": ab_json["first_divergence"]["type"],
                    "first_divergence_stage": ab_json["first_divergence"]["stage"],
                    "first_divergence_detail": ab_json["first_divergence"]["detail"],
                    "behavior_match": ab_json["behavior_match"],
                    "behavior_passed": ab_json["behavior_passed"],
                    "wording_differs": ab_json["wording_differs"],
                    "order_reversal_invariant": order_invariant,
                    "elapsed_ms_a": _summarize_latency(
                        [ab_json["run_a"]["elapsed_ms"], ba_json["run_a"]["elapsed_ms"]]
                    ),
                    "elapsed_ms_b": _summarize_latency(
                        [ab_json["run_b"]["elapsed_ms"], ba_json["run_b"]["elapsed_ms"]]
                    ),
                    "estimated_stage_usage_a": ab_json["run_a"].get("estimated_stage_usage"),
                    "estimated_stage_usage_b": ab_json["run_b"].get("estimated_stage_usage"),
                }
            )

    # Probe live replay explicitly (must block honestly when SARVAM_API_KEY is absent).
    live_probe_resp = client.post(
        "/api/replay/compare",
        headers={"Origin": ALLOWED_ORIGIN},
        json={
            "snapshot_id": DEMO_SNAPSHOT_EN_ID,
            "prompt_a": PROMPT_VARIANT_PRODUCTION,
            "prompt_b": PROMPT_VARIANT_CONCISE_PARAPHRASE,
            "run_mode": "live",
        },
    )
    live_probe_body = live_probe_resp.json()
    return {
        "fixture_comparisons": results,
        "live_comparison_probe": {
            "http_status": live_probe_resp.status_code,
            "status": live_probe_body.get("status"),
            "code": live_probe_body.get("code"),
            "mistral_authorizes_sarvam": live_probe_body.get("mistral_authorizes_sarvam"),
            "message": live_probe_body.get("message"),
        },
    }


def run_sprint_1_demo(
    *,
    lookup_delay_ms: int = 2400,
    slow_update_ms: int = 2000,
    interrupt_sleep_s: float = 0.15,
) -> dict[str, Any]:
    """Run the full repeatable Sprint 1 multilingual demo and return structured redacted evidence."""
    sarvam_present = bool(load_sarvam_api_key())
    mistral_present = bool(os.getenv("MISTRAL_KEY", "").strip())
    # Never print or retain raw secret values; record presence check only for leak verification.
    forbidden_values = [
        val
        for val in (
            os.getenv("MISTRAL_KEY", "").strip(),
            os.getenv("SARVAM_API_KEY", "").strip(),
            os.getenv("SARVAM_KEY", "").strip(),
        )
        if len(val) >= 6
    ]

    collector = _LoopbackOTLPStub()
    collector.start()

    try:
        with tempfile.TemporaryDirectory(prefix="caller-agent-sprint1-") as tmpdir:
            tmp_path = Path(tmpdir)
            obs_db = tmp_path / "sprint1_obs.sqlite3"
            replay_db = tmp_path / "sprint1_replay.sqlite3"

            settings = Settings(
                chunk_pacing_ms=0,
                observability_db_path=str(obs_db),
                replay_db_path=str(replay_db),
                phoenix_collector_url=collector.base_url,
                phoenix_export_enabled=True,
                phoenix_auto_start=False,
                trace_ids_enabled=True,
                provider_availability=ProviderAvailability(
                    mistral_key_present=mistral_present,
                    sarvam_key_present=sarvam_present,
                    external_calls_enabled=sarvam_present,
                    mistral_authorizes_sarvam=False,
                ),
            )
            event_bus = EventBus()
            warmth_tracker = WarmthTracker()
            created_dialogues: list[ScriptedEMIDialogueAdapter] = []
            case_clip_queue: list[tuple[str, tuple[FixtureClip, ...]]] = []
            run_counter = 0

            def orchestrator_factory() -> CallOrchestrator:
                nonlocal run_counter
                run_counter += 1
                label, clips = case_clip_queue.pop(0)
                sid = f"sess_t10_{run_counter:02d}_{label}"
                dialogue = ScriptedEMIDialogueAdapter(
                    session_id=sid,
                    fixture_id=FIXTURE_ID_LOST_ACK,
                )
                created_dialogues.append(dialogue)
                return CallOrchestrator(
                    settings=settings,
                    event_bus=event_bus,
                    stt_adapter=MultiTurnFixtureSaarasV4STTAdapter(list(clips)),
                    dialogue_adapter=dialogue,
                    tts_adapter=FixtureBulbulV4TTSAdapter(duration_ms=80),
                    session_id_factory=lambda: sid,
                    warmth_tracker=warmth_tracker,
                )

            app = create_app(
                settings=settings,
                event_bus=event_bus,
                orchestrator_factory=orchestrator_factory,
            )

            with TestClient(app) as client:
                health_resp = client.get("/api/health", headers={"Origin": ALLOWED_ORIGIN}).json()
                presets_resp = client.get("/api/voice/presets", headers={"Origin": ALLOWED_ORIGIN}).json()
                replay_prompts_resp = client.get("/api/replay/prompts", headers={"Origin": ALLOWED_ORIGIN}).json()

                # Queue EN (cold), HI (warm), HX (warm), and repeat EN (warm state-isolation proof).
                ws_plan: list[tuple[MultilingualCaseSpec, str]] = [
                    (MULTILINGUAL_CASE_SPECS[0], "en_cold"),
                    (MULTILINGUAL_CASE_SPECS[1], "hi_warm"),
                    (MULTILINGUAL_CASE_SPECS[2], "hx_warm"),
                    (MULTILINGUAL_CASE_SPECS[0], "en_repeat_isolation"),
                ]
                ws_results: list[dict[str, Any]] = []
                for spec, run_label in ws_plan:
                    case_clip_queue.append((run_label, spec.clips))
                    ws_results.append(
                        _run_ws_case(
                            client,
                            spec,
                            run_label=run_label,
                            created_dialogues=created_dialogues,
                            lookup_delay_ms=lookup_delay_ms,
                            slow_update_ms=slow_update_ms,
                            interrupt_sleep_s=interrupt_sleep_s,
                        )
                    )

                # Deterministic ManualClock late-arrival verification (both arrival orders checked on EN, after on HI/HX).
                store: SQLiteEventStore = app.state.sqlite_store
                stale_results = [
                    asyncio.run(
                        _run_manual_stale_arrival_case(
                            MULTILINGUAL_CASE_SPECS[0],
                            sqlite_store=store,
                            arrival_order="before_active_completed",
                        )
                    ),
                    asyncio.run(
                        _run_manual_stale_arrival_case(
                            MULTILINGUAL_CASE_SPECS[0],
                            sqlite_store=store,
                            arrival_order="after_active_completed",
                        )
                    ),
                    asyncio.run(
                        _run_manual_stale_arrival_case(
                            MULTILINGUAL_CASE_SPECS[1],
                            sqlite_store=store,
                            arrival_order="after_active_completed",
                        )
                    ),
                    asyncio.run(
                        _run_manual_stale_arrival_case(
                            MULTILINGUAL_CASE_SPECS[2],
                            sqlite_store=store,
                            arrival_order="after_active_completed",
                        )
                    ),
                ]

                all_session_ids = [r["session_id"] for r in ws_results] + [
                    r["session_id"] for r in stale_results
                ]
                exporter: PhoenixExporter = app.state.phoenix_exporter
                trace_reconciliation = _reconcile_traces(
                    client, collector, exporter, all_session_ids, forbidden_values=forbidden_values
                )
                replay_report = _run_replay_comparisons(client)

            # Verify raw SQLite bytes contain zero forbidden secret values.
            for db_file in (obs_db, replay_db):
                if db_file.exists():
                    blob = db_file.read_bytes().decode("latin-1", errors="ignore")
                    for secret in forbidden_values:
                        if secret in blob:
                            trace_reconciliation["leaked_forbidden_values"].append(f"db:{db_file.name}")

        # Verify strict state isolation between initial EN run and repeated EN run.
        first_en = ws_results[0]
        repeat_en = ws_results[3]
        state_isolation = {
            "distinct_session_ids": first_en["session_id"] != repeat_en["session_id"],
            "distinct_trace_ids": set(first_en["turn_trace_ids"].values()).isdisjoint(
                set(repeat_en["turn_trace_ids"].values())
            ),
            "repeat_started_at_zero_complaints": repeat_en["initial_complaint_count"] == 0,
            "repeat_created_single_complaint": (
                repeat_en["final_complaint_count"] == 1
                and repeat_en["complaint_write_count"] == 1
                and repeat_en["confirmed_demo_reference"] == EXPECTED_DEMO_REF
            ),
            "cold_then_warm_separation": (
                first_en["run_warmth"] == "cold" and repeat_en["run_warmth"] == "warm"
            ),
        }

        live_blocker_reason = (
            "SARVAM_API_KEY missing on backend (MISTRAL_KEY cannot authenticate Sarvam); "
            "physical Windows mic/speaker validation and fluent human language review pending."
            if not sarvam_present
            else "Physical Windows mic/speaker validation and fluent human language review still required."
        )
        cold_latencies = [
            v for r in ws_results if r["run_warmth"] == "cold"
            for v in r["speech_end_to_first_rendered_audio_ms"]["values_ms"]
        ]
        warm_latencies = [
            v for r in ws_results if r["run_warmth"] == "warm"
            for v in r["speech_end_to_first_rendered_audio_ms"]["values_ms"]
        ]

        return {
            "run_kind": "fixture",
            "live_qualification_status": "Blocked",
            "live_blocker": live_blocker_reason,
            "language_review": "Pending fluent human review of live audio",
            "versions": {
                "prompt_version": PROMPT_VERSION,
                "tool_schema_version": TOOL_SCHEMA_VERSION,
                "knowledge_version": KNOWLEDGE_VERSION,
                "fixture_revision": FIXTURE_REVISION,
                "fixture_id": FIXTURE_ID_LOST_ACK,
                "preset_id": PRESET_IN_FIXTURE_OFFLINE,
                "stt_model": "saaras:v4-fixture",
                "llm_model": "scripted-emi-local",
                "tts_model": "bulbul:v4-flash-fixture",
            },
            "readiness": {
                "backend_status": health_resp.get("status"),
                "sarvam_key_present": sarvam_present,
                "mistral_key_present": mistral_present,
                "mistral_authorizes_sarvam": False,
                "in_fixture_offline_ready": any(
                    p["preset_id"] == PRESET_IN_FIXTURE_OFFLINE and p["ready"]
                    for p in presets_resp.get("presets", [])
                ),
                "in_sarvam_live_ready": any(
                    p["preset_id"] == "in-sarvam-live" and p["ready"]
                    for p in presets_resp.get("presets", [])
                ),
                "replay_audio_supported": replay_prompts_resp.get("audio_supported"),
            },
            "ws_fixture_runs": ws_results,
            "manual_clock_stale_arrival_runs": stale_results,
            "state_isolation": state_isolation,
            "latency_summary": {
                "metric": "speech_end_to_first_rendered_audio_ms (descriptive only; separate from onset_to_stop_ms)",
                "cold": _summarize_latency(cold_latencies),
                "warm": _summarize_latency(warm_latencies),
                "onset_to_stop_ms": _summarize_latency([]),
            },
            "trace_reconciliation": trace_reconciliation,
            "replay_comparisons": replay_report,
        }
    finally:
        collector.stop()


def _format_human_summary(report: dict[str, Any]) -> str:
    lines: list[str] = [
        "=== Velora Finserve Caller-Agent · Sprint 1 Demo Report (Ticket #10) ===",
        f"Run kind         : {report['run_kind']} (offline local loopback; zero cloud calls)",
        f"Live IN status   : {report['live_qualification_status']} — {report['live_blocker']}",
        f"Language review  : {report['language_review']}",
        f"Versions         : prompt={report['versions']['prompt_version']} "
        f"tools={report['versions']['tool_schema_version']} "
        f"knowledge={report['versions']['knowledge_version']} "
        f"fixture={report['versions']['fixture_revision']}",
        "",
        "--- Real /ws/call Fixture Runs (SystemClock) ---",
    ]
    for r in report["ws_fixture_runs"]:
        lines.append(
            f"  [{r['fixture_status']}] {r['case_id']} ({r['run_label']}) | "
            f"session={r['session_id']} | warmth={r['run_warmth']} | "
            f"month={r['active_month']} | superseded={r['superseded_months']} | "
            f"complaints={r['final_complaint_count']} (writes={r['complaint_write_count']}) | "
            f"ref={r['confirmed_demo_reference']} | "
            f"t5_trace={r['turn_trace_ids'].get('turn_0005')} | "
            f"speech_to_render_median={r['speech_end_to_first_rendered_audio_ms']['median_ms']} ms "
            f"(n={r['speech_end_to_first_rendered_audio_ms']['count']})"
        )
    lines.append("")
    lines.append("--- ManualClock Late-Arrival Stale-Discard Runs ---")
    for r in report["manual_clock_stale_arrival_runs"]:
        lines.append(
            f"  {r['case_id']} ({r['arrival_order']}) | session={r['session_id']} | "
            f"stale_discarded={r['stale_discarded_count']} | "
            f"before_state={r['stale_discarded_before_state']} | "
            f"month={r['active_month']} | complaints={r['complaint_count']} | "
            f"t2_trace={r['turn_2_trace_id']}"
        )
    tr = report["trace_reconciliation"]
    lines.extend(
        [
            "",
            "--- State Isolation & OTLP/Phoenix Reconciliation ---",
            f"  State isolation        : {report['state_isolation']}",
            f"  Phoenix health/pending : {tr['observability_health_status']} / pending={tr['pending_count']} / exported={tr['exported_count']} / failed={tr['failed_count']}",
            f"  Zero duplicate flush   : {tr['zero_duplicates_on_repeat_flush']}",
            f"  Span ID mismatches     : {tr['span_id_mismatches']} | dup TOOL spans={tr['duplicate_tool_spans']} | tool kind mismatches={tr['tool_kind_mismatches']}",
            f"  Leaked secrets         : {tr['leaked_forbidden_values']}",
            "",
            "--- Two-Prompt Replay Comparisons (/api/replay/compare) ---",
        ]
    )
    for c in report["replay_comparisons"]["fixture_comparisons"]:
        lines.append(
            f"  [{c['language_code']}] {c['pair']} (fixture, n={c['sample_count']}): "
            f"divergence={c['first_divergence_type']} ({c['first_divergence_stage']}) | "
            f"behavior_passed={c['behavior_passed']} | order_invariant={c['order_reversal_invariant']} | "
            f"elapsed_a_med={c['elapsed_ms_a']['median_ms']} ms / elapsed_b_med={c['elapsed_ms_b']['median_ms']} ms | "
            f"tts_chars_a={c['estimated_stage_usage_a']['tts_char_count']} / b={c['estimated_stage_usage_b']['tts_char_count']}"
        )
    lp = report["replay_comparisons"]["live_comparison_probe"]
    lines.append(
        f"  [LIVE PROBE] http={lp['http_status']} status={lp['status']} "
        f"code={lp['code']} mistral_authorizes_sarvam={lp['mistral_authorizes_sarvam']}"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the repeatable Sprint 1 multilingual demo.")
    parser.add_argument("--json", action="store_true", help="Print full JSON report instead of text summary.")
    parser.add_argument("--output", type=Path, default=None, help="Optional file path to write JSON report.")
    args = parser.parse_args(argv)

    report = run_sprint_1_demo()
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(_format_human_summary(report))

    tr = report["trace_reconciliation"]
    ok = (
        all(r["fixture_status"] == "Pass" for r in report["ws_fixture_runs"])
        and all(
            r["stale_discarded_count"] == 1
            and r["stale_discarded_before_state"]
            and r["active_month"] == "2026-05"
            and r["complaint_count"] == 1
            for r in report["manual_clock_stale_arrival_runs"]
        )
        and all(report["state_isolation"].values())
        and tr["zero_duplicates_on_repeat_flush"]
        and tr["span_id_mismatches"] == 0
        and tr["duplicate_tool_spans"] == 0
        and tr["tool_kind_mismatches"] == 0
        and tr["leaked_forbidden_values"] == []
        and all(
            c["order_reversal_invariant"]
            for c in report["replay_comparisons"]["fixture_comparisons"]
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
