# Local speech for Caller-Agent

The studio selects **Local speech + script** when Whisper Tiny and Kokoro are available. Scripted EMI dialogue keeps the call local. Selecting **Local speech + Mistral** sends transcripts to Mistral. At startup the backend warms Whisper Tiny, the studio’s preferred Whisper checkpoint if different, and Kokoro in English and Hindi. These jobs run independently in the background.

Whisper uses CUDA FP16 with beam size 1 on supported GPUs and CPU INT8 with beam size 3 otherwise. Kokoro and Pocket use CUDA when PyTorch detects it. Set `LOCAL_SPEECH_DEVICE=cpu` and restart the backend to force CPU inference. The first call can still include model initialization time.

The browser mixes white noise and [LiveKit office ambience and typing](https://docs.livekit.io/agents/multimodality/audio/background-audio/) into playback only. Typing fades in after 650 ms of waiting for a reply or lookup. These effects stay out of captured PCM and playback acknowledgements.

| Engine ID | Download size | Speech coverage |
| --- | ---: | --- |
| `local-whisper-tiny` | 78 MB | Multilingual STT. Smallest option. [Model files](https://huggingface.co/Systran/faster-whisper-tiny/tree/main) |
| `local-whisper-base-en` | 145 MB | English only. Use the cached Systran faster-whisper-base.en main snapshot or set `LOCAL_WHISPER_BASE_EN_DIR`. |
| `local-whisper-base` | 148 MB | Multilingual STT. Start here for Hindi, Indian English and Hinglish trials. [Model files](https://huggingface.co/Systran/faster-whisper-base/tree/main) |
| `local-whisper-small` | 486 MB | Multilingual STT. Compare with Base if month names, amounts or mixed-language terms are missed. [Model files](https://huggingface.co/Systran/faster-whisper-small/tree/main) |
| `local-kokoro` | 327 MB plus two voice files | Hindi and approximate Hinglish. English uses the included American voice by default. [Model files](https://huggingface.co/hexgrad/Kokoro-82M/tree/main) |
| `local-pocket-indian-english` | 219 MB bfloat16, or 90.5 MB before unpacking | Indian English with the checkpoint's fixed `hindifullmale` voice. [Model files](https://huggingface.co/prasadvittaldev/pocket-tts-indian-english-male-indictts/tree/main) |

With automatic turns, Whisper decodes rolling snapshots in the background roughly every 640 ms and at the beginning of a pause. Resuming speech invalidates the pause result. Only the final transcript drives dialogue. Manual turns decode on demand. The backend checks configured directories, then backend/models, then cached Systran main snapshots in HF_HUB_CACHE or the default Hugging Face cache. The size column reports the downloadable checkpoint, and runtime memory usage varies. Whisper detects one dominant language per turn and may change script or miss loanwords during code-switching. Use shared VAD or the manual turn controls. [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Whisper model card](https://github.com/openai/whisper/blob/main/model-card.md)

Kokoro 82M uses the Hindi voice for Devanagari or a Hindi/Hinglish language hint. Its eSpeak grapheme-to-phoneme conversion can mispronounce Romanized Hindi and switch imperfectly across Hindi and English words. The publisher grades the Hindi voices C. [Kokoro voice card](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md)

The Indian English Pocket checkpoint is community-trained on SPRING Lab IndicTTS data. Its author reports errors on some names, numbers and longer sentences and flags separate training-corpus licensing for commercial use. Check the dataset and voice-reference terms before using this voice beyond a local evaluation. Its compact INT4 file reduces download size and is unpacked before inference. [Pocket Indian English model card](https://huggingface.co/prasadvittaldev/pocket-tts-indian-english-male-indictts), [Kyutai Pocket TTS](https://github.com/kyutai-labs/pocket-tts)

## Install on Windows

From the repository root, sync the backend and opt in to the Whisper runtime. The commands require network access to the package and model hosts. `--inexact` preserves any separately installed local TTS dependencies.

```powershell
uv sync --project backend --python 3.12 --extra whisper --inexact
$backendPython = '.\backend\.venv\Scripts\python.exe'
$modelRoot = Join-Path $env:LOCALAPPDATA 'Caller-Agent\models'
```

For Whisper Tiny, stage the files in the ignored backend model directory. Caller-Agent discovers that checkpoint on startup.

```powershell
uvx --from huggingface-hub hf download Systran/faster-whisper-tiny config.json model.bin tokenizer.json vocabulary.txt --local-dir .\backend\models\whisper-tiny
```

For Base or Small, use the corresponding Systran repository and set `LOCAL_WHISPER_BASE_DIR` or `LOCAL_WHISPER_SMALL_DIR` to its download directory. `LOCAL_WHISPER_TINY_DIR` overrides the default Tiny location.

For an NVIDIA GPU on Windows, install cuBLAS and CUDA PyTorch before installing Kokoro. These versions target the RTX 2060 with Python 3.12.

```powershell
uv pip install --python $backendPython nvidia-cublas-cu12
uv pip install --python $backendPython torch==2.8.0 --index-url https://download.pytorch.org/whl/cu126
```

For Hindi and Hinglish, install Kokoro and its small English pronunciation model. The Misaki dependency supplies the eSpeak NG bindings used by the Hindi voice.

```powershell
uv pip install --python $backendPython -r .\backend\requirements-local-kokoro.txt
& $backendPython -m spacy download en_core_web_sm
$env:LOCAL_KOKORO_DIR = Join-Path $modelRoot 'kokoro'
uvx --from huggingface-hub hf download hexgrad/Kokoro-82M config.json kokoro-v1_0.pth voices/hf_alpha.pt voices/af_heart.pt --local-dir $env:LOCAL_KOKORO_DIR
```

For Indian English, install Pocket TTS and download the checkpoint, config, tokenizer and author-supplied reference. The backend rewrites the config's model references to the staged local files when loading.

```powershell
uv pip install --python $backendPython -r .\backend\requirements-local-pocket.txt
$env:LOCAL_POCKET_DIR = Join-Path $modelRoot 'pocket-indian-english'
uvx --from huggingface-hub hf download prasadvittaldev/pocket-tts-indian-english-male-indictts config.yaml tokenizer.model voice_prompt.wav model_bf16.safetensors --local-dir $env:LOCAL_POCKET_DIR
```

The compact Pocket download is also supported after unpacking to `model.safetensors` with the publisher's unpacker. The [model card](https://huggingface.co/prasadvittaldev/pocket-tts-indian-english-male-indictts#the-86-mb-route) documents that conversion.

## Verify the call

1. Start the app with `powershell -ExecutionPolicy Bypass -File .\scripts\start-dev.ps1` from the same PowerShell session. The environment variables can also be set in the backend's ignored local `.env`.
2. Check `/api/stt/catalog` and `/api/tts/status` for the selected model. Install the listed runtime or files if the API reports a blocker. Availability checks inspect file and package presence. First inference also checks model compatibility.
3. Start a live call with the desired local STT and TTS and the local canned dialogue adapter. Select manual turns or shared VAD. Speak a synthetic test phrase such as “I meant the May EMI.” Repeat with “मैं मई की किस्त की बात कर रहा हूँ” and “मेरी May वाली EMI कट गई है” with Kokoro selected. Switch to Pocket only for an English reply.
4. Check the final transcript for the month and meaning. Listen to the reply and stop playback during a longer reply. Check the timeline for the selected engine, successful playback acknowledgement and cancellation. Repeat in a second call to compare warm and cold latency. Both voices send PCM one sentence at a time and start rendering the next piece during playback. Dialogue and policy checks complete before synthesis begins.

The automated adapter tests use synthetic audio and model doubles to verify snapshot reuse and invalidation, finalization, negotiated PCM, language routing, cancellation and local file checks. A Windows smoke check also used the staged multilingual Whisper Tiny checkpoint through `/ws/call`. It recovered the English phrase “I paid my May installment. Please check the payment record.” at 16 and 24 kHz with zero billable audio. Cold model load varied substantially between runs. This check covered synthetic English input and canned output. A separate synthetic English check exercised Whisper Tiny and Kokoro through the local scripted preset on an RTX 2060. Microphone playback, Hindi and Hinglish recognition, and fluent review remain to be verified.

## Compare warm local recognition

Run these commands from the repository root with the optional speech dependencies installed.

```powershell
.\backend\.venv\Scripts\python.exe backend\benchmark_local.py --pause 300 --trials 3
.\backend\.venv\Scripts\python.exe backend\benchmark_local.py --pause 750 --long-query --trials 1
```

The benchmark sends Kokoro-generated English PCM at microphone speed through the FastAPI test client's `/ws/call` connection. It skips the welcome and uses scripted dialogue and Kokoro output. Times measure the interval from the server committing a turn to receiving the first synthesized audio. They exclude silence detection, browser playback and network transport. The short question asks for a May payment check. Results on the local RTX 2060 with Whisper initialized before Kokoro were as follows.

| Whisper | First audio after commit, ms | Median, ms | May detected |
| --- | --- | --- | --- |
| Tiny | 299, 298, 167 | 298 | 3/3 |
| Base.en | 172, 312, 322 | 312 | 3/3 |
| Small | 161, 149, 132 | 149 | 3/3 |

All nine runs produced interim captions and reused the recognition result from the pause. This is a small sequential test with shared warm caches. In the two-sentence clip all models split the utterance even at 750 ms, and only Base.en preserved the month in the first sentence. Use manual turns for a controlled comparison of long utterances. The sample does not establish microphone quality, multilingual accuracy or a universal speed ranking.

## Local dialogue and streaming playback

In **Voice pipeline**, choose **Local · Qwen3 0.6B** or **Local · Qwen3.5 4B**. Both use Whisper Tiny and Kokoro. The scripted default stays available. On another machine, install the speech dependencies above, start Ollama on loopback and run the following commands for the models you want.

```powershell
ollama pull qwen3:0.6b
ollama pull qwen3.5:4b
```

The backend checks the local inventory at 127.0.0.1:11434. A missing model blocks that selection. It never substitutes a cloud model. By default the backend also preloads Qwen3 0.6B and its system and tool definitions. Set `LOCAL_OLLAMA_PRELOAD=qwen3.5:4b` in the backend environment to warm the larger model instead. A blank value disables Ollama startup work. Only one LLM is preloaded to limit memory use. A call opening also requests a warm-up of the selected Qwen model. Ollama can evict the model under memory pressure or after 30 minutes of inactivity.

The studio shows warming and failed stages. GET /api/health exposes the result of each startup job in model_warmup. This is a snapshot of startup work, not a guarantee that Ollama still holds the model. Initial GPU setup and prompt evaluation can still take minutes. Compare the second turn with the first and use synthetic details only. Small models may make mistakes with language or tool selection.

Ollama, Mistral and Sarvam feed checked sentences and natural clauses to speech synthesis while the remaining text is generated. The backend checks streamed text at punctuation boundaries. It never speaks reasoning blocks or raw tool argument deltas. Kokoro pre-renders a fixed set of common greetings and acknowledgements in RAM. Only matching model output can use them. Caller text and generated replies are never added to the cache. Unverified references or marked-up passages wait until the final reply check. One-sentence answers may finish generating before synthesis starts. Each speech request has a tts.requested event, with streaming_reply set for incremental playback. All segments share one playback generation, one end-of-stream flag and one final llm.reply_text event. The studio replaces the partial bubble with that final reply.

Run these commands from the repository root to measure two synthetic text turns through /ws/call. They use real local inference and report milliseconds to each synthesis request, completed dialogue, first received PCM and completed audio. They exclude microphone capture, transcription and speaker playback. For those, check speech_end_to_first_rendered_audio_ms in a browser call.

```powershell
Set-Location backend
.\.venv\Scripts\python.exe smoke_local_chat.py qwen3:0.6b
.\.venv\Scripts\python.exe smoke_local_chat.py qwen3.5:4b
```

For a browser measurement, run `.\.venv\Scripts\python.exe smoke_browser_audio.py` from the backend directory on Windows with Chrome installed. It starts a temporary loopback server, waits for model warm-up, and uses an isolated muted Chrome profile. It runs two greetings and a follow-up question. The meter detects audio above 1% of full scale downstream of the real PCM AudioWorklet. Compare speech with reply in each result. A smaller speech time indicates that the worklet rendered speech before the browser received the final reply event. The test excludes human perception, sound hardware, microphone capture and endpoint detection.

## Streaming and voice selection

[The Mistral chat guide](https://docs.mistral.ai/inference/conversations/chat-completion) documents incremental responses. The backend sends stream=true, extracts spoken text, and keeps reasoning blocks and function arguments out of speech synthesis. Select **Local speech + Mistral** for a hosted dialogue model with local recognition and Kokoro. This sends the synthetic transcript and dialogue context to Mistral and requires the backend key. Streaming does not bypass the verification and consent checks on tool execution.

[IISc Project Vaani](https://vaani.iisc.ac.in/models) lists DhVaani-0.5 for speech synthesis. Its [model card](https://huggingface.co/ARTPARK-IISc/DhVaani-0.5) lists 491 MB of weights, 24 kHz audio, 27 languages, a reference recording and transcript, and potential prosody issues with code-switching. The model repository requires access acceptance and lists CC BY-NC 4.0 despite the broader catalogue's MIT description. The optional setup below downloads a pinned revision and checks its files before loading the publisher’s custom code.

For a smaller Hindi-only comparison, [Piper Pratham medium](https://huggingface.co/rhasspy/piper-voices/blob/main/hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx) is a 63.5 MB ONNX voice. Its [voice card](https://huggingface.co/rhasspy/piper-voices/blob/main/hi/hi_IN/pratham/medium/MODEL_CARD) lists a noncommercial share-alike dataset licence. Piper is available for local comparison. The DhVaani entry stays blocked until the authorized installation is complete.

## Voice controls and testing

Open the studio's advanced stage controls and select a voice engine. The server supplies supported controls in GET /api/health under voice_controls. Send only modified values as providers.voice_settings in session.start. Controls are locked during a call and reset when the engine changes. Unsupported options and out-of-range values are rejected. Accent is selected through a specific voice.

| Engine | Controls |
| --- | --- |
| Kokoro | English and Hindi voice, speed |
| Piper | Speed, voice and rhythm variation, volume. Lessac for English, Pratham for Hindi |
| Pocket Indian English | Temperature and sampling steps. The native generator starts feeding frames before the sentence finishes |
| DhVaani | Steps, guidance, speed and seed. Requires authorized weights and a synthetic reference |
| Sarvam Bulbul v4 Flash | Persona, pitch, pace, temperature and loudness |
| Mistral Voxtral | Voice and delivery presets |

The TTS input uses spoken words for email punctuation, rupees and paise, dates, percentages and ordinary numbers. The display keeps the original values. Sensitive credential and long-number redaction runs first. Reference codes retain their digit sequence. Speech engines receive only checked phrases. Streaming does not imply token-by-token synthesis inside every engine.

To reproduce the local comparison on another Windows installation, install the base dependencies described above and run these commands from the project root.

```powershell
uv pip install --python backend/.venv/Scripts/python.exe -r backend/requirements-local-piper.txt -r backend/requirements-local-pocket.txt
hf download rhasspy/piper-voices hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx hi/hi_IN/pratham/medium/hi_IN-pratham-medium.onnx.json en/en_US/lessac/medium/en_US-lessac-medium.onnx en/en_US/lessac/medium/en_US-lessac-medium.onnx.json --local-dir backend/models/piper
hf download hexgrad/Kokoro-82M voices/bf_emma.pt voices/am_michael.pt voices/hm_omega.pt voices/hf_beta.pt --local-dir backend/models/kokoro
hf download prasadvittaldev/pocket-tts-indian-english-male-indictts config.yaml tokenizer.model voice_prompt.wav model_bf16.safetensors --local-dir backend/models/pocket
Set-Location backend
.\.venv\Scripts\python.exe benchmark_voices.py
.\.venv\Scripts\python.exe smoke_browser_audio.py local-piper
.\.venv\Scripts\python.exe smoke_browser_audio.py local-kokoro
```

LOCAL_TTS_PRELOAD defaults to local-kokoro,local-piper. Use a comma-separated list of installed engine IDs to change it. For example, setting it to local-piper warms just Piper for a lower-memory startup. Add local-pocket-indian-english to warm Pocket. Avoid preloading several GPU models together if memory is limited.

For DhVaani, the account must already have access on Hugging Face. Run the following from the project root using a private read login. The TorchAudio command matches this machine's Torch 2.8.0 CUDA 12.6 installation. The setup downloads the selected publisher files, verifies the manifest, stages Vocos and renders a synthetic Lessac reference. No caller recording is used.

```powershell
hf auth login
uv pip install --python backend/.venv/Scripts/python.exe torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu126 --no-deps
uv pip install --python backend/.venv/Scripts/python.exe -r backend/requirements-local-dhvaani.txt
backend/.venv/Scripts/python.exe backend/setup_dhvaani.py
```

The benchmark writes synthetic WAVs and timing JSON to backend/models/voice-comparison. It tests the public WebSocket with fixed English and Hindi sentences, then repeats the same English questions with local Qwen3 0.6B. For each configuration, it excludes one initial request and reports three warm trials. Speech onset estimates the first sample above 1% amplitude using frame arrival and playback offset. The muted Chrome test additionally measures real AudioWorklet rendering. Neither includes microphone capture, speech recognition or endpoint detection.
