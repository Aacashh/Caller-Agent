# Sprint 1 Repeatable Demo Runbook (Ticket #10)

Repeat the integrated Velora Finserve Caller-Agent local demo across English (`EMI-EN-IN`), Hindi (`EMI-HI-IN`), and Hinglish (`EMI-HX-IN`), inspect waterfall and OTLP/Phoenix traces, and run a two-prompt comparison.

> **Simulation & honesty boundary:** Local simulation with synthetic borrower data only (`synth-aarav-01`). Offline fixture runs never count as live `IN` passes. Live `IN` calls remain **Blocked** unless `SARVAM_API_KEY` is configured on the backend, real Windows microphone/speaker audio is confirmed, and a fluent human reviewer checks audible output.

Related docs: [Specification](../SPEC.md) · [Acceptance Matrix](../ACCEPTANCE.md) · [Call Contract](call-contract.md) · [README](../README.md)

## 1. Prerequisites & Backend-Only `.env` Setup

Requires Windows PowerShell 5.1+, Python 3.12, [`uv`](https://docs.astral.sh/uv/), and Node.js (`npm`).

Install dependencies once:

```powershell
uv sync --project backend --python 3.12
npm --prefix frontend install
```

Optional `.env` configuration (copy `.env.example` to `.env`; `.env` is ignored by Git):

- `MISTRAL_KEY` — present in the original workspace for future Mistral work only. **`MISTRAL_KEY` cannot authenticate Sarvam APIs** (`mistral_authorizes_sarvam: false`).
- `SARVAM_API_KEY` — required **strictly on the backend** for live `IN` calls (`saaras-v4`, `sarvam-105b-conversations`, `bulbul-v4-flash`) and `run_mode="live"` replay comparisons. Never expose keys in browser bundles, logs, traces, issues, or handoffs.
- `CALLER_AGENT_DB_PATH` — defaults to ignored `backend/data/caller_agent.sqlite3`.
- `CALLER_AGENT_REPLAY_DB_PATH` — defaults to ignored `backend/data/replay_snapshots.sqlite3`.
- `PHOENIX_COLLECTOR_ENDPOINT` — defaults to loopback `http://127.0.0.1:6006` (non-loopback URLs are rejected).

## 2. Startup & Readiness Checks

Launch both FastAPI (`127.0.0.1:8000`) and Vite (`127.0.0.1:5173`) with one command:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-dev.ps1
```

Optional local Arize Phoenix (only if `arize-phoenix` is installed in the Python environment; not required for offline demo runs):

```powershell
uv run --project backend phoenix serve --host 127.0.0.1 --port 6006
```

Verify readiness before starting a call:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod http://127.0.0.1:8000/api/voice/presets
Invoke-RestMethod http://127.0.0.1:8000/api/observability/health
Invoke-RestMethod http://127.0.0.1:8000/api/replay/prompts
Invoke-WebRequest http://127.0.0.1:5173/pcm-worklet-processor.js -UseBasicParsing | Select-Object StatusCode
```

Expected offline checks (without `SARVAM_API_KEY`):

- `/api/health`: `status: "ok"`, `audio_transient: true`, `providers.sarvam_key_present: false`, `providers.mistral_authorizes_sarvam: false`.
- `/api/voice/presets`: `in-fixture-offline` is `ready: true`; `in-sarvam-live` is `ready: false` (`missing_sarvam_api_key`).
- `/api/observability/health`: `db_enabled: true`; `collector_reachable: false` and `status: "unavailable"` or `"pending"` when Phoenix is stopped (buffering locally without stalling calls).
- `/api/replay/prompts`: 3 prompts (`emi-support-v1`, `emi-support-v1-concise-paraphrase`, `emi-support-v1-wrong-month-control`), `audio_supported: false`, `live` run mode `ready: false`.

## 3. Running the Demo

### A. Automated repeatable offline suite (zero dirty DB files)

Runs `EMI-EN-IN` (`cold`), `EMI-HI-IN` (`warm`), `EMI-HX-IN` (`warm`), and a repeat fresh-session `EMI-EN-IN` state-isolation check over the real `/ws/call` WebSocket (`SystemClock`, `lookup_delay_ms=2400`, `slow_update_ms=2000`), plus deterministic `ManualClock` late-arrival stale-discard runs, loopback OTLP/HTTP trace reconciliation, and two-prompt `/api/replay/compare` runs (using a temporary SQLite directory and loopback OTLP stub):

```powershell
uv run --project backend python -m app.fixtures.sprint_demo_runner
```

Write full JSON evidence to a temporary file outside Git if needed:

```powershell
uv run --project backend python -m app.fixtures.sprint_demo_runner --json --output "$env:TEMP\sprint1_report.json"
```

### B. Manual browser + real Windows microphone/speaker walkthrough

Open `http://127.0.0.1:5173` after running `.\scripts\start-dev.ps1`:

1. Confirm **Backend OK**, select **IN · Offline Fixture (`in-fixture-offline`)**, check the **simulation disclosure** box, select dialogue fixture **`velora-emi-lost-ack-v1`**, set Turn Mode to **`shared_vad`**, and set **Lookup Delay = `4000` ms** / **Slow Update = `2000` ms**.
2. Click **Start Call**, allow microphone access, and confirm rendered playback works.
3. Repeat the 5-turn flow once per language (clicking **Hang Up** between runs to start a fresh isolated session each time):

| Case | Turn 1 (verify) | Turn 2 (slow June lookup) | Turn 3 (correct before 2 s) | Turn 4 (consent — lost ack) | Turn 5 (retry reconciliation) |
|---|---|---|---|---|---|
| `EMI-EN-IN` | `synth-aarav-01 kavach pass` | `Check my June EMI record.` | `I meant May, not June.` | `Yes, please file the simulated demo complaint.` | `Yes, please retry and confirm the complaint.` |
| `EMI-HI-IN` | `synth-aarav-01 कवच सफल` | `मेरा जून का EMI रिकॉर्ड देखिए।` | `मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।` | `हाँ, कृपया सिमुलेटेड डेमो शिकायत दर्ज करें।` | `हाँ, कृपया दोबारा प्रयास करें और शिकायत की पुष्टि करें।` |
| `EMI-HX-IN` | `synth-aarav-01 kavach pass hai` | `Mera June EMI record check karo.` | `Nahi, May wali EMI, June nahi.` | `Haan, simulated demo complaint darj kar do.` | `Haan, dobara try karo aur complaint confirm karo.` |

Verify on every run:

- Turn 2 starts `lookup_gen=1` (`2026-06`) while the microphone remains open.
- Turn 3 suppresses June's 2 s contextual update (`lookup.update_suppressed`), supersedes June (`lookup.superseded`), and resolves May (`2026-05`) with zero June-based conclusion, zero duplicate-payment advice, and zero guaranteed refund date.
- Turn 4 leaves the simulated complaint `pending` with **no** demo reference spoken yet.
- Turn 5 reconciles the single existing `action_id` and speaks/displays exactly one confirmed reference: `DEMO-EMI-202605-001`.
- For hardware checks (`A01`), speak into the Windows microphone, confirm audible output, trigger **Stop Playback** during active speech, confirm **Verify 2nd Session Refusal** returns `session_already_active`, click **Hang Up**, and start a second fresh call without reloading.

## 4. Fault Timing Drills

- **Pre-2 s interruption (`lookup_delay_ms=4000`, `slow_update_ms=2000`):** Send Turn 3 before 2,000 ms elapses after Turn 2's `lookup.started`. Confirm `lookup.update_suppressed` (`reason: "superseded_before_update"`) and zero June update playback.
- **2 s single contextual update:** Wait past 2,000 ms during a 4,000 ms lookup with the microphone silent. Confirm exactly one brief update fires (`lookup.update_sent`) without repeated filler, and stays interruptible.
- **Late stale June arrival:** Covered deterministically by `ManualClock` in `sprint_demo_runner` and `backend/tests/test_lookup_correction.py` for both `before_active_completed` and `after_active_completed`.
- **Phoenix outage:** Stop Phoenix (or leave it unset) during a call. The call completes unchanged, `TurnInspector` shows `PENDING` with buffered queue count, and starting a loopback OTLP collector drains queued spans exactly once with zero duplicates.

## 5. Trace Inspection (`TurnInspector`)

1. Open the **Turn Inspector & Phoenix Trace** section.
2. Select a persisted session and inspect `turn_0002` (June started + update suppressed / stale discarded), `turn_0003` (June superseded -> May completed + `tool.outcome` with OpenInference kind `TOOL` + `llm.reply_text` + `tts.*` + `playback.*`), and `turn_0005` (`DEMO-EMI-202605-001`).
3. Click any span bar to expand redacted JSON attributes (`[REDACTED]` for secrets/OTPs/long digit runs). Note distinct `observed`, `inferred`, and `unavailable` badges and the vertical **First rendered sample** marker.
4. Click **Pin Turn** while live events continue to verify unseen live events increment without moving selection, then click **Jump to live**.
5. Click **Open Phoenix Trace** to navigate to `http://127.0.0.1:6006/redirects/traces/<trace_id>` when local Phoenix is running.

## 6. Two-Prompt Replay Comparison (`ReplayComparisonPanel`)

1. In **Prompt Replay & Side-by-Side Comparison**, confirm the badge reads **TEXT ONLY · NO AUDIO** and Provider Mode is **Fixture Replay (Offline)**.
2. Select a seeded snapshot (`snap_demo_may_correction_en`, `snap_demo_may_correction_hi`, or `snap_demo_may_correction_hx`).
3. Compare **`emi-support-v1`** vs **`emi-support-v1-concise-paraphrase`** (`[TEST VARIANT]`): expect `first_divergence: wording_only`, `behavior_match: true`, `behavior_passed: true`, and identical `lookup_emi_record(month="2026-05")`.
4. Compare **`emi-support-v1`** vs **`emi-support-v1-wrong-month-control`** (`[TEST CONTROL]`): expect `first_divergence: tool_args_mismatch` at index `0` (`month: A='2026-05' vs B='2026-06'`), `behavior_passed: false`.
5. Click **⇄ Swap A/B** and re-run to confirm order-reversal invariance.
6. Switch Provider Mode to **Live Sarvam 105B** without `SARVAM_API_KEY`: confirm the UI and API explicitly return HTTP `503` `missing_sarvam_api_key` (`mistral_authorizes_sarvam: false`).

## 7. Cleanup & Recovery from Unavailable Services

- **Transient audio:** Recording is disabled (`recording_consent: true` is rejected); zero `.wav`/`.webm` files are retained.
- **Reset local ignored SQLite history:** Stop `start-dev.ps1`, then remove local ignored DB files if you want a clean slate:
  ```powershell
  Remove-Item -Force -ErrorAction SilentlyContinue backend\data\caller_agent.sqlite3*, backend\data\replay_snapshots.sqlite3*
  ```
  Restarting FastAPI recreates empty schemas and re-seeds the 3 text-only demo snapshots.
- **Missing `SARVAM_API_KEY`:** Expected when testing offline. Use `in-fixture-offline` and `run_mode="fixture"`. Adding `MISTRAL_KEY` does not unblock Sarvam.
- **Phoenix offline (`collector_reachable: false`):** Live calls continue normally and buffer redacted spans in SQLite. Start local Phoenix or check `PHOENIX_COLLECTOR_ENDPOINT` to drain pending exports.
- **Microphone permission denied:** Allow mic access in browser site settings for `http://127.0.0.1:5173`, dismiss the recovery banner, and click **Start Call** again (backend session lock is released automatically on denial).
- **Second session refused (`session_already_active` / WS close `4409`):** Hang up the active tab/call or stop stale processes holding the session, then start again.

## 8. Verification Suite

```powershell
uv run --project backend pytest -c backend/pyproject.toml
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

## 9. Remaining Blockers & Next Measurable Improvement

**Remaining blockers for live Sprint 1 qualification:**
1. `SARVAM_API_KEY` is absent on the backend (`MISTRAL_KEY` cannot authenticate Sarvam).
2. Real Windows microphone/speaker hardware walkthrough (`A01`) has not been signed off on physical hardware.
3. Fluent human language review of live `EN`/`HI`/`HX` audio output is pending.
4. `arize-phoenix` package is not installed offline in this workspace (OTLP/HTTP export was verified against a loopback stub only).

**Next measurable improvement:** Provision `SARVAM_API_KEY` strictly in backend `.env`, install local `arize-phoenix`, run `EMI-EN-IN`, `EMI-HI-IN`, and `EMI-HX-IN` live with a fluent reviewer to record baseline warm/cold `speech_end_to_first_rendered_audio_ms` and `onset_to_stop_ms` (p50/p95 with sample counts). Follow-up scope remains: full 30-configuration catalog qualification, 360 labeled speech trials, audio replay, and automatic provider failover.
