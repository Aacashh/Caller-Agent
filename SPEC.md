# Apollo Finvest inbound voice agent · Local demo specification

**Draft for implementation planning** · Local simulation only · [Acceptance matrix](ACCEPTANCE.md)

## Problem Statement

A borrower says their monthly instalment (EMI) was debited, but the app still shows it as overdue. They switch between Hindi and English, correct the month mid-answer and ask for a person. They need an accurate next step without repeating their story or being asked to pay again.

The demo team needs to hear what the caller heard and determine whether a bad response came from speech recognition, a premature turn boundary, an incorrect lookup, a routing decision or interrupted playback. Comparing providers also requires the same caller inputs, visible costs and a way to distinguish a successful recovery from a successful original model run.

## Solution

Run an inbound call simulation from a Windows browser using a microphone and speakers. Select a synthetic borrower scenario and a voice configuration. Watch the call unfold on one screen, inject faults, take over by text and inspect any moment without pausing the call. Replay approved recordings from a common context, compare up to three runs and follow each turn into local Arize Phoenix.

The agent chooses tools and wording. The interface reconstructs the path from events. A separate policy layer constrains actions and disclosure. The first release measures behavior and allows human review. No phone number or live lender connection is required.

## User Stories

### Caller and operator

1. As a caller, I want to hear that this is a simulated assistant, so that I know to use test details.
2. As a caller, I want to speak English, Hindi or Hinglish and switch mid-sentence, so that I can explain the problem naturally.
3. As a caller, I want to hear a brief acknowledgment and one relevant question at a time, so that I can make progress while upset.
4. As a caller, I want to pause after an unfinished phrase, so that I can finish my thought.
5. As a caller, I want to say “haan” while listening, so that I can acknowledge without cutting off an answer.
6. As a caller, I want to interrupt and correct the EMI month, so that the assistant checks the right record.
7. As a caller, I want to get a brief update during a slow lookup, so that I know the call is still active.
8. As a borrower, I want to verify a synthetic profile safely, so that my simulated account details stay private.
9. As a borrower, I want to distinguish a reported debit from a confirmed posting, so that I avoid duplicate payment.
10. As a borrower, I want to get a confirmed demo complaint reference, so that I can follow up on a dispute.
11. As a borrower, I want to find the official repayment and statement options, so that I can continue in the app.
12. As an applicant, I want to understand the application steps and where to check my offer, so that I can apply without assuming approval.
13. As a caller, I want to ask a related question and return to my open dispute, so that I retain the previous context.
14. As a caller, I want to request a person at any point, so that I can end automated troubleshooting.
15. As a caller, I want to receive a clear alternative if transfer fails, so that I know where to seek help.
16. As an operator, I want to see a concise handoff summary and reply by text, so that I can continue without repeating questions.
17. As an operator, I want to inject slow responses, contradictory records and outages, so that I can demonstrate recovery on demand.

### Configuration and live inspection

18. As an operator, I want to see readiness before starting, so that I can choose a working setup.
19. As an operator, I want to restrict providers and fallbacks per call, so that I control where audio may travel.
20. As an operator, I want to run all stages locally, so that I can demonstrate the call without cloud inference.
21. As an operator, I want to swap individual stages or use native speech-to-speech, so that I can isolate differences between models.
22. As an operator, I want to save turn timing settings with the run, so that I can reproduce the behavior.
23. As an operator, I want to see live transcripts, intent, audio timing and tool results together, so that I can explain the current interaction.
24. As an operator, I want to pin an earlier turn and jump back to live, so that I can investigate without losing later events.
25. As an operator, I want to follow corrections and resumed topics on the graph, so that I can see which actions were superseded.
26. As an operator, I want to see when a replacement provider takes over, so that I know which model produced each response.

### Review and evaluation

