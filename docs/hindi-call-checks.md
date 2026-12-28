# Hindi and English call checks

Use the Sarvam or Mistral Realtime preset with English & Hindi (Auto) and automatic turns. Browser playback and room noise still need a microphone check before recording.

## Live checks

Run from the repository root in PowerShell. Both commands use paid backend providers. Each synthesizes its own mixed-language EMI question followed by an English follow-up. The public /ws/call client sends paced PCM and simulates playback acknowledgements. Remove --hands-free to isolate manual endpointing.

```powershell
Set-Location backend
.\.venv\Scripts\python.exe smoke_switch.py --live in-sarvam-live --hands-free
.\.venv\Scripts\python.exe smoke_switch.py --live mistral-realtime --hands-free
```

Final hands-free run in ms from synthetic clip end, excluding the appended silence. Each cell gives STT final / first outbound PCM. These are individual measurements, not distributions or speaker latency.

| Preset | Mixed Hindi | English |
| --- | --- | --- |
| Sarvam | 517 / 1548 | 696 / 1290 |
| Mistral Realtime | 886 / 3996 | 1113 / 3035 |

Both returned the EMI question and an independent English follow-up in the final run. Earlier Voxtral runs misheard the first Hindi word and the agent inferred May. Verify dates before relying on a reply. Local Whisper Small produced inaccurate Hindi on the original recording even with Hindi pinned.

Saaras partial and final events accept text and the older transcript field. The call manager skips empty live transcripts. Voxtral releases completed sockets in the background. The existing call schema is unchanged.

## SraVaani 1.5

This adds local-sravaani-15 to the Transcription selector. It reprocesses rolling snapshots in memory during automatic turns. It is not a native streaming decoder. The language selector now restricts output scripts for English, Hindi and mixed speech. All supported languages leaves decoding unrestricted. The installed model passed a real /ws/call recognition test with canned downstream stages.

Accept the [model terms](https://huggingface.co/ARTPARK-IISc/SraVaani-1.5) privately. From backend, sign in without adding a token to Git credentials and run the installer. The installer loads pinned custom model code in the backend. The model directory is ignored by Git.

```powershell
.\.venv\Scripts\hf.exe auth login
.\.venv\Scripts\python.exe setup_sravaani.py
```

Restart the backend and select SraVaani 1.5 under Transcription. Keep dialogue and voice selections explicit. If the model is missing, /api/health lists the blocker and /ws/call rejects startup without substituting Whisper.

## Offline checks

From the repository root in PowerShell.

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m pytest -q --tb=short
.\.venv\Scripts\python.exe -m pytest -q tests/test_sravaani.py tests/test_local_speech_adapters.py tests/test_mistral_adapters.py tests/test_stt_saaras_v4.py tests/test_voice_catalog.py --tb=short
Set-Location ../frontend
npm run typecheck
npm test
```

The full backend suite passed 233 tests before two more regression cases were added. The final targeted run passed 60 tests. Frontend type checking and all 54 frontend tests passed.

## Recorded Hindi benchmark

The recording was Caller-Agent_1.mp4, from 508.8 through 518.2 seconds. The test used the same 150,400 mono samples at 16 kHz in all runs. I listened to the clip and used a 31-word reference with Hindi in Devanagari and English in Latin script. The score is word-level Levenshtein distance divided by 31 after lowercasing and ignoring punctuation except internal apostrophes. It includes fillers and the false start. Translating or switching scripts counts as an error. This one utterance cannot establish general model accuracy.

| Recognizer | Word edits | First partial from feed start, ms | Final after last frame, ms |
| --- | --- | --- | --- |
| SraVaani 1.5, en-hi, CUDA | 4 | 756, 732, 760 | 188, 206, 155 |
| Saaras v4, auto codemix | 0 | 2028, 2214, 2199 | 373, 403, 368 |
| Voxtral Realtime 3.1, en-hi | 26 | 1933, 2988, 4146 | 646, 1060, 783 |

Each recognizer repeated its own transcript on all three runs. Saaras retained the app problem and the English ending. SraVaani substituted आप for app and the app rent for this happening. Voxtral turned the mixed question into an unrelated English interpretation. A separate Hindi-pinned Voxtral run finalized in 395 ms and recovered much of the Hindi in Latin script, but still lost app and misheard the ending. Unrestricted SraVaani retained the same errors.

The test paced 20 ms frames with explicit turn ends. The first partial is the first nonempty result observed during push_audio. Connection setup before feeding, endpoint detection, dialogue, TTS and playback are excluded from finalization. Saaras start_turn took 3099, 470 and 381 ms. Voxtral connects on first audio. Local startup took 19.465 s with the revised warmup. PyTorch warned of non-contiguous RNN weights. The local public socket test returned hi-IN and the same text. The 33 targeted tests passed.

SraVaani weights came from the pinned IISc revision in setup_sravaani.py. The standard download stalled here. Ranged requests retrieved the same file and the SHA-256 matched 2075df0a9229b3e445e4d209d90a01a9d3f747ca01bcdb58ed183aa3368002aa. The model is already installed. To warm at backend startup, set $env:LOCAL_SRAVAANI_PRELOAD='1' before starting the server and wait for ready in /api/health. The default remains on-demand loading.

Run from backend in PowerShell. Only --live sends the excerpt externally and incurs provider usage. The test WAV is temporary.

```powershell
$env:HF_MODULES_CACHE="$PWD/models/hf_modules"
$clip = Join-Path $env:TEMP 'caller-agent-hindi-test.wav'
& "$HOME/.stacher/ffmpeg.exe" -v error -ss 508.8 -t 9.4 -i ../demo_vids/Caller-Agent_1.mp4 -ac 1 -ar 16000 $clip
.\.venv\Scripts\python.exe benchmark_switch.py $clip
.\.venv\Scripts\python.exe benchmark_switch.py $clip --live
.\.venv\Scripts\python.exe benchmark_switch.py $clip --live --hi
.\.venv\Scripts\python.exe -m pytest -q tests/test_sravaani.py tests/test_voice_catalog.py tests/test_local_speech_adapters.py --tb=short
Remove-Item -LiteralPath $clip
```
