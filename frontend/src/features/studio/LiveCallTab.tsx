import { useId, useMemo, useState, type FormEvent, type ReactNode } from "react";
import type { MicErrorInfo } from "../../audio/audioEngine.ts";
import { DEFAULT_CALL_SOUND_OPTIONS, type AmbiencePreset } from "../../audio/callSounds.ts";
import type { CallEvent } from "../../contracts/protocol.ts";
import type { CallPhase } from "../call/CallControls.tsx";
import type { PlaybackSnapshot } from "../playback/playbackTiming.ts";
import type { TranscriptState } from "../transcript/transcriptReducer.ts";
import type { TurnMode } from "../turntaking/turntakingTypes.ts";
import { sanitizeDisplayText } from "../inspector/buildLocalWaterfall.ts";
import { CallSessionPanel } from "./CallSessionPanel.tsx";
import { LangGraphFlow } from "./LangGraphFlow.tsx";
import { StudioIcon } from "./StudioIcon.tsx";
import { formatMs } from "./studioUtils.ts";

export interface LiveCallTabProps {
  phase: CallPhase;
  sessionId: string | null;
  callsCompleted: number;
  activeTurnId: string | null;
  events: CallEvent[];
  transcript: TranscriptState;
  playback: PlaybackSnapshot;
  inputLevel: number;
  outputLevel: number;
  elapsedMs: number;
  isProviderLive: boolean;
  pipelinePicker: ReactNode;
  stageControls: ReactNode;
  callMetrics: ReactNode;
  startBlocked: boolean;
  direction?: "inbound" | "outbound";
  onChangeDirection?: (value: "inbound" | "outbound") => void;
  dialogueFixtureId: string;
  sttLanguage?: string;
  onChangeSttLanguage?: (lang: string) => void;
  ambiencePreset?: AmbiencePreset;
  onChangeAmbiencePreset?: (preset: AmbiencePreset) => void;
  ambienceVolume?: number;
  onChangeAmbienceVolume?: (volume: number) => void;
  typingSoundsEnabled?: boolean;
  onChangeTypingSoundsEnabled?: (enabled: boolean) => void;
  backchannelsEnabled?: boolean;
  onChangeBackchannelsEnabled?: (enabled: boolean) => void;
  turnMode: TurnMode;
  completeSilenceMs: number;
  unfinishedSilenceMs: number;
  lookupDelayMs: number;
  micError: MicErrorInfo | null;
  sessionRejectedMsg: string | null;
  errorBanner: string | null;
  onChangeDialogueFixtureId: (fixtureId: string) => void;
  onChangeTurnMode: (mode: TurnMode) => void;
  onChangeCompleteSilenceMs: (ms: number) => void;
  onChangeUnfinishedSilenceMs: (ms: number) => void;
  onChangeLookupDelayMs: (ms: number) => void;
  onApplyLiveSettings: () => void;
  onStartCall: () => void;
  onHangUp: () => void;
  onStopPlayback: () => void;
  onStartTurn: () => void;
  onEndTurn: () => void;
  onSendTextTurn: (text: string) => void;
  onSaveTrace: () => void;
  onDismissMicError: () => void;
}

interface ChatBubble {
  id: string;
  role: "caller" | "assistant";
  text: string;
  isPartial?: boolean;
  language?: string | null;
  latencyMs?: number | null;
  interrupted?: boolean;
  confirmedReference?: string | null;
}

const DEMO_UTTERANCE_CHIPS = [
  "My June EMI was debited",
  "I meant May, not June",
  "Yes, file the complaint",
];

const SCENARIO_OPTIONS = [
  { id: "velora-emi-may-june-v1", label: "May unposted / June overdue" },
  { id: "velora-emi-lost-ack-v1", label: "Lost ack → reconcile retry" },
  { id: "velora-emi-pending-v1", label: "Pending complaint (no ref)" },
  { id: "velora-emi-fail-v1", label: "Failed complaint (no ref)" },
];

function languageShortBadge(lang: string | null | undefined): string | null {
  if (!lang) return null;
  const l = lang.toLowerCase();
  if (l.startsWith("hi-in") || l === "hi") return "HI";
  if (l.includes("latn") || l.includes("hx") || l.includes("codemix")) return "HX";
  if (l.startsWith("en")) return "EN";
  return lang.toUpperCase().slice(0, 4);
}