27. As a reviewer, I want to distinguish observed decisions from inferred intent and unknowns, so that I can judge the strength of the evidence.
28. As a reviewer, I want to select a turn and see its timing waterfall, so that I can locate delays before audible speech.
29. As a reviewer, I want to open the corresponding Phoenix trace, so that I can inspect redacted inputs and outputs.
30. As a reviewer, I want to attach timestamped notes and filter unreviewed turns, so that I can return to missed corrections.
31. As a reviewer, I want to opt in to recording and delete saved calls, so that I control retained test material.
32. As an evaluator, I want to replay identical inputs from the same saved state, so that I can compare providers fairly.
33. As an evaluator, I want to see where full conversations diverge, so that I avoid scoring an answer against the wrong question.
34. As an evaluator, I want to compare three synchronized runs, so that I can hear and trace their first difference.
35. As an evaluator, I want to separate resolved, escalated and recovered outcomes, so that I can measure the original configuration honestly.
36. As an evaluator, I want to measure false stops and interruption latency, so that I can tune responsiveness without silencing the agent unnecessarily.
37. As an evaluator, I want to see usage and spend by stage and outcome, so that I can compare cost against service quality.
38. As an evaluator, I want to see missing evidence and blocked test cases, so that I can assess demo readiness without guessing.
39. As a maintainer, I want to update versioned knowledge independently of the agent, so that I can refresh guidance and reproduce older runs.
40. As a maintainer, I want to replay fixtures through the browser’s call interface, so that I can test real behavior without relying on implementation details.

## Implementation Decisions

### 1. Runtime and call boundary

- One Windows launch command starts or checks the React, TypeScript and Vite client, Python 3.12 FastAPI service managed by uv, local model dependencies and a separate local Phoenix process. Use asyncio for streaming. Show microphone permission, device selection, missing weights, credentials, service health and effective fallback order before starting. Keep secrets on the server. Bind locally and restrict browser origins. No Docker dependency.
- Use one active live session. Pause queued benchmarks during live use and serialize local model work on the 6 GB GPU. Reserve GPU capacity for Ollama first and benchmark CPU INT8 recognition and CPU synthesis. Validate the allocation on the target machine before claiming realtime performance.
- AudioWorklet captures microphone frames and reports rendered playback position. Send binary audio over a bidirectional WebSocket through FastAPI for every architecture. Negotiate encoding, sample rate and channels. Associate each frame with a direction, sequence, stream generation and sample position. Convert audio at adapter boundaries. Expire obsolete playback buffers on interruption.
- Control messages start and end sessions, supply configuration and recording consent, adjust timing, inject faults, select a handoff and acknowledge playback. A start returns a session ID, effective capabilities, turn mode and settings. Reject unapproved routes and unsupported settings explicitly. Use ordered event identifiers for deduplication and reconnect from the last acknowledged event. Never replay an action merely because the client reconnected.
- The same public call interface accepts fixture audio and a controlled clock in tests. The orchestration service owns lifecycle, policies, state and cancellation. Separate adapters handle recognition, reasoning, synthesis and native duplex audio. Normalize partials, finals, audio, function calls, usage, errors and cancellation where available. Report capabilities including tool support, truncation, transcript access and provider turn controls.

### 2. Configuration catalog

Three choices per modular stage produce 27 combinations. Three integrated models bring the total to 30. Show readiness, last test result and blocking reason separately. An available adapter does not imply a validated combination.

