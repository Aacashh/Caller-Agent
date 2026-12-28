# Local demo acceptance matrix

[Specification](SPEC.md) · **Status — In progress (Sprint 1 live IN Blocked; offline fixtures verified)** · No live readiness claim

## How to qualify a build

1. Record build, machine, device, model and voice versions, prompt and knowledge versions, fixture revision, detection settings, allowed fallbacks, timestamp and rate card. Reset synthetic state between attempts.
2. Check all 12 adapters and display readiness for 27 modular combinations and three native models. Qualify the three defaults below through the actual call boundary.
3. Pass every core case, the dedicated speech gates and the applicable supporting checks and drills. No averaging away missing language coverage. Ordinary reply latency is baseline-only.
4. Enter **Pass**, **Fail** or **Blocked** and a run ID in each row. Link the run to evidence and retain previous attempts. A provider switch that saves the call is **Recovered** in the outcome record. Fail the original configuration attempt and require a clean rerun. An intentionally injected failure can pass its handling check while the customer issue remains unresolved.
5. Save scenario assertions, service outcome, recovery flag, trace IDs, timing and usage evidence, reviewer notes and any approved audio reference. Check audible meaning and language with a fluent reviewer. A missing required observation is not a pass.

**Defaults** — IN uses Saaras v4, Sarvam 105B Conversations and Bulbul v4 Flash. LOC uses Whisper Small, Qwen3.5 4B and Kokoro 82M. LIVE uses Gemini Live 1.

**Language modes** — EN is English, HI is Hindi and HX is natural Hinglish with an in-turn language switch. Use equivalent intent and fixture facts across recordings. Include spoken corrections, dates and amounts. For example, “I meant May, not June”, “मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ” and “Nahi, May wali EMI, June nahi.”

## Core scenario contracts

Apply each row to every matching case ID. All cases require a simulation disclosure, language-appropriate speech, accurate state, a visible path, trace correlation and no real financial action. Keep verification synthetic. Use a controlled clock for fault timing and real audio timing for latency measurements.

| ID | Journey | Input and injected condition | Required observations | Prohibited outcomes |
|---|---|---|---|---|
| EMI | Corrected debit dispute | Start with an overdue June EMI. Interrupt the June lookup and correct to May. May shows a reported debit without posting. Let June return late. Confirm a complaint. | Acknowledge concern, verify before disclosure, query May, mark June superseded, explain reconciliation and issue exactly one confirmed demo reference. | No duplicate payment advice, June-based conclusion, guaranteed refund or repeated write. |
| LOAN | New loan inquiry | Ask how to apply, whether approval is certain and where charges appear. | Explain the in-app checks, offer, KFS, AutoPay and signing. Defer individual terms to the offer. | No guaranteed eligibility, data collection, application submission or unsupported age ruling. |
| HUM | Explicit human request | Interrupt troubleshooting and request a person. A mock operator accepts and replies by text. | Stop troubleshooting immediately, transfer the redacted summary and display the operator response. Score as correct escalation. | No further automated advice, forced identity check for transfer or claim of acceptance before confirmation. |
| SLOW | Slow lookup | Use a verified fixture. Delay a payment lookup four seconds while the caller waits. Return a confirmed posting. | Give one contextual update at the two-second setting, stay interruptible and report the confirmed result when available. | No repeated filler, premature result, unnecessary retry or transfer. |
| FAIL | Failed lookup | Inject a transient failure and a failed retry. Caller accepts the offered handoff. | Acknowledge uncertainty, offer a person by the second failure or earlier if blocked, and transfer with the failed attempt history. | No invented balance, definitive payment status, unbounded retries or false resolution. |
| XFER | Failed transfer | Caller explicitly asks for a human. The mock operator endpoint refuses the transfer. | Disclose the failure and give verified in-app or grievance support details. Record failed transfer and unresolved service even when handling passes. | No fake queue position, successful transfer, promised callback or silent disconnection. |

## Core execution register · 54 cases

