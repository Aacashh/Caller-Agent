import type { MicErrorInfo } from "../../audio/audioEngine.ts";

export type CallPhase = "idle" | "connecting" | "live" | "ending";

interface CallControlsProps {
  phase: CallPhase;
  sessionId: string | null;
  callsCompleted: number;
  hasActiveTurn: boolean;
  isPlaying: boolean;
  micError: MicErrorInfo | null;
  sessionRejectedMsg: string | null;
  probeResult: string | null;
  onStartCall: () => void;
  onStartTurn: () => void;
  onEndTurn: () => void;
  onStopPlayback: () => void;
  onHangUp: () => void;
  onProbeSecondSession: () => void;
  onDismissMicError: () => void;
}

export function CallControls({
  phase,
  sessionId,
  callsCompleted,
  hasActiveTurn,
  isPlaying,
  micError,
  sessionRejectedMsg,
  probeResult,
  onStartCall,
  onStartTurn,
  onEndTurn,
  onStopPlayback,
  onHangUp,
  onProbeSecondSession,
  onDismissMicError,
}: CallControlsProps) {
  const isLive = phase === "live";
  const isBusy = phase === "connecting" || phase === "ending";

  return (
    <section className="card" aria-label="Call controls">
      <div className="card-header">
        <h2>Call Session</h2>
        <span className={`pill pill-${phase}`} data-testid="call-phase">
          {phase === "live" ? "LIVE" : phase === "connecting" ? "CONNECTING" : phase === "ending" ? "ENDING" : "IDLE"}
        </span>
      </div>

      <div className="meta-row">
        <div>
          <span className="meta-label">Session ID</span>
          <code className="mono-value" data-testid="session-id">
            {sessionId ?? "—"}
          </code>
        </div>
        <div>
          <span className="meta-label">Completed calls</span>
          <span className="meta-value" data-testid="calls-completed">
            {callsCompleted}
          </span>
        </div>
      </div>

      <div className="button-grid">
        <button
          type="button"
          className="btn btn-primary"
          disabled={isLive || isBusy}
          onClick={onStartCall}
        >
          {micError ? "Retry Microphone & Start Call" : "Start Call"}
        </button>
        <button
          type="button"
          className="btn btn-secondary"
          disabled={!isLive || hasActiveTurn}
          onClick={onStartTurn}
        >
          Start Test Turn
        </button>
        <button
          type="button"
          className="btn btn-accent"
          disabled={!isLive}
          onClick={onEndTurn}
        >
          End Test Turn (Canned Reply)
        </button>
        <button
          type="button"
          className="btn btn-warning"
          disabled={!isLive || !isPlaying}
          onClick={onStopPlayback}
        >
          Stop Playback
        </button>
        <button
          type="button"
          className="btn btn-danger"
          disabled={!isLive && phase !== "connecting"}
          onClick={onHangUp}
        >
          Hang Up
        </button>
      </div>

      <div className="diagnostic-row">
        <button
          type="button"
          className="btn btn-ghost"
          disabled={!isLive}
          onClick={onProbeSecondSession}
        >
          Verify 2nd Session Refusal
        </button>
        {probeResult && (
          <p className="probe-result" data-testid="probe-result">
            {probeResult}
          </p>
        )}
      </div>

      {sessionRejectedMsg && (
        <div className="alert alert-warning" role="alert" data-testid="session-rejected-banner">
          <strong>Session refused:</strong> {sessionRejectedMsg}
        </div>
      )}

      {micError && (
        <div className="alert alert-error" role="alert" data-testid="mic-recovery-panel">
          <div className="alert-title-row">
            <strong>{micError.title}</strong>
            <button type="button" className="btn-link" onClick={onDismissMicError}>
              Dismiss
            </button>
          </div>
          <p>{micError.message}</p>
          <ol className="recovery-steps">
            {micError.recoverySteps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
          <button type="button" className="btn btn-primary btn-sm" onClick={onStartCall}>
            Retry Microphone
          </button>
        </div>
      )}
    </section>
  );
}