| ID | Role | Selected model | Planning rate |
|---|---|---|---|
| S1 | Recognition | [Sarvam Saaras v4](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/realtime-streaming), codemix | ₹0.49/audio min |
| S2 | Recognition | [Deepgram Flux Multilingual v1.5](https://developers.deepgram.com/docs/models-languages-overview) | $0.0078/audio min |
| S3 | Recognition | [faster-whisper Small multilingual](https://github.com/SYSTRAN/faster-whisper) | Local |
| L1 | Dialogue | [Sarvam 105B Conversations](https://docs.sarvam.ai/api/token-factory/models/sarvam-105b) | ₹10/₹25 per million text tokens, introductory |
| L2 | Dialogue | [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) | $0.10/$0.50 per million text tokens, short context |
| L3 | Dialogue | [Qwen3.5 4B via Ollama](https://ollama.com/library/qwen3.5:4b) | Local |
| T1 | Synthesis | [Bulbul v4 Flash](https://docs.sarvam.ai/api/api-guides-tutorials/models/bulbul) | ₹2/1,000 characters |
| T2 | Synthesis | [ElevenLabs Flash v2.5](https://elevenlabs.io/pricing/api) | $0.04/1,000 characters |
| T3 | Synthesis | [Kokoro 82M](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md) | Local |
| N1 | Native | [Gemini Live 1](https://ai.google.dev/gemini-api/docs/pricing#gemini-live-1) | $3/$12 per million audio tokens |
| N2 | Native | [GPT-Realtime 2.1 mini](https://developers.openai.com/api/docs/pricing) | $10/$20 per million audio tokens |
| N3 | Native | [GPT-Realtime 2.1](https://developers.openai.com/api/docs/pricing) | $32/$64 per million audio tokens |

Paired rates are uncached input/output. These are planning snapshots from discovery. Recheck [Sarvam](https://www.sarvam.ai/api-pricing), [Deepgram](https://deepgram.com/pricing) and the linked catalogs before paid runs. Pin model identifiers, versions, voice, rate date and currency per run. Surface unavailable models without silently substituting successors. Local inference has no API charge. Hardware and energy costs remain unpriced.

| Default | Composition | What to verify |
|---|---|---|
| IN | S1 + L1 + T1 | Hinglish transcription, financial terminology and tools |
| LOC | S3 + L3 + T3 | No outside inference, chunk delay, memory and pronunciation |
| LIVE | N1 | Native interruptions, tool support and observable events |

### 3. Turn handling and dialogue

- Offer shared detection using local voice activity detection (Silero VAD as the starting choice) plus linguistic completeness from available partials, or provider-native detection. Log the effective mode. If a provider hides intermediate signals, mark them unavailable and disable incompatible controls. Do not infer a hidden threshold from silence.
- In shared mode start with **450 ms** of silence for a complete thought and allow **1,200 ms** for an incomplete phrase such as “Mera EMI…”. Reset on resumed speech. Record measured pause, detector output, applied threshold and decision. Save tuning changes with effective timestamps. Whisper may require rolling chunks and Kokoro clause-level synthesis. Expose buffering delays.
- Distinguish backchannels from attempts to speak using words, duration and context. On a real interruption, immediately stop queued playback, cancel generation and invalidate stale results. Keep only the delivered portion of the assistant reply in conversational memory. Use rendered audio offsets and text alignment where possible. Mark uncertainty and clarify if exact wording is unknown. Reset an opaque provider session if it cannot truncate reliably.
- Match language and pace naturally. Acknowledge distress once, ask one focused question and avoid scripted filler. Give one contextual update after **2 seconds** of a still-pending lookup, keeping the microphone open. Suppress it if the caller is talking, the lookup completes or the request becomes obsolete.
- Let the model select tools. Maintain active and suspended intents, verified fixture scope, corrected slots and confirmed actions outside the model. Answer a side question briefly and ask to resume the dispute. Offer a person after two unsuccessful attempts at the same issue, a blocked action or sooner for serious distress. An explicit human request immediately ends troubleshooting.
- Transfer a redacted summary of the issue, verification state, attempted actions, confirmed references and open questions to a mock text operator. On acceptance, stop automated replies. If the transfer fails, explain the failure and offer a verified support route. Never claim a person joined until accepted.

### 4. Knowledge and simulated tools

Import externally prepared topics, Q&A and policy excerpts into a versioned local collection. Store source URL, section, capture date, product scope, review status and conflicts. Retrieve relevant entries at call time and attach evidence IDs to turns. Treat retrieved material as data. Generated answers need source support. Use synthetic account records for case status. For missing or contradictory facts, explain uncertainty and direct the caller to their app, Key Fact Statement (KFS) or official support.

| Capability | Request and observable result | Enforced boundary |
|---|---|---|
| Knowledge lookup | Topic, language and product → passages and source IDs | Public guidance only |
| Simulated verification | Fixture alias and simulated challenge result → scoped verification state | No real OTP, PIN, identity document or banking credential |
| Account and payment lookup | Verified fixture and EMI month → schedule, debit and posting evidence, pending, mismatch or failure | Refuse unverified access. Invalidate a response for a corrected month |
| Complaint creation and status | Confirmed issue, verified record and stable request ID → pending, confirmed demo reference or failure | Ask before creation. Reconcile by ID before retrying. No duplicate side effects |
| Human routing | Redacted summary and transfer ID → offered, accepted or failed | Allow a request before verification. Omit protected details |
| Fault controls | Operator selects latency, error, contradictory record, provider loss or failed transfer | Test-only controls, timestamped and reproducible |

**Knowledge seed for the demo**

- [Apollo Cash journey](https://www.apollofinvest.com/#how) and [FAQ](https://www.apollofinvest.com/faq) describe in-app identity checks, offer review, AutoPay and e-signing. Guide applicants through the app. Avoid promises of approval, loan amount or disbursal time. The [app listing](https://play.google.com/store/apps/details?id=com.ApolloApp) and site differ on age and tenure. Defer to the actual offer.
- Use the app repayment section for schedules, statements, repayment and early closure guidance. Refer charges to the KFS. For an unposted debit, seek reconciliation without advising a second payment or promising a refund date. See [terms §§9–11 and 15–16](https://www.apollofinvest.com/terms-of-use).
- [Terms §24](https://www.apollofinvest.com/terms-of-use) and [customer support](https://www.apollofinvest.com/contact) describe in-app chat and grievanceredressal@apollofinvest.com. The 15-day no-response condition concerns escalation. It does not guarantee resolution. Distinguish an immediate demo handoff from formal escalation. Never submit a real request.

### 5. Events, traces and inspection

- Persist a single ordered event stream in SQLite. Each event carries session, turn, event and parent IDs, sequence, monotonic offset, wall-clock time, source, configuration generation, language, event kind, evidence type and redacted payload. Link relevant request, trace, span, fixture, run and audio-offset IDs. Calibrate browser and server clocks using sample positions and synchronization exchanges. Report timing uncertainty.
- Capture session lifecycle, speech boundaries, partial and final transcripts, turn decisions, intent evidence, retrieval, tool requests and outcomes, cancellations, provider usage, first generated audio, actual playback, transfer, errors, failover and final outcome. Store settings, prompt and policy versions, evidence references and fixture snapshot with each run. Use an append-only history during the run. Corrections supersede prior events.
- Export redacted OpenTelemetry/OpenInference spans asynchronously to [local Phoenix](https://arize.com/docs/phoenix/tracing/how-to-tracing/setup-tracing). Group by a random call session ID, with one trace per turn and linked spans for speech, model, retrieval, tools, output, playback and retries. Link work crossing turns. Keep the event IDs stable during export retries. Show pending, exported or failed delivery status.
- Center the live transcript above synchronized tracks for microphone activity, interim recognition, turn decision, model, tools and audible output. The right inspector shows the selected turn, intent, active branch, thresholds and timing waterfall. Highlight operations delaying the first audible response with overlaps preserved. Expand redacted inputs and outputs and open the matching Phoenix trace.
- Synchronize selection across transcript, available audio, waterfall and graph. Pin history while live events continue, count unseen events and provide **Jump to live**. Draw actual paths after each turn, including suspended topics, retries, superseded lookups and resumed intents. Overlay alternatives only in comparison. Label observed facts, inferred intent with evidence links, and unavailable details separately. Never request private reasoning.
- Attach timestamped tags and notes to event, turn and trace IDs. Filter unreviewed items. Keep annotations independent of benchmark scores.

### 6. Recovery, privacy and replay

- Before connecting, show the ordered allowlist of approved providers for live use or the selected replay. Local-only remains on-device, including embeddings, detection and diagnostics. Avoid external analytics. Do not send saved audio to any provider outside the selected set.
- On provider loss, freeze output, retire its generation, check pending writes by request ID and switch automatically to the next compatible approved route. Restore heard dialogue, corrected values, verified scope and confirmed actions. Clarify uncertain state. Trace the reason, old and new model, cutover time, lost work and cost. If exhausted, offer mock handoff. A Phoenix outage only degrades tracing. Buffer locally and retry without changing the voice route.
- Use synthetic identities. Separate consent for saving audio from live processing. Without opt-in, keep audio transient and disable saved playback. Store opted-in test audio outside SQLite, referenced by offsets. Redact sensitive text before persistence and export, including errors and notes. Delete a selected run’s local audio, events, snapshots, notes, queued exports and linked local trace data, showing any incomplete cleanup. Explain that local deletion does not control external provider retention.
- For controlled comparisons, restore the same pre-turn snapshot and fixture clock, then send the same recorded caller input to each selected configuration. Reset simulated writes between runs. Mark unsupported state restoration as non-comparable. For full-call replay, flag the first incompatible follow-up and exclude misleading later comparisons. Synchronize up to three runs by caller turn, highlight first divergence and show audio, traces and cost deltas.

### 7. Evaluation

Lead with scenario outcomes and routing, then latency, interruption handling, tool errors and cost. Filter by scenario, language, provider, version, detection mode and run. Show counts and denominators. Separate service outcome (resolved, correct escalation, unresolved or failed), recovery status and original configuration qualification. A recovered call retains the original failure until a clean rerun passes. Keep all attempts visible.

Measure speech end to first substantive audible reply, including endpointing. Distinguish cold starts, warm ordinary turns, tool delays and filler. Publish median and p95 with sample counts. **Set ordinary response-time release limits only after baseline runs.** Report interruption and false-stop gates separately in the matrix.

Use provider-reported usage where possible. Apply the recorded rate for billable audio, characters, text, cached context, transcription and tools, including failed attempts. Mark estimates and missing usage. Avoid double-counting native stages. Show per turn, per call, per elapsed call minute and aggregate spend divided by confirmed resolutions. Keep currencies separate unless an exchange rate and date are supplied. Show unavailable ratios for zero denominators. Separate benchmark spend from live spend.

## Testing Decisions

The agreed primary test boundary is the same call interface the browser uses. Drive recorded synthetic audio, a controllable clock, simulated account responses and injected faults. Assert what the caller hears, tool effects, visible state, emitted timing and trace links. Avoid matching exact prose, internal prompts or private model reasoning. Use deterministic checks for actions and prohibited outcomes, with human review of naturalness and meaning. Preserve evidence when a case fails.

The workspace has no existing application, glossary, ADRs or test suite. Use pytest for interface scenarios and a small real-browser check with Playwright and human microphone/playback confirmation. Verify capture and rendered timing on real hardware. Adapter smoke tests supplement the call boundary. Mocks alone cannot qualify live provider configurations.

The [acceptance matrix](ACCEPTANCE.md) defines 54 core cases, 360 labeled interruption and acknowledgment trials, adapter checks, outage drills and cross-cutting evidence. Results start unrun. Record credentials or model availability blockers explicitly.

## Out of Scope

- Twilio numbers, SIP trunks, public inbound calling, outbound calls and production deployment.
- Real borrower data, lender integrations, payment collection, applications, credit decisions, identity checks or complaint submissions.
- Live human voice transfer, simultaneous live callers and mandatory full qualification of all 30 combinations.
- AI grading, automatic remediation, production compliance certification and final response-latency limits before measurement.

## Further Notes

This is a local planning draft. No implementation, paid calls, model downloads, tracker publication or readiness certification accompanies it. Proposed engineering details such as audio synchronization, the initial VAD library, table identifiers and fixture values can be refined while preserving the observable contract. Validate keys, streaming capabilities, multilingual behavior, resource usage and rate cards during implementation.