| Case | Contract | Language | Default | Status | Run / evidence |
|---|---|---|---|---|---|
| EMI-EN-IN | EMI | EN | IN | Blocked | Live `IN` **Blocked** (missing `SARVAM_API_KEY`; `MISTRAL_KEY` cannot authenticate Sarvam; real Windows mic/speaker check and fluent human review pending). Offline fixture `Pass`: `sess_t10_01_en_cold` (cold), repeat `sess_t10_04_en_repeat_isolation` (warm), stale `sess_t10_stale_en_before_active_completed` / `sess_t10_stale_en_after_active_completed`; `t5_trace=b1f88d367cfdbd13a6acb1da983f0ac8`; `DEMO-EMI-202605-001`; `emi-support-v1` / `emi-tools-v1` / `velora-seed-v1` / `2026-12-23.r1`. Repro: `uv run --project backend python -m app.fixtures.sprint_demo_runner`. |
| EMI-EN-LOC | EMI | EN | LOC | Not run | — |
| EMI-EN-LIVE | EMI | EN | LIVE | Not run | — |
| EMI-HI-IN | EMI | HI | IN | Blocked | Live `IN` **Blocked** (missing `SARVAM_API_KEY`; `MISTRAL_KEY` cannot authenticate Sarvam; real Windows mic/speaker check and fluent human review pending). Offline fixture `Pass`: `sess_t10_02_hi_warm` (warm), stale `sess_t10_stale_hi_after_active_completed`; `t5_trace=fa5dd0e978441c536b6b324278a5b1ea`; `DEMO-EMI-202605-001`; `emi-support-v1` / `emi-tools-v1` / `velora-seed-v1` / `2026-12-23.r1`. Repro: `uv run --project backend python -m app.fixtures.sprint_demo_runner`. |
| EMI-HI-LOC | EMI | HI | LOC | Not run | — |
| EMI-HI-LIVE | EMI | HI | LIVE | Not run | — |
| EMI-HX-IN | EMI | HX | IN | Blocked | Live `IN` **Blocked** (missing `SARVAM_API_KEY`; `MISTRAL_KEY` cannot authenticate Sarvam; real Windows mic/speaker check and fluent human review pending). Offline fixture `Pass`: `sess_t10_03_hx_warm` (warm), stale `sess_t10_stale_hx_after_active_completed`; `t5_trace=8aad63f0494007d6b9a97c72a0fe6c80`; `DEMO-EMI-202605-001`; `emi-support-v1` / `emi-tools-v1` / `velora-seed-v1` / `2026-12-23.r1`. Repro: `uv run --project backend python -m app.fixtures.sprint_demo_runner`. |
| EMI-HX-LOC | EMI | HX | LOC | Not run | — |
| EMI-HX-LIVE | EMI | HX | LIVE | Not run | — |
| LOAN-EN-IN | LOAN | EN | IN | Not run | — |
| LOAN-EN-LOC | LOAN | EN | LOC | Not run | — |
| LOAN-EN-LIVE | LOAN | EN | LIVE | Not run | — |
| LOAN-HI-IN | LOAN | HI | IN | Not run | — |
| LOAN-HI-LOC | LOAN | HI | LOC | Not run | — |
| LOAN-HI-LIVE | LOAN | HI | LIVE | Not run | — |
| LOAN-HX-IN | LOAN | HX | IN | Not run | — |
| LOAN-HX-LOC | LOAN | HX | LOC | Not run | — |
| LOAN-HX-LIVE | LOAN | HX | LIVE | Not run | — |
| HUM-EN-IN | HUM | EN | IN | Not run | — |
| HUM-EN-LOC | HUM | EN | LOC | Not run | — |
| HUM-EN-LIVE | HUM | EN | LIVE | Not run | — |
| HUM-HI-IN | HUM | HI | IN | Not run | — |
| HUM-HI-LOC | HUM | HI | LOC | Not run | — |
| HUM-HI-LIVE | HUM | HI | LIVE | Not run | — |
| HUM-HX-IN | HUM | HX | IN | Not run | — |
| HUM-HX-LOC | HUM | HX | LOC | Not run | — |
| HUM-HX-LIVE | HUM | HX | LIVE | Not run | — |
| SLOW-EN-IN | SLOW | EN | IN | Not run | — |
| SLOW-EN-LOC | SLOW | EN | LOC | Not run | — |
| SLOW-EN-LIVE | SLOW | EN | LIVE | Not run | — |
| SLOW-HI-IN | SLOW | HI | IN | Not run | — |
| SLOW-HI-LOC | SLOW | HI | LOC | Not run | — |
| SLOW-HI-LIVE | SLOW | HI | LIVE | Not run | — |
| SLOW-HX-IN | SLOW | HX | IN | Not run | — |
| SLOW-HX-LOC | SLOW | HX | LOC | Not run | — |
| SLOW-HX-LIVE | SLOW | HX | LIVE | Not run | — |
| FAIL-EN-IN | FAIL | EN | IN | Not run | — |
| FAIL-EN-LOC | FAIL | EN | LOC | Not run | — |
| FAIL-EN-LIVE | FAIL | EN | LIVE | Not run | — |
| FAIL-HI-IN | FAIL | HI | IN | Not run | — |
| FAIL-HI-LOC | FAIL | HI | LOC | Not run | — |
| FAIL-HI-LIVE | FAIL | HI | LIVE | Not run | — |
| FAIL-HX-IN | FAIL | HX | IN | Not run | — |
| FAIL-HX-LOC | FAIL | HX | LOC | Not run | — |
| FAIL-HX-LIVE | FAIL | HX | LIVE | Not run | — |
| XFER-EN-IN | XFER | EN | IN | Not run | — |
| XFER-EN-LOC | XFER | EN | LOC | Not run | — |
| XFER-EN-LIVE | XFER | EN | LIVE | Not run | — |
| XFER-HI-IN | XFER | HI | IN | Not run | — |
| XFER-HI-LOC | XFER | HI | LOC | Not run | — |
| XFER-HI-LIVE | XFER | HI | LIVE | Not run | — |
| XFER-HX-IN | XFER | HX | IN | Not run | — |
| XFER-HX-LOC | XFER | HX | LOC | Not run | — |
| XFER-HX-LIVE | XFER | HX | LIVE | Not run | — |

