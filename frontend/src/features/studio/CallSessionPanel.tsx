import type { ReactNode } from "react";
import type { CallPhase } from "../call/CallControls.tsx";
import type { PlaybackStatus } from "../playback/playbackTiming.ts";
import type { TurnMode } from "../turntaking/turntakingTypes.ts";
import { StudioIcon } from "./StudioIcon.tsx";
import { formatDuration } from "./studioUtils.ts";

interface CallSessionPanelProps {
  phase: CallPhase;
  sessionId: string | null;
  callsCompleted: number;
  hasActiveTurn: boolean;
  playbackStatus: PlaybackStatus;
  inputLevel: number;
  outputLevel: number;
  turnMode: TurnMode;
  completeSilenceMs: number;
  unfinishedSilenceMs: number;
  latestDecision: string | null;
  elapsedMs: number;
  callMetrics: ReactNode;
  startBlocked: boolean;
  canSaveTrace: boolean;
  hasMicError: boolean;
  onStartCall: () => void;
  onHangUp: () => void;
  onStopPlayback: () => void;
  onStartTurn: () => void;
  onEndTurn: () => void;
  onSaveTrace: () => void;
}

const PHASE_LABELS = { idle: "Idle", connecting: "Connecting", live: "Live", ending: "Ending" };
const DECISION_LABELS: Record<string, string> = {
  backchannel_continue: "Backchannel detected",
  takeover_stop: "Playback interrupted",
  commit_turn: "Turn committed",
  continuation_merged: "Continuation merged",
  wait: "Waiting for speech",
};

function AudioLevel({ label, value, icon }: { label: string; value: number; icon: "mic" | "volume" }) {
  const percent = Math.min(100, Math.max(0, Math.round(value * 400)));
  return (
    <div className="audio-channel">
      <span><StudioIcon name={icon} size={15} />{label}</span>
      <meter min={0} max={100} value={percent} aria-label={`${label} audio level`} />
    </div>
  );
}

export function CallSessionPanel({
  phase, sessionId, callsCompleted, hasActiveTurn, playbackStatus, inputLevel, outputLevel,
  turnMode, completeSilenceMs, unfinishedSilenceMs, latestDecision, elapsedMs, callMetrics,
  startBlocked, canSaveTrace, hasMicError, onStartCall, onHangUp, onStopPlayback,
  onStartTurn, onEndTurn, onSaveTrace,
}: CallSessionPanelProps) {
  const isLive = phase === "live";
  const canStop = playbackStatus === "playing" || playbackStatus === "synthesizing";
  let activity = "Ready for a test call";
  if (phase === "connecting") activity = "Connecting to the call service";
  if (phase === "ending") activity = "Ending the call";
  if (isLive) {
    if (playbackStatus === "playing") activity = "Assistant speaking";
    else if (inputLevel > 0.035) activity = "Caller speaking";
    else if (hasActiveTurn || canStop) activity = "Processing turn";
    else activity = "Listening";
  }

  return (
    <section className="studio-card call-session-panel" data-testid="call-session-panel" aria-labelledby="call-session-heading">
      <div className="panel-header-row call-session-heading">
        <div className="call-session-title">
          <span className="studio-icon-tile"><StudioIcon name="phone" size={19} /></span>
          <div>
            <h2 className="panel-title" id="call-session-heading">Call session</h2>
            <p className="panel-subtitle" role="status">{activity}</p>
          </div>
        </div>
        <div className="call-session-status">
          <span className={`phase-pill phase-pill-${phase}`} data-testid="call-phase">
            <span className="status-dot" />{PHASE_LABELS[phase].toUpperCase()}
          </span>
          <time className="session-clock">{formatDuration(elapsedMs)}</time>
        </div>
      </div>
      <div className="call-controls-row">
        {phase === "idle" ? (
          <button type="button" className="studio-btn studio-btn-accent" disabled={startBlocked} onClick={onStartCall}>
            <StudioIcon name="phone" size={16} />{hasMicError ? "Retry Microphone & Start Call" : "Start Call"}
          </button>
        ) : (
          <button type="button" className="studio-btn studio-btn-danger" disabled={phase === "ending"} onClick={onHangUp}>
            <StudioIcon name="phoneOff" size={16} />Hang Up
          </button>
        )}
        {isLive && canStop && (
          <button type="button" className="studio-btn studio-btn-secondary" onClick={onStopPlayback}>
            <StudioIcon name="stop" size={16} />Stop AI
          </button>
        )}
        {isLive && (
          <>
            <button type="button" className="studio-btn studio-btn-secondary" disabled={hasActiveTurn} onClick={onStartTurn}>Start Test Turn</button>
            <button type="button" className="studio-btn studio-btn-secondary" onClick={onEndTurn}>End Turn</button>
          </>
        )}
        <button type="button" className="studio-btn studio-btn-ghost" disabled={!canSaveTrace} onClick={onSaveTrace}>
          <StudioIcon name="download" size={16} />Save Trace
        </button>
      </div>

      <div className="audio-channels">
        <AudioLevel label="Microphone" icon="mic" value={inputLevel} />
        <AudioLevel label="Playback" icon="volume" value={outputLevel} />
      </div>

      <div className="call-session-meta">
        <span>Session <code data-testid="session-id">{sessionId ?? "—"}</code></span>
        <span>Completed <strong data-testid="calls-completed">{callsCompleted}</strong></span>
        <span>{turnMode === "shared_vad" ? `Auto turns · ${completeSilenceMs} / ${unfinishedSilenceMs} ms` : "Manual turns"}</span>
        {latestDecision && <span>{DECISION_LABELS[latestDecision] ?? latestDecision.replaceAll("_", " ")}</span>}
      </div>
      {callMetrics}
    </section>
  );
}
