# Public Call Contract & Wave 2 Extension Boundaries

This document defines the working Ticket #1 call interface and exact producer/consumer boundaries for Tickets **#2 (STT Saaras v4)**, **#3 (TTS Bulbul v4 Flash)**, **#4 (LLM Sarvam 105B EMI dispute)**, and **#5 (SQLite + Arize Phoenix)**.

All paths work offline with zero credentials using the default canned adapters and `DeterministicCallDriver`.

## 1. Binary Audio Frame Format (`CA01` v1)

Shared verbatim between `backend/app/contracts/audio_frame.py` and `frontend/src/contracts/audioFrame.ts`.

| Offset | Size | Type | Field | Notes |
|---|---|---|---|---|
| 0 | 4 | ASCII `4s` | `magic` | Literal `"CA01"` |
| 4 | 1 | `uint8` | `version` | `1` |
| 5 | 1 | `uint8` | `direction` | `1` = inbound (caller → server), `2` = outbound (server → caller) |
| 6 | 2 | `uint16` LE | `flags` | Bit `0x01` = `END_OF_STREAM`, bit `0x02` = `SYNTHETIC` |
| 8 | 4 | `uint32` LE | `sequence` | Monotonic per direction per session, starting at `1` |
| 12 | 4 | `uint32` LE | `playback_generation` | `0` for inbound; `>= 1` for outbound replies (incremented per reply and retired on cancel) |
| 16 | 8 | `uint64` LE | `sample_offset` | 0-based sample index (`inbound`: session-monotonic; `outbound`: generation-local) |
| 24 | N | bytes | `payload` | Raw `pcm_s16le` mono samples (`N % 2 == 0`) |

Default negotiated format on `session.start`:
- `encoding`: `"pcm_s16le"` (only supported encoding in v1)
- `channels`: `1`
- `sample_rate_hz`: `16000` (also accepts `24000`)
- `frame_ms`: `20` (also accepts `10` or `40`)

Unsupported audio formats and `recording_consent: true` are rejected explicitly without silent substitution.

## 2. WebSocket Control Messages (`/ws/call`)

Origin validation runs before `websocket.accept()`. Non-loopback or missing `Origin` closes with code `1008`.
If a live session is already active, a second `session.start` receives `{ "type": "session.rejected", "code": "session_already_active", ... }` and closes with code `4409`.

| Direction | `type` | Key fields |
|---|---|---|
| Client → Server | `session.start` | `request_id`, `mode` (`live`/`fixture`), `recording_consent` (`false`), `audio`, `providers`, `fixture_id` |
| Client → Server | `turn.start` | `request_id`, `turn_id?` |
| Client → Server | `turn.text` | `request_id`, `turn_id?`, `text` (direct text turn for #4 EMI flow) |
| Client → Server | `turn.end` | `request_id`, `turn_id?`, `text?` (triggers STT finalize → Dialogue → TTS) |
| Client → Server | `playback.ack` | `turn_id`, `playback_generation`, `rendered_sample_offset`, `total_rendered_samples`, `first_rendered`, `is_complete`, `client_monotonic_ms` |
| Client → Server | `playback.cancel` | `request_id`, `playback_generation?`, `reason` |
| Client → Server | `clock.sync` | `sync_id`, `client_monotonic_ms` |
| Client → Server | `event.ack` | `last_sequence` (anchor for #5 / A18 reconnect) |
| Client → Server | `session.end` | `request_id`, `reason` |

## 3. Canonical `CallEvent` Envelope

Every server event emitted by `CallOrchestrator` (over WebSocket and to `EventBus` subscribers) uses this shape:

```json
{
  "event_id": "evt_fix_0001",
  "session_id": "sess_fixture_0001",
  "sequence": 1,
  "turn_id": null,
  "parent_event_id": null,
  "monotonic_offset_ms": 0.0,
  "wall_time_iso": "2026-12-23T12:00:00.000Z",
  "source": "orchestrator",
  "type": "session.started",
  "evidence_type": "observed",
  "config_generation": 1,
  "playback_generation": 0,
  "language": null,
  "trace_id": null,
  "span_id": null,
  "payload": {}
}
```

All `payload` dicts pass through `app.redaction.redact_payload` before publishing or sending over WebSocket (scrubbing secrets, Bearer tokens, OTP/PIN values, long account-like digit runs, and binary bytes).

## 4. Producer / Consumer Boundaries for Tickets #2–#5

| Ticket | Dedicated Module Ownership | Consumes | Produces |
|---|---|---|---|
| **#2 STT (Saaras v4)** | `backend/app/adapters/stt/saaras_v4.py`, `frontend/src/features/transcript/` | `AudioFormat` and inbound PCM bytes via `STTAdapter.start_turn / push_audio / end_turn / cancel` | `TranscriptResult` → emitted as `stt.partial` (`evidence_type: "inferred"`) and `stt.final` (`evidence_type: "observed"` or `"unavailable"`) |
| **#3 TTS (Bulbul v4 Flash)** | `backend/app/adapters/tts/bulbul_v4.py`, `frontend/src/features/playback/` | `reply_text`, `AudioFormat`, `language` via `TTSAdapter.synthesize / cancel`; browser `playback.ack` | `SynthesizedAudioChunk` streamed as outbound `CA01` frames with `playback_generation` → `tts.audio_started`, `tts.audio_completed`, `playback.started`, `playback.progress`, `playback.completed`, `playback.cancelled` |
| **#4 LLM (Sarvam 105B EMI)** | `backend/app/adapters/dialogue/sarvam_105b.py` + `tools/` + `prompts/`, `frontend/src/features/dialogue/` | `DialogueTurnContext` (`session_id`, `turn_id`, `user_text`, `language`) from `turn.input_text` or `stt.final` | `DialogueReply` (`text`, `prompt_version`, `active_month`, `tool_events`) → emitted as `llm.reply_text` |
| **#5 SQLite + Phoenix** | `backend/app/observability/sqlite_sink.py`, `phoenix_exporter.py`, `frontend/src/features/inspector/` | Read-only ordered `CallEvent` stream via `EventBus.subscribe(EventSink)` | Durable SQLite history + async redacted OpenTelemetry/OpenInference export without disrupting live call flow |

Core shared interfaces live in:
- `backend/app/adapters/protocols.py`
- `backend/app/contracts/`
- `backend/app/observability/event_bus.py`
- `backend/app/orchestrator/session_manager.py`
- `frontend/src/features/extensionSlots.ts`

## 5. Passing Deterministic Example

A full verified fixture run produced by `DeterministicCallDriver` (using `ManualClock` and zero external requests) is stored at:
[`backend/app/fixtures/examples/canned_call_sample.json`](../backend/app/fixtures/examples/canned_call_sample.json)

Verified by `backend/tests/test_deterministic_driver.py`, which asserts:
- Socket connections are blocked (`socket.create_connection` and `socket.socket.connect` raise `AssertionError`).
- Every event shares `session_id: "sess_fixture_0001"` with sequences `1..N` and non-decreasing `monotonic_offset_ms`.
- `turn.started`, `stt.partial`, `turn.ended`, `stt.final`, `llm.reply_text`, `tts.audio_started`, `tts.audio_completed`, `playback.started` (first rendered sample), `playback.completed`, and `session.ended` share valid `turn_id` / `parent_event_id` links.
- No raw audio bytes or secret keys appear in the serialized output.