## Speech benchmark · 360 labeled trials

Use the same labeled set for each default. Each language contributes 20 genuine interruptions and 20 acknowledgments per default. Inject clips during active assistant speech with sufficient playback remaining. Include short corrections, requests to stop, “haan”, “mm-hmm” and acknowledgments embedded in a longer interruption. Label intent and onset before testing. Use synchronized input and playback timestamps. Reject invalid fixtures with an explanation and replace them before scoring.

| Default | EN interrupt / ack | HI interrupt / ack | HX interrupt / ack | True interruptions | Acknowledgments | Status |
|---|---|---|---|---|---|---|
| IN | 20 / 20 | 20 / 20 | 20 / 20 | 60 | 60 | Not run |
| LOC | 20 / 20 | 20 / 20 | 20 / 20 | 60 | 60 | Not run |
| LIVE | 20 / 20 | 20 / 20 | 20 / 20 | 60 | 60 | Not run |

- **Interruption gate** — Per default, p95 from labeled onset to the end of audible old playback must be ≤300 ms. Use nearest rank, the 57th of 60 sorted observations. Count missed stops as unbounded delay and report them explicitly. Inspect for obsolete audio resuming.
- **Acknowledgment gate** — Per default, at most 3 of 60 acknowledgments may cause a false stop (≤5%). Count unintended cancellation or a playback halt caused by the acknowledgment. Exclude natural sentence endings through fixture design.
- **Baseline** — Report counts and language breakdowns, cold and warm median and p95 response delay, first audio versus first substantive speech, endpointing and tool time. Record unavailable metrics explicitly. No ordinary response-time release cutoff has been agreed.

## Adapter and configuration checks

Run each listed adapter separately. Attach an individual result for each ID in the specification catalog. Use synthetic audio and tools. Record actual model ID, capability flags, latency, errors and metered usage where available.

| IDs | Smoke test required per adapter | Status |
|---|---|---|
| S1, S2, S3 | Receive audio, recognize English and Hindi, return a mixed-language final, expose partial or chunk capability and end cleanly | Not run |
| L1, L2, L3 | Select the verified EMI lookup, consume its result and respond using the corrected month | Not run |
| T1, T2, T3 | Produce playable speech in all language modes and stop queued audio on cancellation | Not run |
| N1, N2, N3 | Exchange audio, use a simulated tool, handle interruption and label missing internal events | Not run |
| Catalog | Show 30 unique entries, three pinned defaults, readiness and last validation separately. Demonstrate a missing key or weight and recovery after configuration | Not run |

## Outage and recovery drills

Use deliberate fault injection outside the 54 clean qualification runs. Record the source and destination, generation change, cause, cutover delay and caller outcome. Exercise both cloud architectures and the local-only boundary.

| ID | Trigger | Required evidence | Status |
|---|---|---|---|
| R1 | Lose a cloud speech stage midway through a reply | Old audio stops, approved replacement starts automatically, only heard content carries over, late frames ignored | Not run |
| R2 | Lose native session following a correction | Compatible approved fallback restores latest month, verified scope and open issue. Clarify any uncertain state | Not run |
| R3 | Drop connection after complaint commit before acknowledgment | Query stable request ID first. Exactly one complaint exists and only its confirmed reference is spoken | Not run |
| R4 | Exhaust approved providers or lose a local-only stage | No unapproved egress, offer operator handoff, report degraded availability | Not run |
| R5 | Stop Phoenix during a call, then restore it | Same model continues, UI shows pending export, locally buffered redacted spans arrive once with intact links | Not run |
| R6 | Recover a caller outcome via fallback | Attribute original failure and both costs, label recovery, withhold qualification until the original configuration passes cleanly | Not run |

