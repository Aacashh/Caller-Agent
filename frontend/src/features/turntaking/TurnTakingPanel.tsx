import type { CallEvent } from "../../contracts/protocol.ts";
import {
  deriveTurnTakingSummary,
  formatDecisionLabel,
  type TurnMode,
  type TurnTakingBenchmarkResponse,
  type TurnTakingStatusResponse,
} from "./turntakingTypes.ts";
import "./turntaking.css";

export interface TurnTakingPanelProps {
  events: CallEvent[];
  turnMode: TurnMode;
  completeSilenceMs: number;
  unfinishedSilenceMs: number;
  isCallActive: boolean;
  status: TurnTakingStatusResponse | null;
  benchmark: TurnTakingBenchmarkResponse | null;
  onChangeTurnMode: (mode: TurnMode) => void;
  onChangeCompleteSilenceMs: (ms: number) => void;
  onChangeUnfinishedSilenceMs: (ms: number) => void;
  onApplyLiveConfig: () => void;
}

export function TurnTakingPanel({
  events,
  turnMode,
  completeSilenceMs,
  unfinishedSilenceMs,
  isCallActive,
  status,
  benchmark,
  onChangeTurnMode,
  onChangeCompleteSilenceMs,
  onChangeUnfinishedSilenceMs,
  onApplyLiveConfig,
}: TurnTakingPanelProps) {
  const summary = deriveTurnTakingSummary(events);
  const effectiveSource =
    summary.signalSource ?? status?.signal_source ?? "local_energy_vad_fallback";
  const unavailableSignals =
    summary.unavailableSignals.length > 0
      ? summary.unavailableSignals
      : (status?.unavailable_signals ?? ["silero_vad_onnx"]);
  const isSilero = effectiveSource === "silero_vad";

  const stopP95 = benchmark?.interruption_gate?.p95_ms ?? null;
  const stopP50 = benchmark?.interruption_gate?.p50_ms ?? null;
  const goalP95 = benchmark?.interruption_gate?.goal_p95_ms ?? 300;
  const falseStopRate = benchmark?.acknowledgment_gate?.false_stop_rate ?? null;
  const goalFalseStop = benchmark?.acknowledgment_gate?.goal_max_rate ?? 0.05;

  return (
    <section
      className="card tt-card"
      aria-label="Turn-taking and interruption inspector"
      data-testid="turntaking-panel"
    >
      <div className="card-header">
        <div>
          <h2>Turn-Taking &amp; Interruption Control (Ticket #7)</h2>
          <p className="subtle">
            Shared local pause detection, backchannel vs takeover decisions, and unheard-tail truncation.
          </p>
        </div>
        <div className="tt-badges">
          <span
            className={`tt-badge-source ${isSilero ? "tt-badge-silero" : "tt-badge-fallback"}`}
            data-testid="vad-signal-source"
          >
            {effectiveSource}
          </span>
        </div>
      </div>

      {unavailableSignals.length > 0 && (
        <div className="tt-warning-banner" role="note" data-testid="vad-unavailable-banner">
          Unavailable signals: <code>{unavailableSignals.join(", ")}</code> — using deterministic
          local fallback rather than claiming unavailable ONNX inference ran.
        </div>
      )}

      <div className="tt-controls-grid">
        <label className="tt-field">
          <span>Turn Mode</span>
          <select
            aria-label="Turn mode"
            value={turnMode}
            disabled={isCallActive}
            onChange={(e) => onChangeTurnMode(e.target.value as TurnMode)}
          >
            <option value="manual_test">manual_test (explicit buttons)</option>
            <option value="shared_vad">shared_vad (local VAD + completeness)</option>
            <option value="provider_native" disabled>
              provider_native (unavailable — rejected)
            </option>
          </select>
        </label>

        <label className="tt-field">
          <span>Complete silence (ms)</span>
          <input
            aria-label="Complete silence ms"
            type="number"
            min={100}
            max={5000}
            step={50}
            value={completeSilenceMs}
            onChange={(e) => {
              const v = Number(e.target.value);
              if (Number.isFinite(v)) onChangeCompleteSilenceMs(Math.max(100, Math.min(5000, v)));
            }}
          />
        </label>

        <label className="tt-field">
          <span>Unfinished silence (ms)</span>
          <input
            aria-label="Unfinished silence ms"
            type="number"
            min={100}
            max={8000}
            step={50}
            value={unfinishedSilenceMs}
            onChange={(e) => {
              const v = Number(e.target.value);
              if (Number.isFinite(v)) onChangeUnfinishedSilenceMs(Math.max(100, Math.min(8000, v)));
            }}
          />
        </label>
      </div>

      <div className="tt-action-row">
        <button
          type="button"
          className="btn btn-secondary"
          disabled={!isCallActive}
          onClick={onApplyLiveConfig}
        >
          Apply live thresholds
        </button>
        <span className="tt-mono">
          Active config:{" "}
          {summary.effectiveConfig
            ? `${summary.effectiveConfig.turn_mode} · ${summary.effectiveConfig.complete_silence_ms}ms / ${summary.effectiveConfig.unfinished_silence_ms}ms`
            : `${turnMode} · ${completeSilenceMs}ms / ${unfinishedSilenceMs}ms (pending start)`}
        </span>
      </div>

      <div className="tt-metrics-grid">
        <div className="tt-metric-box" data-testid="ordinary-latency-metric">
          <div className="tt-metric-label">Ordinary Reply Latency</div>
          <div className="tt-metric-value">
            {summary.lastOrdinaryLatencyMs !== null
              ? `${Math.round(summary.lastOrdinaryLatencyMs)} ms`
              : "—"}
          </div>
          <div className="tt-metric-note">
            speech_end_to_first_rendered_audio_ms (separate from interruption delay)
          </div>
        </div>

        <div className="tt-metric-box" data-testid="interruption-delay-metric">
          <div className="tt-metric-label">Interruption Delay (onset_to_stop_ms)</div>
          <div className="tt-metric-value">
            {summary.lastInterruptionStopMs !== null
              ? `${Math.round(summary.lastInterruptionStopMs)} ms`
              : stopP95 !== null
                ? `p95 ${Math.round(stopP95)} ms`
                : "—"}
          </div>
          <div className="tt-metric-note">
            Goal p95 ≤ {goalP95} ms · sample p50/p95:{" "}
            {stopP50 !== null ? `${Math.round(stopP50)}` : "—"}/
            {stopP95 !== null ? `${Math.round(stopP95)}` : "—"} ms
          </div>
        </div>

        <div className="tt-metric-box" data-testid="false-stop-metric">
          <div className="tt-metric-label">False-Stop Rate (Backchannels)</div>
          <div className="tt-metric-value">
            {falseStopRate !== null ? `${(falseStopRate * 100).toFixed(1)}%` : "—"}
          </div>
          <div className="tt-metric-note">
            Goal ≤ {(goalFalseStop * 100).toFixed(0)}% · live acks: {summary.backchannelCount},
            takeovers: {summary.takeoverCount}, false stops: {summary.falseStopCount}
          </div>
        </div>
      </div>

      {benchmark?.interruption_gate &&
        benchmark?.acknowledgment_gate &&
        !benchmark.sample_qualifies_full_benchmark && (
          <div className="tt-warning-banner" role="note" data-testid="benchmark-qualification-note">
            Sprint sample ({benchmark.interruption_gate.count} interruptions,{" "}
            {benchmark.acknowledgment_gate.count} acks) —{" "}
            <strong>does NOT qualify the full {benchmark.full_benchmark_required?.total_trials ?? 360}-trial speech benchmark</strong>.
          </div>
        )}

      <div>
        <h3>Live Turn-Taking Decision Log</h3>
        {summary.decisions.length === 0 ? (
          <p className="tt-empty">
            No turn-taking or interruption decisions yet. Start a session in <code>shared_vad</code>{" "}
            mode or trigger an interruption evaluation.
          </p>
        ) : (
          <div className="tt-decision-list" data-testid="turntaking-decision-log">
            {summary.decisions.map((entry) => (
              <div className="tt-decision-row" key={entry.eventId}>
                <div className="tt-decision-top">
                  <span className={`tt-decision-pill tt-pill-${entry.decision}`}>
                    {formatDecisionLabel(entry.decision)}
                  </span>
                  <span className="tt-mono">
                    #{entry.sequence} · onset {entry.onsetMs !== null ? `${Math.round(entry.onsetMs)}ms` : "—"}
                    {entry.appliedThresholdMs !== null ? ` · thr ${entry.appliedThresholdMs}ms` : ""}
                    {entry.onsetToStopMs !== null ? ` · stop ${Math.round(entry.onsetToStopMs)}ms` : ""}
                  </span>
                </div>
                <div>
                  <strong>Why:</strong> {entry.evidenceSummary || entry.reason}
                </div>
                {entry.transcript && (
                  <div className="tt-mono">Transcript: &ldquo;{entry.transcript}&rdquo;</div>
                )}
                {entry.unavailableSignals.length > 0 && (
                  <div className="tt-mono">
                    Unavailable: {entry.unavailableSignals.join(", ")}
                  </div>
                )}
                {(entry.heardText !== null || entry.unheardTail !== null) && (
                  <div className="tt-truncation" data-testid="truncation-detail">
                    <div>
                      <strong>History truncation</strong> ({entry.truncationCertainty ?? "estimated"}
                      {entry.cancelledGeneration !== null ? ` · gen ${entry.cancelledGeneration}` : ""}):
                    </div>
                    <div>
                      Heard: <span className="tt-heard">{entry.heardText || "(none)"}</span>
                    </div>
                    {entry.unheardTail && (
                      <div>
                        Removed unheard tail:{" "}
                        <span className="tt-unheard">{entry.unheardTail}</span>
                      </div>
                    )}
                    {entry.clarificationNeeded && entry.clarificationNote && (
                      <div className="tt-mono">Clarify: {entry.clarificationNote}</div>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