export function LiveCallTab({
  phase,
  sessionId,
  callsCompleted,
  activeTurnId,
  events,
  transcript,
  playback,
  inputLevel,
  outputLevel,
  elapsedMs,
  isProviderLive,
  pipelinePicker,
  stageControls,
  callMetrics,
  startBlocked,
  direction = "inbound",
  onChangeDirection,
  dialogueFixtureId,
  sttLanguage = "en-hi",
  onChangeSttLanguage,
  ambiencePreset = DEFAULT_CALL_SOUND_OPTIONS.preset,
  onChangeAmbiencePreset,
  ambienceVolume = DEFAULT_CALL_SOUND_OPTIONS.volume,
  onChangeAmbienceVolume,
  typingSoundsEnabled = DEFAULT_CALL_SOUND_OPTIONS.typingEnabled,
  onChangeTypingSoundsEnabled,
  backchannelsEnabled = DEFAULT_CALL_SOUND_OPTIONS.backchannelsEnabled,
  onChangeBackchannelsEnabled,
  turnMode,
  completeSilenceMs,
  unfinishedSilenceMs,
  lookupDelayMs,
  micError,
  sessionRejectedMsg,
  errorBanner,
  onChangeDialogueFixtureId,
  onChangeTurnMode,
  onChangeCompleteSilenceMs,
  onChangeUnfinishedSilenceMs,
  onChangeLookupDelayMs,
  onApplyLiveSettings,
  onStartCall,
  onHangUp,
  onStopPlayback,
  onStartTurn,
  onEndTurn,
  onSendTextTurn,
  onSaveTrace,
  onDismissMicError,
}: LiveCallTabProps) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const settingsId = useId();
  const isLive = phase === "live";

  const callerCue = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i--) {
      const e = events[i];
      if (e.session_id !== sessionId || !e.turn_id) continue;
      if (e.type === "stt.final" || e.type === "llm.reply_text") {
        const { tone, intent } = e.payload;
        if (typeof tone === "string" && typeof intent === "string") return intent + " · " + tone;
      }
    }
    return null;
  }, [events, sessionId]);

  const latestDecision = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const ev = events[i];
      if (ev.type === "turntaking.decision" && typeof ev.payload.decision === "string") {
        return ev.payload.decision;
      }
      if (ev.type === "turntaking.continuation_merged") return "continuation_merged";
      if (ev.type === "interruption.backchannel") return "backchannel_continue";
      if (ev.type === "interruption.takeover") return "takeover_stop";
    }
    return null;
  }, [events]);

  const messages = useMemo<ChatBubble[]>(() => {
    const scoped = sessionId ? events.filter((e) => e.session_id === sessionId) : events;
    const bubbles: ChatBubble[] = [];
    const lastLatencyByTurn = new Map<string, number>();
    const interruptedByTurn = new Set<string>();

    for (const ev of scoped) {
      if (ev.type === "playback.started" && ev.turn_id && typeof ev.payload.speech_end_to_first_rendered_audio_ms === "number") {
        lastLatencyByTurn.set(ev.turn_id, ev.payload.speech_end_to_first_rendered_audio_ms);
      }
      if (ev.type === "playback.cancelled" && ev.turn_id) {
        interruptedByTurn.add(ev.turn_id);
      }
    }

    const assistantBubbleIdxByTurn = new Map<string, number>();
    const callerBubbleIdxByTurn = new Map<string, number>();

    for (const ev of scoped) {
      if (ev.type === "stt.final" || ev.type === "turn.input_text") {
        const rawText = typeof ev.payload.text === "string" ? ev.payload.text.trim() : "";
        if (!rawText) continue;
        const sanitized = sanitizeDisplayText(rawText);
        if (ev.turn_id && callerBubbleIdxByTurn.has(ev.turn_id)) {
          const existingIdx = callerBubbleIdxByTurn.get(ev.turn_id)!;
          // Update/replace turn.input_text bubble in place when stt.final arrives for the same turn
          bubbles[existingIdx] = {
            ...bubbles[existingIdx],
            id: ev.type === "stt.final" ? ev.event_id : bubbles[existingIdx].id,
            text: sanitized,
            language: ev.language ?? bubbles[existingIdx].language,
          };
        } else {
          if (ev.turn_id) callerBubbleIdxByTurn.set(ev.turn_id, bubbles.length);
          bubbles.push({
            id: ev.event_id,
            role: "caller",
            text: sanitized,
            language: ev.language,
          });
        }
      } else if (ev.type === "llm.reply_text" ||
          (ev.type === "tts.requested" && ev.payload.streaming_reply === true)) {
        const partial = ev.type === "tts.requested";
        const existing = ev.turn_id ? assistantBubbleIdxByTurn.get(ev.turn_id) : undefined;
        if (partial && existing !== undefined && !bubbles[existing].isPartial) continue;
        const reply = ev.payload.spoken_text ?? ev.payload.text;
        const rawText = typeof reply === "string" ? reply.trim() : "";
        if (!rawText) continue;
        const ref =
          typeof ev.payload.confirmed_demo_reference === "string" &&
          ev.payload.confirmed_demo_reference
            ? ev.payload.confirmed_demo_reference
            : null;
        const index = existing ?? bubbles.length;
        if (ev.turn_id) assistantBubbleIdxByTurn.set(ev.turn_id, index);
        const prefix = partial && existing !== undefined ? bubbles[existing].text + " " : "";
        bubbles[index] = {
          id: bubbles[index]?.id ?? ev.event_id,
          role: "assistant",
          isPartial: partial,
          text: prefix + sanitizeDisplayText(rawText),
          language: ev.language,
          latencyMs: ev.turn_id ? (lastLatencyByTurn.get(ev.turn_id) ?? null) : null,
          interrupted: ev.turn_id ? interruptedByTurn.has(ev.turn_id) : false,
          confirmedReference: ref,
        };
      }
    }

    // Append active streaming STT partial if not finalized yet
    const activeRows = transcript.rows ?? [];
    for (const row of activeRows) {
      if (row.status === "provisional" && row.text && row.text.trim()) {
        bubbles.push({
          id: `partial_${row.turnId}`,
          role: "caller",
          text: sanitizeDisplayText(row.text),
          isPartial: true,
          language: row.language,
        });
      }
    }

    return bubbles;
  }, [events, sessionId, transcript.rows]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const cleaned = draft.trim();
    if (!cleaned || !isLive) return;
    onSendTextTurn(cleaned);
    setDraft("");
  };

  return (
    <div className="live-tab-wrap">
      <header className="studio-page-heading">
        <h1>Live <em>call</em></h1>
        <p>{direction === "inbound"
          ? "Call Velora Finserve as a customer. The agent will ask how it can help."
          : "Choose a borrower scenario and answer a simulated follow-up call."}</p>
      </header>

      <section className="setup-bar studio-card" aria-label="Call setup">
        <div className="setup-bar-row">
          <label className="setting-field">
            <span>Call direction</span>
            <select value={direction} disabled={phase !== "idle"}
              onChange={e => onChangeDirection?.(e.target.value as "inbound" | "outbound")}>
              <option value="inbound">Inbound</option>
              <option value="outbound">Outbound</option>
            </select>
          </label>
          {pipelinePicker}
          <button
            type="button"
            className="studio-btn studio-btn-ghost"
            onClick={() => setSettingsOpen((open) => !open)}
            aria-expanded={settingsOpen}
            aria-controls={settingsId}
          >
            <StudioIcon name="sliders" size={16} />
            Call settings
            <StudioIcon name="chevron" size={14} />
          </button>
        </div>
        {direction === "outbound" && (
          <label className="setting-field">
            <span>Borrower scenario</span>
            <select
              value={dialogueFixtureId}
              disabled={phase !== "idle"}
              onChange={(e) => onChangeDialogueFixtureId(e.target.value)}
            >
              {SCENARIO_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <p className="disclosure-inline">
          <StudioIcon name="shield" size={15} />
          Simulation only. Use test details. The studio keeps audio in memory.
        </p>

        <div id={settingsId} hidden={!settingsOpen}>
          {settingsOpen && (
            <div className="settings-drawer" data-testid="model-settings-drawer">
              <div className="settings-grid">
                {stageControls}
                <label className="setting-field">
                  <span>Speech language</span>
                  <select
                    value={sttLanguage}
                    disabled={phase !== "idle"}
                    onChange={(e) => onChangeSttLanguage?.(e.target.value)}
                  >
                    <option value="en-hi">English &amp; Hindi (Auto)</option>
                    <option value="en-IN">Indian English</option>
                    <option value="hi-IN">Hindi</option>
                    <option value="auto">All supported languages</option>
                  </select>
                </label>

                <label className="setting-field">
                  <span>Background ambience</span>
                  <select
                    value={ambiencePreset}
                    onChange={(e) => onChangeAmbiencePreset?.(e.target.value as AmbiencePreset)}
                  >
                    <option value="office">Office ambience</option>
                    <option value="call_center">Busy call center</option>
                    <option value="comfort_noise">Phone line noise</option>
                    <option value="off">Off</option>
                  </select>
                </label>

                <label className="setting-field">
                  <span>Ambience volume ({Math.round(ambienceVolume * 100)}%)</span>
                  <input
                    type="range"
                    min={0}
                    max={100}
                    step={5}
                    value={Math.round(ambienceVolume * 100)}
                    disabled={ambiencePreset === "off"}
                    onChange={(e) => onChangeAmbienceVolume?.(Number(e.target.value) / 100)}
                  />
                </label>

                <label className="setting-field">
                  <span>Typing during waits</span>
                  <select
                    value={typingSoundsEnabled ? "on" : "off"}
                    onChange={(e) => onChangeTypingSoundsEnabled?.(e.target.value === "on")}
                  >
                    <option value="on">On (keyboard clicks)</option>
                    <option value="off">Off</option>
                  </select>
                </label>

                <label className="setting-field">
                  <span>Engagement cues</span>
                  <select
                    value={backchannelsEnabled ? "on" : "off"}
                    onChange={(e) => onChangeBackchannelsEnabled?.(e.target.value === "on")}
                  >
                    <option value="on">On (uh-huh, hmm)</option>
                    <option value="off">Off</option>
                  </select>
                </label>

                <label className="setting-field">
                  <span>Turn detection</span>
                  <select
                    value={turnMode}
                    disabled={phase !== "idle"}
                    onChange={(e) => onChangeTurnMode(e.target.value as TurnMode)}
                  >
                    <option value="shared_vad">Automatic (hands-free)</option>
                    <option value="manual_test">Manual (buttons)</option>
                  </select>
                </label>

                <label className="setting-field">
                  <span>Complete pause (ms)</span>
                  <input
                    type="number"
                    min={150}
                    max={3000}
                    step={50}
                    value={completeSilenceMs}
                    onChange={(e) => onChangeCompleteSilenceMs(Number(e.target.value) || 450)}
                  />
                </label>

                <label className="setting-field">
                  <span>Unfinished pause (ms)</span>
                  <input
                    type="number"
                    min={400}
                    max={5000}
                    step={100}
                    value={unfinishedSilenceMs}
                    onChange={(e) => onChangeUnfinishedSilenceMs(Number(e.target.value) || 1200)}
                  />
                </label>

                <label className="setting-field">
                  <span>Lookup delay</span>
                  <select
                    value={lookupDelayMs}
                    onChange={(e) => onChangeLookupDelayMs(Number(e.target.value))}
                  >
                    <option value={0}>None</option>
                    <option value={4000}>4 seconds (test a slow lookup)</option>
                  </select>
                </label>
              </div>
              {isLive && (
                <div className="settings-actions">
                  <button
                    type="button"
                    className="studio-btn studio-btn-secondary studio-btn-sm"
                    onClick={onApplyLiveSettings}
                  >
                    Apply timing to call
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </section>

      {/* Banners */}
      {errorBanner && (
        <div className="studio-alert alert-err" role="alert">
          <strong>Call error:</strong> {errorBanner}
        </div>
      )}

      {sessionRejectedMsg && (
        <div className="studio-alert alert-warn" role="alert" data-testid="session-rejected-banner">
          <strong>Session refused:</strong> {sessionRejectedMsg}
        </div>
      )}

      {micError && (
        <div className="studio-alert alert-err" role="alert" data-testid="mic-recovery-panel">
          <div className="alert-head">
            <strong>{micError.title}</strong>
            <button type="button" className="studio-link-btn" onClick={onDismissMicError}>
              Dismiss
            </button>
          </div>
          <p>{micError.message}</p>
          <ol className="recovery-list">
            {micError.recoverySteps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
          <button type="button" className="studio-btn studio-btn-accent studio-btn-sm" disabled={startBlocked} onClick={onStartCall}>
            Retry Microphone
          </button>
        </div>
      )}

      <div className="studio-workspace-grid">
        <div className="workspace-left">
          <CallSessionPanel
            phase={phase}
            sessionId={sessionId}
            callsCompleted={callsCompleted}
            hasActiveTurn={activeTurnId !== null}
            playbackStatus={playback.status}
            inputLevel={inputLevel}
            outputLevel={outputLevel}
            turnMode={turnMode}
            completeSilenceMs={completeSilenceMs}
            unfinishedSilenceMs={unfinishedSilenceMs}
            latestDecision={latestDecision}
            elapsedMs={elapsedMs}
            callMetrics={callMetrics}
            startBlocked={startBlocked}
            canSaveTrace={events.length > 0}
            hasMicError={micError !== null}
            onStartCall={onStartCall}
            onHangUp={onHangUp}
            onStopPlayback={onStopPlayback}
            onStartTurn={onStartTurn}
            onEndTurn={onEndTurn}
            onSaveTrace={onSaveTrace}
          />

          <section className="studio-card transcript-card" aria-labelledby="live-transcript-heading">
            <div className="panel-header-row">
              <h2 className="panel-title" id="live-transcript-heading">Live Transcript</h2>
              {callerCue && <span className="muted-text">Estimated intent and tone · {callerCue}</span>}
              <span className="muted-text">{messages.length} {messages.length === 1 ? "message" : "messages"}</span>
            </div>

            <div className="chat-feed" aria-label="Conversation" role="log">
              {messages.length === 0 ? (
                <div className="chat-empty">
                  <span className="studio-icon-tile"><StudioIcon name="message" size={20} /></span>
                  <strong>No messages yet</strong>
                  <span>Start a call and speak or send a test message.</span>
                </div>
              ) : (
                messages.map((m) => {
                  const langBadge = languageShortBadge(m.language);
                  return (
                    <div
                      key={m.id}
                      className={`chat-bubble-row ${m.role === "caller" ? "is-caller" : "is-assistant"}`}
                    >
                      <div className={`chat-bubble ${m.isPartial ? "is-partial" : ""}`}>
                        <div className="bubble-meta">
                          <span className="bubble-role">
                            {m.role === "caller" ? "Caller" : "Velora AI"}
                          </span>
                          {langBadge && <span className="lang-badge">{langBadge}</span>}
                          {m.latencyMs !== null && m.latencyMs !== undefined && (
                            <span className="meta-pill">{formatMs(m.latencyMs)}</span>
                          )}
                          {m.interrupted && (
                            <span className="meta-pill pill-warn">Interrupted</span>
                          )}
                          {m.confirmedReference && (
                            <span className="meta-pill pill-ok">{m.confirmedReference}</span>
                          )}
                        </div>
                        <p className="bubble-text">{m.text}</p>
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            <div className="composer-area">
              {direction === "outbound" && <div className="demo-chips">
                {DEMO_UTTERANCE_CHIPS.map((chip) => (
                  <button
                    key={chip}
                    type="button"
                    className="demo-chip"
                    disabled={!isLive}
                    onClick={() => onSendTextTurn(chip)}
                  >
                    {chip}
                  </button>
                ))}
              </div>}
              {direction === "inbound" && isLive && (
                <small className="demo-identity">Demo account linked · Use test details only</small>
              )}
              <form className="composer-form" onSubmit={handleSubmit}>
                <input
                  type="text"
                  className="composer-input"
                  aria-label="Synthetic caller message"
                  placeholder={
                    isLive
                      ? "Type a synthetic caller utterance…"
                      : "Start a call to speak or send text…"
                  }
                  disabled={!isLive}
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                />
                <button
                  type="submit"
                  className="studio-btn studio-btn-accent studio-btn-sm"
                  disabled={!isLive || !draft.trim()}
                >
                  Send
                </button>
              </form>
            </div>
          </section>
        </div>

        <div className="workspace-right">
          <LangGraphFlow
            events={events}
            activeTurnId={activeTurnId}
            isCallLive={isLive}
            playbackStatus={playback.status}
            isProviderLive={isProviderLive}
          />
        </div>
      </div>
    </div>
  );
}