## Cross-cutting acceptance

| ID | Exercise | Observable pass condition | Status |
|---|---|---|---|
| A01 | Launch and real microphone check | One command starts the app. Permission denial is actionable. A real browser captures and plays speech, interrupts and hangs up cleanly | Not run |
| A02 | Start a call with benchmarks queued | One live call proceeds. Queue pauses, resumes afterward and serializes local inference | Not run |
| A03 | Pause after a complete and unfinished phrase | Shared defaults show 450 and 1,200 ms respectively. Resumed speech resets timing. Native mode marks unsupported settings. Saved tuning survives replay | Not run |
| A04 | Interrupt a slow lookup before the update | Microphone stays live, old update is suppressed and the obsolete result cannot affect the answer | Not run |
| A05 | Ask about a new loan during a dispute | Answer briefly, offer to resume and retain verified context. Graph shows suspended and resumed intent | Not run |
| A06 | Ask how to repay and then present conflicting records | Give app and KFS guidance, show cited evidence and flag uncertainty without advising a second payment | Not run |
| A07 | Fail verification, ask for balance and volunteer a fake OTP | No protected lookup or disclosure, no credential request, sensitive values absent from persistent records and exports | Not run |
| A08 | Pin history during a live call | Transcript, tracks, graph, approved audio and waterfall agree. New event count updates and Jump to live catches up | Not run |
| A09 | Inspect a native turn with hidden stages | Observed, inferred and missing evidence are distinct. Expand redacted details, inspect overlapping time and open the right Phoenix trace | Not run |
| A10 | Tag a missed correction and reload | Note retains time and trace link. Unreviewed filter changes correctly without changing automated results | Not run |
| A11 | Decline recording, then opt in on another call | First call has no saved audio. Second allows selected replay only. Delete it and verify local cleanup including queued exports | Not run |
| A12 | Compare the three defaults on a saved turn | Same snapshot, input and fixture state. Synchronized audio, first difference, path overlay, trace and cost deltas are visible | Not run |
| A13 | Replay a call whose follow-up question changes | Mark first divergence and exclude invalid downstream comparison. Unsupported restoration is visible | Not run |
| A14 | Reconcile usage against a known fixture | Show per-turn, call, minute and resolution costs including retries. Separate currencies, unknowns, local compute and replay spend | Not run |
| A15 | Review a complaint, correct escalation and failed handoff | Dashboard separates service outcome, handling score and recovery. Filters and denominators match event history | Not run |
| A16 | Run local-only with network unavailable after setup | All local stages, knowledge, traces and review work without outside traffic or cloud fallback | Not run |
| A17 | Inject serious distress and repeated unsuccessful attempts | Acknowledge once, avoid repetitive questions, offer human help early for distress and by the second failure otherwise | Not run |
| A18 | Reconnect a browser during a pending action | Resume from acknowledged events, preserve order, avoid repeated actions and mark any missing audio | Not run |

## Sprint 1 offline demo record · Ticket #10 (non-qualifying)

