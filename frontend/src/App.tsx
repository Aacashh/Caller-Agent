import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AudioEngine,
  classifyMicrophoneError,
  type MicErrorInfo,
} from "./audio/audioEngine.ts";
import { DEFAULT_CALL_SOUND_OPTIONS, type AmbiencePreset } from "./audio/callSounds.ts";
import {
  CallClient,
  DEFAULT_AUDIO_FORMAT_REQUEST,
  fetchBackendHealth,
} from "./client/callClient.ts";
import { AudioFrameFlags } from "./contracts/audioFrame.ts";
import type {
  AudioFormat,
  CallEvent,
  HealthResponse,

} from "./contracts/protocol.ts";
import type { CallPhase } from "./features/call/CallControls.tsx";
import {
  INITIAL_PLAYBACK,
  reducePlaybackEvent,
  type PlaybackSnapshot,
} from "./features/playback/playbackTiming.ts";
import {
  INITIAL_TRANSCRIPT_STATE,
  applyCallEventToTranscript,
  applyTranscriptError,
  clearTranscriptError,
  type TranscriptState,
} from "./features/transcript/transcriptReducer.ts";
import type { TurnMode } from "./features/turntaking/turntakingTypes.ts";
import { LiveCallTab } from "./features/studio/LiveCallTab.tsx";
import { SystemDesignTab } from "./features/studio/SystemDesignTab.tsx";
import { TraceHistoryTab } from "./features/studio/TraceHistoryTab.tsx";
import {
  buildLocalSessionExport,
  computeLiveSessionCost,
  downloadJson,
  formatDuration,
} from "./features/studio/studioUtils.ts";
import "./features/studio/studio.css";
import { PipelinePicker, StageControls, CallMetrics } from "./features/studio/Pipeline.tsx";
import { models, stages, preset, matchPreset, blocker, type Selection } from "./features/studio/catalog.ts";
import { StudioIcon } from "./features/studio/StudioIcon.tsx";

import { RateGuide, Walkthrough } from "./features/studio/Walkthrough.tsx";
const demo = import.meta.env.MODE === "demo";

type StudioTab = "live" | "history" | "system";

