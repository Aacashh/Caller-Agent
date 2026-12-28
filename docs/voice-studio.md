# Voice Studio demo

## Share the guided demo

Use the repository root as the Vercel project root. The checked-in `vercel.json` runs `npm ci --prefix frontend` and `npm --prefix frontend run build:demo`, and publishes only `frontend/dist`. No credentials or server environment variables are needed. Preview the same build locally with the following commands.

```powershell
npm --prefix frontend run build:demo
npm --prefix frontend run preview -- --port 5183
```

Open http://127.0.0.1:5183. Use Next turn to follow the synthetic EMI case. The player contains four standalone samples synthesized using Voxtral Mini TTS 3.1, Ananya. Model Rates and System Design work without a backend. The guided build has no microphone, live inference or private history. The public files come from the scripted fixture. No recording from an operator’s call is included. If the script changes, regenerate the sample with `backend\.venv\Scripts\python.exe backend\build_demo_sample.py --render-audio`. This makes four paid speech requests.

## Run a live call on Windows

Use the [local launch command](../README.md#launch-both-services-single-command). Choose a voice pipeline and press **Start Call**. Local speech and scripted dialogue are selected when Whisper Tiny and Kokoro are ready. The offline sample uses test audio. Type questions in that mode because it cannot recognize what you say.

**Inbound** opens with a question after microphone setup. Ask about fees, a loan application, a refund or support. For an account example, say "My May payment is missing." When prompted, use the demo name Aarav and code word kavach. A request for a person returns support guidance. This simulation cannot place phone calls or connect a human.

**Outbound** exposes four borrower scenarios and test messages. The agent checks whether it is a good time to talk. Try "Yes", "Aarav demo kavach", "My June EMI shows overdue", "I meant May, not June", and "Yes, file the complaint". Use synthetic data only.

Under **Call settings**, switch Transcription to Whisper Base.en for English or Small for multilingual trials. Automatic turns show live captions. Complete and unfinished pauses default to 300 and 800 ms. Increase these for longer pauses or choose manual turns. Mistral Realtime provides hosted streaming recognition.

For WebSocket clients, send optional `providers.call_direction` in `session.start`. Use `inbound` without a dialogue fixture, or `outbound` with a supported `providers.dialogue_fixture_id`. Send `{"type":"call.ready"}` once playback is ready. The opening appears in the transcript and the normal audio stream. Clients omitting direction keep the original caller-first behavior.

Set `MISTRAL_KEY` or `SARVAM_API_KEY` in the ignored root .env as needed. Readiness checks local files, installed packages and key presence. A ready status cannot guarantee that an account has model access or quota. Mistral and Sarvam are separate cloud services. Their selected stages receive the audio, conversation with tool results, or reply text required for that stage. Only the scripted local route keeps all inference on the backend host. See [local speech setup, size, language and license notes](local-speech.md). The Pocket voice requires English. Kokoro uses Hindi voices for Hindi and an American voice for English.

## Inspect a call

Expand Estimated cost for audio minutes, token counts, synthesized characters and stage means. Transcription time starts at the end of the turn. Dialogue includes tool rounds. Speech synthesis ends at the first returned audio chunk. Average reply time measures speech end to first browser-rendered audio when acknowledged. Missing measurements display a dash. A fixture uses simulated timings. Local inference has zero API fee, excluding hardware and electricity.

The shared [model catalog](../backend/app/voice_models.json) uses the standard [Mistral](https://docs.mistral.ai/inference/pricing) and [Sarvam](https://www.sarvam.ai/api-pricing) rates on 26 December 2026. The app estimates spend from reported or submitted audio length, input and output tokens, available cache counts and requested characters. A request may be billed differently after errors, cancellation, rounding, credits or taxes. INR and USD are summed independently. The stage rate snapshot in `session.started` keeps history reproducible. Older sessions without a snapshot use the current catalog.

`GET /api/health` includes `model_blockers` by provider ID. `GET /api/voice/presets`, `/api/stt/catalog` and `/api/tts/status` list the routes and speech engines. Existing `/ws/call` clients can set `providers.preset_id` or explicit `stt`, `llm` and `tts`. History and exports add `cost_usd`, `latency_ms` and `usage_incomplete` to usage summaries.

## Reproduce the checks

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m pytest -q
Pop-Location
npm --prefix frontend test
npm --prefix frontend run build
npm --prefix frontend run build:demo
```

For optional paid synthetic checks, run from the repository root.

```powershell
backend\.venv\Scripts\python.exe backend\smoke_mistral.py --live
backend\.venv\Scripts\python.exe backend\smoke_mistral.py --live --realtime
```

These exercises use the public WebSocket with transient synthetic input. They verify transcription and returned PCM frames. The separately synthesized input costs extra and is excluded from the simulated call estimate. The script has no physical playback acknowledgment. These examples do not qualify a provider against the full acceptance matrix.