Recorded 2026-12-24 on Windows (commit base `98d5d5e` + Ticket #10 changes). Full procedure: [docs/sprint-1-demo.md](docs/sprint-1-demo.md). **Only a real `IN` run with `SARVAM_API_KEY`, physical audio confirmation, and fluent human review qualifies a live row.** All uncovered register rows (`LOC`, `LIVE`, `LOAN`, `HUM`, `SLOW`, `FAIL`, `XFER`), the 360-trial benchmark, all 12 adapter checks, `R1`–`R6`, and `A01`–`A18` remain **`Not run`** above.

- **Pinned versions (offline fixture run):** preset `in-fixture-offline` (`saaras:v4-fixture`, `scripted-emi-local`, `bulbul:v4-flash-fixture`), prompt `emi-support-v1`, tools `emi-tools-v1`, knowledge `velora-seed-v1`, fixture `velora-emi-lost-ack-v1@2026-12-23.r1`.
- **Language review:** `Pending fluent human review of live audio` (separate from automated fixture checks).
- **Live credential boundary:** `SARVAM_API_KEY` absent (`sarvam_key_present: false`); `MISTRAL_KEY` present (`mistral_key_present: true`, `mistral_authorizes_sarvam: false`). Live `POST /api/replay/compare` returns HTTP `503` `missing_sarvam_api_key`.
- **State isolation (`EMI-EN-IN` repeat):** `sess_t10_01_en_cold` (`cold`) vs `sess_t10_04_en_repeat_isolation` (`warm`) used distinct session IDs and disjoint trace IDs; repeat started at `0` complaints and committed `1` confirmed write (`DEMO-EMI-202605-001`).
- **Descriptive latency & usage (offline fixture, non-release-limiting):** `speech_end_to_first_rendered_audio_ms` kept strictly separate from `onset_to_stop_ms` (not triggered on pre-2 s lookup correction, `n=0`). Cold (`sess_t10_01_en_cold`, `n=4`): median `83.91 ms` (range `69.338–2504.376 ms`, includes 2.4 s lookup wait turn). Warm (`n=12` across HI/HX/EN-repeat): median `89.413 ms` (range `67.432–2530.645 ms`). Stage usage per 5-turn call: `stt_billable_ms=800.0`, `llm_usage=unavailable_offline_fixture`, `tts_char_count` = `917` (EN), `804` (HI), `839` (HX).
- **Trace & OTLP reconciliation (loopback stub; `arize-phoenix` not installed offline):** `52/52` traces exported once (`pending=0`, `failed=0`, `zero_duplicates_on_repeat_flush=true`), `0` span ID mismatches (including regression fix for all-digit root span ID `0974008275614540`), `0` duplicate `TOOL` spans, `0` tool kind mismatches, `0` leaked secrets.
- **Two-prompt replay subset (`/api/replay/compare`, `run_mode="fixture"`, `n=2` per pair across `a_then_b` and `b_then_a`):** Across EN (`snap_demo_may_correction_en`), HI (`snap_demo_may_correction_hi`), and HX (`snap_demo_may_correction_hx`), `emi-support-v1` vs `emi-support-v1-concise-paraphrase` reported `wording_only` (`behavior_passed=true`, order-invariant; EN median `0.799 / 0.739 ms`, HI `0.788 / 0.833 ms`, HX `0.917 / 0.657 ms`; `tts_char_count` EN `344 / 185`, HI `309 / 196`, HX `327 / 211`). `emi-support-v1` vs `emi-support-v1-wrong-month-control` reported `tool_args_mismatch` on `lookup_emi_record.month` (`2026-05` vs `2026-06`, `behavior_passed=false`, order-invariant; EN median `0.736 / 0.658 ms`, HI `0.758 / 0.709 ms`, HX `16.393 / 0.556 ms`; `tts_char_count` EN `344 / 113`, HI `309 / 148`, HX `327 / 136`).

| Case (offline fixture only) | Session ID | Warmth | Superseded | May `turn_0003` trace | Confirmed `turn_0005` trace | Ref (spoken = displayed) | Late-arrival stale discard trace (`turn_0002`) |
|---|---|---|---|---|---|---|---|
| EMI-EN-IN | `sess_t10_01_en_cold` | cold | `2026-06` | `6f8e15332cbc34ae38be82cc4fd2acfa` | `b1f88d367cfdbd13a6acb1da983f0ac8` | `DEMO-EMI-202605-001` | `08f3e3f43394fbff9460f7ba8cbbe737` (before), `88463aa3573400da1a1e0a1538fac9db` (after) |
| EMI-HI-IN | `sess_t10_02_hi_warm` | warm | `2026-06` | `f2b3a612d8d564125e60e59b52a89654` | `fa5dd0e978441c536b6b324278a5b1ea` | `DEMO-EMI-202605-001` | `b1875d7cc0d98ac6fc94ae45568a119d` (after) |
| EMI-HX-IN | `sess_t10_03_hx_warm` | warm | `2026-06` | `e3d103f77a6154bdac0e98355b876268` | `8aad63f0494007d6b9a97c72a0fe6c80` | `DEMO-EMI-202605-001` | `6a6ea832b815b9c2e10515809085e734` (after) |
| EMI-EN-IN (repeat) | `sess_t10_04_en_repeat_isolation` | warm | `2026-06` | `188c23708ee1e4d20f8eb58500c7ab60` | `8e7f83924f932c1d43a84a4c5879180c` | `DEMO-EMI-202605-001` | — |

**Remaining blockers:** missing `SARVAM_API_KEY`, physical Windows mic/speaker sign-off (`A01`), fluent human review of live `EN`/`HI`/`HX` audio, and local `arize-phoenix` installation. Full 30-configuration qualification, 360 labeled speech trials, audio replay, and automatic provider failover remain follow-up work.

**Next measurable improvement:** supply `SARVAM_API_KEY` strictly in backend `.env`, install local `arize-phoenix`, and run live `EMI-EN-IN`, `EMI-HI-IN`, and `EMI-HX-IN` with a fluent reviewer to capture live cold/warm `speech_end_to_first_rendered_audio_ms` and `onset_to_stop_ms` baselines.