export function App() {
  const [activeTab, setActiveTab] = useState<StudioTab>("live");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [phase, setPhase] = useState<CallPhase>("idle");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [callsCompleted, setCallsCompleted] = useState(0);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const [playback, setPlayback] = useState<PlaybackSnapshot>(INITIAL_PLAYBACK);
  const [events, setEvents] = useState<CallEvent[]>([]);
  const [transcript, setTranscript] = useState<TranscriptState>(INITIAL_TRANSCRIPT_STATE);
  const [micError, setMicError] = useState<MicErrorInfo | null>(null);
  const [sessionRejectedMsg, setSessionRejectedMsg] = useState<string | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  // Real-time RMS audio levels from AudioWorklet
  const [inputLevel, setInputLevel] = useState(0);
  const [outputLevel, setOutputLevel] = useState(0);

  // Active call duration timer
  const [callStartedAt, setCallStartedAt] = useState<number | null>(null);
  const [elapsedMs, setElapsedMs] = useState(0);

  // Mode & pipeline selection
  const [voiceSettings, setVoiceSettings] = useState<Record<string, number | string>>({});
  const [selection, setSelection] = useState<Selection>(() => preset("in-fixture-offline"));
  const chooseInitialPreset = useRef(true);
  const { stt: sttProvider, llm: dialogueProvider, tts: ttsProvider } = selection;
  const selectedPresetId = matchPreset(selection);
  const hasLiveStage = stages.some(s => !!models[selection[s]].rate) ||
    stages.every(s => models[selection[s]].provider === "local");
  const startBlocked = stages.some(s => blocker(selection[s], health) !== null);
  const [direction, setDirection] = useState<"inbound" | "outbound">("inbound");
  const [dialogueFixtureId, setDialogueFixtureId] = useState<string>("velora-emi-may-june-v1");
  const [sttLanguage, setSttLanguage] = useState<string>("en-hi");
  const [turnMode, setTurnMode] = useState<TurnMode>("shared_vad");
  const [completeSilenceMs, setCompleteSilenceMs] = useState(450);
  const [unfinishedSilenceMs, setUnfinishedSilenceMs] = useState(1200);
  const [lookupDelayMs, setLookupDelayMs] = useState(0);
  const [ambiencePreset, setAmbiencePreset] = useState<AmbiencePreset>(DEFAULT_CALL_SOUND_OPTIONS.preset);
  const [ambienceVolume, setAmbienceVolume] = useState<number>(DEFAULT_CALL_SOUND_OPTIONS.volume);
  const [typingSoundsEnabled, setTypingSoundsEnabled] = useState<boolean>(DEFAULT_CALL_SOUND_OPTIONS.typingEnabled);
  const [backchannelsEnabled, setBackchannelsEnabled] = useState<boolean>(
    DEFAULT_CALL_SOUND_OPTIONS.backchannelsEnabled,
  );

  const clientRef = useRef<CallClient | null>(null);
  const audioRef = useRef<AudioEngine | null>(null);
  const generationTurnsRef = useRef<Map<number, string>>(new Map());
  const negotiatedFormatRef = useRef<AudioFormat | null>(null);
  const activeGenerationRef = useRef<number>(0);
  const minValidGenerationRef = useRef<number>(1);
  const callWentLiveRef = useRef<boolean>(false);

  const pipelineProps = {
    health, value: selection, locked: phase !== "idle",
    onChange: (next: Selection) => {
      chooseInitialPreset.current = false;
      if (next.tts !== ttsProvider) setVoiceSettings({});
      setSelection(next);
      setErrorBanner(null);
      setSessionRejectedMsg(null);
      setTranscript(prev => clearTranscriptError(prev));
    },
  };

  const refreshHealth = useCallback(async () => {
    try {
      const current = await fetchBackendHealth();
      setHealth(current);
      if (chooseInitialPreset.current) {
        chooseInitialPreset.current = false;
        const local = preset("local-scripted");
        const bestLocalStt = (["local-whisper-small", "local-whisper-base", "local-whisper-tiny"] as const).find(
          (id) => blocker(id, current) === null,
        );
        const preferred: Selection = bestLocalStt ? { ...local, stt: bestLocalStt } : local;
        if (stages.every(stage => blocker(preferred[stage], current) === null)) setSelection(preferred);
      }
    } catch {
      setHealth(null);
    }
  }, []);

  useEffect(() => {
    if (demo) return;
    void refreshHealth();
    const timer = window.setInterval(() => {
      void refreshHealth();
    }, 5000);
    return () => {
      window.clearInterval(timer);
      void audioRef.current?.stopAndRelease();
      clientRef.current?.close();
    };
  }, [refreshHealth]);

  // Sync live call ambience, typing, and engagement cue preferences immediately during active calls
  useEffect(() => {
    audioRef.current?.updateCallSounds({
      preset: ambiencePreset,
      volume: ambienceVolume,
      typingEnabled: typingSoundsEnabled,
      backchannelsEnabled,
    });
  }, [ambiencePreset, ambienceVolume, typingSoundsEnabled, backchannelsEnabled]);

  // Active call timer tick
  useEffect(() => {
    if (phase !== "live" || callStartedAt === null) return;
    const id = window.setInterval(() => {
      setElapsedMs(Date.now() - callStartedAt);
    }, 500);
    return () => window.clearInterval(id);
  }, [phase, callStartedAt]);

  const handleServerEvent = useCallback((event: CallEvent) => {
    audioRef.current?.onCallEvent(event.type, event.payload);
    setTranscript((prev) => applyCallEventToTranscript(prev, event));

    if (event.type === "session.started") {
      setEvents([event]);
      setSessionId(event.session_id);
      const audioPayload = event.payload.audio as AudioFormat | undefined;
      if (audioPayload) {
        negotiatedFormatRef.current = audioPayload;
      }
      setTranscript(INITIAL_TRANSCRIPT_STATE);
      generationTurnsRef.current.clear();
      minValidGenerationRef.current = 1;
      activeGenerationRef.current = 0;
      callWentLiveRef.current = false;
      setActiveTurnId(null);
      setPlayback(INITIAL_PLAYBACK);
      setSessionRejectedMsg(null);
      setErrorBanner(null);
      setElapsedMs(0);
      return;
    }

    if (event.type === "error") {
      setErrorBanner(String(event.payload.message ?? event.payload.code ?? "A call stage failed."));
    }
    setEvents((prev) => [...prev, event]);

    if (event.type === "turn.started" && event.turn_id) {
      setActiveTurnId(event.turn_id);
      return;
    }

    if (event.type === "turn.ended") {
      setActiveTurnId(null);
      return;
    }

    if (event.type === "tts.requested") {
      if (event.playback_generation < minValidGenerationRef.current) return;
      activeGenerationRef.current = event.playback_generation;
      if (event.turn_id) {
        generationTurnsRef.current.set(event.playback_generation, event.turn_id);
      }
      setPlayback((prev) => reducePlaybackEvent(prev, event));
      return;
    }

    if (event.type === "tts.first_audio_received") {
      if (event.playback_generation < minValidGenerationRef.current) return;
      setPlayback((prev) => reducePlaybackEvent(prev, event));
      return;
    }

    if (event.type === "tts.audio_started") {
      if (event.playback_generation < minValidGenerationRef.current) return;
      activeGenerationRef.current = event.playback_generation;
      if (event.turn_id) {
        generationTurnsRef.current.set(event.playback_generation, event.turn_id);
      }
      setPlayback((prev) => reducePlaybackEvent(prev, event));
      return;
    }

    if (
      event.type === "tts.audio_completed" ||
      event.type === "playback.started" ||
      event.type === "playback.progress" ||
      event.type === "playback.completed"
    ) {
      if (event.playback_generation > 0 && event.playback_generation < minValidGenerationRef.current) {
        return;
      }
      setPlayback((prev) => reducePlaybackEvent(prev, event));
      return;
    }

    if (event.type === "playback.cancelled") {
      const minValid = Number(event.payload.min_valid_generation ?? event.playback_generation + 1);
      minValidGenerationRef.current = Math.max(minValidGenerationRef.current, minValid);
      audioRef.current?.flushPlayback(minValidGenerationRef.current);
      if (activeGenerationRef.current < minValidGenerationRef.current) {
        activeGenerationRef.current = 0;
      }
      setPlayback((prev) => reducePlaybackEvent(prev, event));
      return;
    }

    if (event.type === "error" && event.source === "tts") {
      if (event.playback_generation > 0 && event.playback_generation < minValidGenerationRef.current) {
        return;
      }
      activeGenerationRef.current = 0;
      setPlayback((prev) => reducePlaybackEvent(prev, event));
      return;
    }

    if (event.type === "session.ended") {
      const reason = String(event.payload.reason ?? "");
      if (callWentLiveRef.current && reason !== "microphone_error") {
        setCallsCompleted((count) => count + 1);
      }
      callWentLiveRef.current = false;
      setPhase("idle");
      setCallStartedAt(null);
      setInputLevel(0);
      setOutputLevel(0);
      setActiveTurnId(null);
      activeGenerationRef.current = 0;
      setPlayback((prev) => reducePlaybackEvent(prev, event));
    }
  }, []);

  const teardownLocalResources = useCallback(async (expectedClient?: CallClient) => {
    if (expectedClient && clientRef.current !== expectedClient) {
      return;
    }
    const audio = audioRef.current;
    audioRef.current = null;
    await audio?.stopAndRelease();
    clientRef.current?.close();
    clientRef.current = null;
    negotiatedFormatRef.current = null;
    generationTurnsRef.current.clear();
    setActiveTurnId(null);
    setInputLevel(0);
    setOutputLevel(0);
    activeGenerationRef.current = 0;
  }, []);

  const handleStartCall = useCallback(async () => {
    setMicError(null);
    setErrorBanner(null);
    setSessionRejectedMsg(null);
    setPhase("connecting");

    let rejected = false;
    const client = new CallClient({
      onEvent: handleServerEvent,
      onAudioFrame: (frame) => {
        const isFinal = Boolean(frame.flags & AudioFrameFlags.END_OF_STREAM);
        const turnId = generationTurnsRef.current.get(frame.playbackGeneration) ?? null;
        audioRef.current?.enqueuePlayback(
          frame.payload,
          frame.playbackGeneration,
          frame.sampleOffset,
          isFinal,
          turnId,
        );
      },
      onRejected: (msg) => {
        rejected = true;
        setSessionRejectedMsg(msg.message);
        setPhase("idle");
      },
      onError: (msg) => {
        audioRef.current?.onCallEvent("error");
        setErrorBanner(`${msg.code}: ${msg.message}`);
        if (
          msg.code === "missing_sarvam_api_key" ||
          msg.code.startsWith("stt_") ||
          msg.code.includes("stt")
        ) {
          setTranscript((prev) =>
            applyTranscriptError(prev, {
              code: msg.code,
              message: msg.message,
              recoverable: true,
              sessionId: null,
            }),
          );
        }
      },
      onClose: () => {
        if (clientRef.current === client) {
          void audioRef.current?.stopAndRelease();
          setPhase("idle");
          setCallStartedAt(null);
          setInputLevel(0);
          setOutputLevel(0);
          void refreshHealth();
        }
      },
    });
    clientRef.current = client;

    const requestedAudioFormat =
      ttsProvider.startsWith("local-") || ttsProvider === "voxtral-mini-tts-3-1"
        ? { ...DEFAULT_AUDIO_FORMAT_REQUEST, sample_rate_hz: 24000 as const }
        : DEFAULT_AUDIO_FORMAT_REQUEST;

    try {
      await client.connectAndStart(requestedAudioFormat, hasLiveStage ? "live" : "fixture", {
        providers: {
          ...(selectedPresetId ? { preset_id: selectedPresetId } : {}),
          simulation_acknowledged: true,
          linked_demo_account: direction === "inbound",
          call_direction: direction,
          ...(direction === "outbound" ? { dialogue_fixture_id: dialogueFixtureId } : {}),
          stt: sttProvider,
          stt_language:
            sttProvider === "local-whisper-base-en" && sttLanguage === "hi-IN"
              ? "en-IN"
              : sttLanguage,
          ...(sttProvider.endsWith("saaras-v4") ? { stt_mode: "codemix" as const } : {}),
          ...(dialogueProvider !== "canned-local"
            ? {
                llm: dialogueProvider,
              }
            : {}),
          tts: ttsProvider,
          ...(Object.keys(voiceSettings).length ? { voice_settings: voiceSettings } : {}),
          turn_mode: turnMode,
          complete_silence_ms: completeSilenceMs,
          unfinished_silence_ms: unfinishedSilenceMs,
          lookup_delay_ms: lookupDelayMs,
          slow_update_ms: 2000,
        },
        ...(direction === "outbound" && sttProvider === "fixture-saaras-v4" ? { fixtureId: "emi-hx" } : {}),
      });
    } catch (err) {
      await teardownLocalResources();
      setPhase("idle");
      if (!rejected) {
        setErrorBanner(err instanceof Error ? err.message : "Failed to start local session.");
      }
      return;
    }

    const negotiated = negotiatedFormatRef.current ?? {
      ...DEFAULT_AUDIO_FORMAT_REQUEST,
      sample_width_bytes: 2,
      samples_per_frame: 320,
      bytes_per_frame: 640,
    };

    const audio = new AudioEngine({
      onCaptureFrame: (pcmBytes, sampleOffset) => {
        if (direction === "inbound" && models[sttProvider].provider === "fixture") return;
        client.sendInboundAudio(pcmBytes, sampleOffset, false);
      },
      onPlaybackAck: (ack) => {
        client.sendPlaybackAck(ack);
      },
      onAudioLevel: ({ inputLevel: inLvl, outputLevel: outLvl }) => {
        setInputLevel(inLvl);
        setOutputLevel(outLvl);
      },
    });
    audioRef.current = audio;

    try {
      await audio.acquireAndStart(negotiated, {
        preset: ambiencePreset,
        volume: ambienceVolume,
        typingEnabled: typingSoundsEnabled,
        backchannelsEnabled,
      });
      callWentLiveRef.current = true;
      setCallStartedAt(Date.now());
      client.syncClock();
      client.callReady();
      setPhase("live");
      void refreshHealth();
      if (!demo && models[ttsProvider]?.provider !== "fixture") {
        void fetch("/api/audio/backchannels", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            provider: ttsProvider,
            sample_rate_hz: negotiated.sample_rate_hz,
            language: sttLanguage,
            voice_settings: Object.keys(voiceSettings).length ? voiceSettings : undefined,
          }),
        })
          .then((res) => (res.ok ? res.json() : null))
          .then((bank) => {
            if (bank && audioRef.current === audio) {
              audio.loadBackchannels(bank);
            }
          })
          .catch(() => {
            // Optional engagement cues must never disrupt a live call.
          });
      }
    } catch (err) {
      callWentLiveRef.current = false;
      setMicError(classifyMicrophoneError(err));
      if (client.isOpen) {
        await client.endSessionAndWait("microphone_error", 250);
      }
      await teardownLocalResources(client);
      if (clientRef.current === null) {
        setPhase("idle");
      }
      void refreshHealth();
    }
  }, [
    ambiencePreset,
    ambienceVolume,
    completeSilenceMs,
    direction,
    dialogueFixtureId,
    dialogueProvider,
    handleServerEvent,
    hasLiveStage,
    lookupDelayMs,
    refreshHealth,
    selectedPresetId,
    sttLanguage,
    sttProvider,
    teardownLocalResources,
    ttsProvider,
    voiceSettings,
    turnMode,
    typingSoundsEnabled,
    backchannelsEnabled,
    unfinishedSilenceMs,
  ]);

  const handleApplyLiveSettings = useCallback(() => {
    clientRef.current?.updateTurnTakingConfig({
      completeSilenceMs,
      unfinishedSilenceMs,
    });
    clientRef.current?.updateLookupConfig({
      lookupDelayMs,
      slowUpdateMs: 2000,
    });
  }, [completeSilenceMs, lookupDelayMs, unfinishedSilenceMs]);

  const handleSendTextTurn = useCallback((text: string) => {
    clientRef.current?.submitTextTurn(text);
  }, []);

  const handleStartTurn = useCallback(() => {
    clientRef.current?.startTurn();
  }, []);

  const handleEndTurn = useCallback(() => {
    clientRef.current?.endTurn();
  }, []);

  const handleStopPlayback = useCallback(() => {
    const gen = activeGenerationRef.current || undefined;
    if (gen) {
      minValidGenerationRef.current = Math.max(minValidGenerationRef.current, gen + 1);
    }
    audioRef.current?.flushPlayback(gen ? gen + 1 : undefined);
    clientRef.current?.cancelPlayback(gen, "operator_stop");
    activeGenerationRef.current = 0;
    setPlayback((prev) => ({
      ...prev,
      minValidGeneration: gen ? Math.max(prev.minValidGeneration, gen + 1) : prev.minValidGeneration,
      status: "cancelled",
    }));
  }, []);

  const handleHangUp = useCallback(async () => {
    const client = clientRef.current;
    const audio = audioRef.current;
    setPhase("ending");
    audio?.flushPlayback();
    await audio?.stopAndRelease();
    if (client?.isOpen) {
      await client.endSessionAndWait("hangup", 400);
    }
    if (clientRef.current === client) {
      await teardownLocalResources(client ?? undefined);
      setPhase("idle");
      setCallStartedAt(null);
    }
    void refreshHealth();
  }, [refreshHealth, teardownLocalResources]);

  const sessionCost = useMemo(
    () =>
      computeLiveSessionCost(events, {
        presetId: selectedPresetId,
        stt: sttProvider,
        llm: dialogueProvider,
        tts: ttsProvider,
      }),
    [events, selectedPresetId, sttProvider, dialogueProvider, ttsProvider],
  );

  const handleSaveTrace = useCallback(() => {
    const payload = buildLocalSessionExport(sessionId, events, sessionCost);
    downloadJson(`trace-${sessionId ?? "live-session"}.json`, payload);
  }, [sessionId, events, sessionCost]);

  return (
    <div className="studio-shell">
      {/* Minimal Top Bar */}
      <header className="studio-topbar">
        <div className="studio-topbar-inner">
          <div className="brand-group">
            <div className="brand-mark" aria-hidden="true">
              <StudioIcon name="wave" size={21} />
            </div>
            <div>
              <div className="brand-title">Velora Finserve</div>
              <p className="brand-subtitle">Voice Agent Studio</p>
            </div>
          </div>

          <nav className="studio-nav-pills" role="tablist" aria-label="Studio views">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "live"}
              className={`nav-pill ${activeTab === "live" ? "is-active" : ""}`}
              onClick={() => setActiveTab("live")}
            >
              {demo ? "Sample Call" : "Live Call"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "history"}
              className={`nav-pill ${activeTab === "history" ? "is-active" : ""}`}
              onClick={() => setActiveTab("history")}
            >
              {demo ? "Model Rates" : "Trace History"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "system"}
              className={`nav-pill ${activeTab === "system" ? "is-active" : ""}`}
              onClick={() => setActiveTab("system")}
            >
              System Design
            </button>
          </nav>

          <div className="topbar-status-group">
            <span
              className={`status-pill ${demo || health ? "is-ok" : "is-err"}`}
              data-testid="health-badge"
            >
              <span className="status-dot" />
              {demo ? "Guided demo" : health ? "Backend OK" : "Backend Offline"}
            </span>
            {phase !== "idle" && (
              <span className="status-pill is-live">
                <span className="status-dot" />
                {phase === "live" ? formatDuration(elapsedMs) : phase.toUpperCase()}
              </span>
            )}
          </div>
        </div>
      </header>

      <main className="studio-container">
        {demo && activeTab === "live" && <Walkthrough />}
        {demo && activeTab === "history" && <RateGuide />}
        {!demo && activeTab === "live" && (
          <LiveCallTab
            phase={phase}
            sessionId={sessionId}
            callsCompleted={callsCompleted}
            activeTurnId={activeTurnId}
            events={events}
            transcript={transcript}
            playback={playback}
            inputLevel={inputLevel}
            outputLevel={outputLevel}
            elapsedMs={elapsedMs}
            isProviderLive={sessionCost.runKind === "live"}
            startBlocked={startBlocked}
            pipelinePicker={<PipelinePicker {...pipelineProps} />}
            stageControls={<StageControls {...pipelineProps} settings={voiceSettings} onSettings={setVoiceSettings} />}
            callMetrics={<CallMetrics cost={sessionCost} selection={
              (events[0]?.payload.providers as Selection | undefined) ?? selection
            } />}
            direction={direction}
            onChangeDirection={setDirection}
            dialogueFixtureId={dialogueFixtureId}
            sttLanguage={sttLanguage}
            onChangeSttLanguage={setSttLanguage}
            ambiencePreset={ambiencePreset}
            onChangeAmbiencePreset={setAmbiencePreset}
            ambienceVolume={ambienceVolume}
            onChangeAmbienceVolume={setAmbienceVolume}
            typingSoundsEnabled={typingSoundsEnabled}
            onChangeTypingSoundsEnabled={setTypingSoundsEnabled}
            backchannelsEnabled={backchannelsEnabled}
            onChangeBackchannelsEnabled={setBackchannelsEnabled}
            turnMode={turnMode}
            completeSilenceMs={completeSilenceMs}
            unfinishedSilenceMs={unfinishedSilenceMs}
            lookupDelayMs={lookupDelayMs}
            micError={micError}
            sessionRejectedMsg={sessionRejectedMsg}
            errorBanner={errorBanner}
            onChangeDialogueFixtureId={setDialogueFixtureId}
            onChangeTurnMode={setTurnMode}
            onChangeCompleteSilenceMs={setCompleteSilenceMs}
            onChangeUnfinishedSilenceMs={setUnfinishedSilenceMs}
            onChangeLookupDelayMs={setLookupDelayMs}
            onApplyLiveSettings={handleApplyLiveSettings}
            onStartCall={() => void handleStartCall()}
            onHangUp={() => void handleHangUp()}
            onStopPlayback={handleStopPlayback}
            onStartTurn={handleStartTurn}
            onEndTurn={handleEndTurn}
            onSendTextTurn={handleSendTextTurn}
            onSaveTrace={handleSaveTrace}
            onDismissMicError={() => setMicError(null)}
          />
        )}

        {!demo && activeTab === "history" && (
          <TraceHistoryTab liveEvents={events} liveSessionId={sessionId} />
        )}

        {activeTab === "system" && <SystemDesignTab />}
      </main>
    </div>
  );
}

export default App;
