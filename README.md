# Velora Finserve Caller-Agent (Local Demo)

Velora Finserve is fictional. All company policies, contacts and borrower scenarios are synthetic. See the [demo references](docs/velora-finserve/sources-and-conflicts.md).

Local Windows inbound and outbound call simulation for testing multilingual speech recognition, EMI dispute dialogue & policy guardrails, streaming synthesis, shared-VAD turn-taking, mid-lookup June-to-May correction, SQLite/Arize Phoenix tracing, and saved-turn two-prompt replay with synthetic borrower data.

- [Voice Studio, Mistral pipelines, local speech and shareable Vercel demo](docs/voice-studio.md)
- [Sprint 1 Repeatable Demo Runbook (Ticket #10)](docs/sprint-1-demo.md)
- [Specification](SPEC.md)
- [Acceptance matrix](ACCEPTANCE.md)
- [Call contract & extension boundaries](docs/call-contract.md)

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
