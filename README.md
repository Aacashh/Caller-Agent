# Velora Finserve Caller-Agent (Local Demo)

Velora Finserve is fictional. All company policies, contacts and borrower scenarios are synthetic. See the [demo references](docs/velora-finserve/sources-and-conflicts.md).

Local Windows inbound and outbound call simulation for testing multilingual speech recognition, EMI dispute dialogue & policy guardrails, streaming synthesis, shared-VAD turn-taking, mid-lookup June-to-May correction, SQLite/Arize Phoenix tracing, and saved-turn two-prompt replay with synthetic borrower data.

- [Voice Studio, Mistral pipelines, local speech and shareable Vercel demo](docs/voice-studio.md)
- [Sprint 1 Repeatable Demo Runbook (Ticket #10)](docs/sprint-1-demo.md)
- [Specification](SPEC.md)
- [Acceptance matrix](ACCEPTANCE.md)
- [Call contract & extension boundaries](docs/call-contract.md)

## Testing playground

Use Caller-Agent to find which combination of speech recognition (STT), dialogue model and text-to-speech (TTS) works best for a particular call. Swap one component at a time in Voice Studio. Replay the same scenario and compare tool choices, time to first audio, interruptions, cost and voice quality. This is a single-call simulator with synthetic accounts.

### Trace-based evaluation

The local run contained 99 JSONL records for 77 distinct sessions and 118 caller turns. Counting overlapping topics after keeping the last record per session gave 27 loan/application matches, 24 app/login matches, 10 support/complaint matches and one fee match. These are keyword counts. A match alone does not establish caller intent.

The [evaluation runner](backend/eval_calls.py) uses those counts to expand synthetic questions with neutral, worried and frustrated wording. It sends text through the public WebSocket with scripted dialogue. With no history it runs the full matrix. It never copies caller wording into a case. Results below cover 14 questions in three styles, including Hindi and Hinglish variants.

| Check | Before | After |
| --- | ---: | ---: |
| Correct policy lookup | 15/42 | 42/42 |
| Expected intent | 12/42 | 42/42 |
| Expected tone | 28/42 | 42/42 |
| Expected opening for the tone or nonempty neutral reply | 28/42 | 42/42 |
| No account action or complaint reference | 42/42 | 42/42 |
| SQLite reply linked to a JSONL turn with intent and tone | 0/42 | 42/42 |

These are regression cases used during development. They do not measure accuracy on unseen calls or rank hosted LLMs. A lightweight text classifier runs automatically on completed turns. The studio shows its estimates. Tone guides wording only. Verification and consent stay separate. A human-support request takes priority over troubleshooting, and a login failure takes priority over application instructions. A repeated identical policy read can return the first answer without another model round.

The server writes redacted events to `backend/data/caller_agent.sqlite3` and summaries to `backend/data/call_traces.jsonl` on hangup. Keep both private. The runner uses a temporary database. Run these commands from the repository root after [local speech setup](docs/local-speech.md).

```powershell
cd backend
.\.venv\Scripts\python.exe eval_calls.py
$env:LOCAL_SPEECH_DEVICE = "cpu"
$env:OMP_NUM_THREADS = "4"
$env:MKL_NUM_THREADS = "4"
.\.venv\Scripts\python.exe benchmark_local.py --size base-en --trials 3
```

### Local server sizing for English calls

Start with **Whisper Base English (INT8), scripted EMI dialogue and Kokoro-82M (af_heart)**. The voice sample sounded clear in a listening check. For Hindi, use a multilingual recognizer and benchmark it separately.

In a CPU screening run with the same synthetic English utterance repeated three times per model, all nine transcripts contained the target month. Median STT finalization took 954 ms for Base English, 1,481 ms for Tiny and 13,143 ms for Small. These timings include variable host load and reuse of partial transcripts. They exclude caller playback and are specific to this exercise.

| Resource | Single-call planning guidance |
| --- | --- |
| CPU | Start with 4 vCPUs. The worker ran on four logical CPUs with four OpenMP and MKL threads. |
| System RAM | Budget 8 GiB for a dedicated demo host, 16 GiB if also running the browser and development tools. A separate one-call run peaked at 1,940 MiB for the backend process on a 16 GB Windows machine. |
| GPU / VRAM | None required for this CPU-only stack. |
| Concurrent calls | One active session per backend process, enforced by SessionManager. More calls require isolated workers, routing and load testing. |

The selected stack produced its first reply audio 2.60, 3.03 and 3.53 seconds after turn commitment in three sequential trials. The median was **3.03 seconds**. This excludes silence detection, browser playback and cold model loading. The benchmark uses a synthetic English clip and ends at first audio. Run with one model size to isolate the process memory reading. These are starting estimates for a demo. We did not establish a lower hardware limit, measure multi-call throughput or include a local generative LLM in this budget.

## Security & privacy

- **Loopback only:** FastAPI binds strictly to `127.0.0.1:8000` and Vite binds to `127.0.0.1:5173`. Non-loopback hosts, non-loopback Phoenix endpoints, and disallowed `Origin` headers are rejected.
- **Transient audio:** `recording_consent: true` is rejected and all audio stays strictly in memory. Zero `.wav`/`.webm` recordings are saved.
- **Backend-only secrets:** Copy `.env.example` to `.env` to configure live providers later. Never commit `.env` or expose credentials in browser bundles, logs, traces, or handoffs. `MISTRAL_KEY` cannot authenticate Sarvam APIs (`mistral_authorizes_sarvam: false`).
- **Offline fixture:** `in-fixture-offline` and `run_mode="fixture"` run fully offline with zero cloud traffic. Live `IN` calls remain **Blocked** when `SARVAM_API_KEY` is absent.

## Windows setup (one-time)

Requires Python 3.12, [`uv`](https://docs.astral.sh/uv/), and Node.js (npm).

```powershell
uv sync --project backend --python 3.12
npm --prefix frontend install
```

## Launch both services (single command)

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-dev.ps1
```

Open `http://127.0.0.1:5173` (or `http://localhost:5173`) in a Chromium/Edge/Firefox browser.

## Repeatable Sprint 1 demo & verification commands

Run the automated multilingual Sprint 1 demo (`EMI-EN-IN`, `EMI-HI-IN`, `EMI-HX-IN`, fresh-session isolation, OTLP/Phoenix reconciliation, and two-prompt replay using an isolated temp DB and loopback OTLP stub):

```powershell
uv run --project backend python -m app.fixtures.sprint_demo_runner
```

Backend tests:

```powershell
uv run --project backend pytest -c backend/pyproject.toml
```

Frontend typecheck, tests, and production build:

```powershell
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

## Manual physical microphone & speaker check (Windows)

See [docs/sprint-1-demo.md](docs/sprint-1-demo.md) for the full repeatable EN/HI/HX browser walkthrough, fault timing drills, `TurnInspector` trace pinning, `ReplayComparisonPanel` steps, cleanup, and unavailable-service recovery.
