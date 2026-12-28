import { useMemo } from "react";
import type {
  CallEvent,
  VoicePresetDescriptor,
  VoicePresetId,
  VoicePresetsResponse,
} from "../../contracts/protocol.ts";
import type { CallPhase } from "../call/CallControls.tsx";
import "./voice.css";
import {
  DEFAULT_SIMULATION_DISCLOSURE,
  FALLBACK_VOICE_PRESETS,
  reduceVoiceCallMetrics,
} from "./voicePresets.ts";

export interface VoicePresetPanelProps {
  catalog: VoicePresetsResponse | null;
  selectedPresetId: VoicePresetId | null;
  simulationAcknowledged: boolean;
  phase: CallPhase;
  activeSessionId: string | null;
  events: CallEvent[];
  onSelectPreset: (presetId: VoicePresetId | null) => void;
  onToggleDisclosureAck: (acknowledged: boolean) => void;
  onHangUp: () => void;
}

function fmtMs(value: number | null): string {
  return value !== null ? `${value.toFixed(1)} ms` : "—";
}

export function VoicePresetPanel({
  catalog,
  selectedPresetId,
  simulationAcknowledged,
  phase,
  activeSessionId,
  events,
  onSelectPreset,
  onToggleDisclosureAck,
  onHangUp,
}: VoicePresetPanelProps) {
  const presets: VoicePresetDescriptor[] = catalog?.presets ?? FALLBACK_VOICE_PRESETS;
  const disclosureText = catalog?.simulation_disclosure_text ?? DEFAULT_SIMULATION_DISCLOSURE;
  const activePreset = presets.find((p) => p.preset_id === selectedPresetId) ?? null;
  const isIdle = phase === "idle";
  const isLiveCall = phase === "live" || phase === "connecting";

  const metrics = useMemo(
    () => reduceVoiceCallMetrics(events, activeSessionId),
    [events, activeSessionId],
  );

  const badgeKind =
    metrics.runKind ?? (activePreset ? activePreset.run_kind : "local");

  return (
    <section className="card voice-panel" aria-label="India voice presets and readiness" data-testid="voice-preset-panel">
      <div className="card-header">
        <div>
          <h2>India Voice Pipeline (Ticket #6)</h2>
          <p className="subtle">
            S1 Saaras v4 → L1 Sarvam 105B → T1 Bulbul v4 Flash · Explicit manual end-of-turn until #7.
          </p>
        </div>
        <div className="voice-badges">
          <span className="pill" data-testid="voice-turn-mode">
            MANUAL END-OF-TURN
          </span>
          <span
            className={`voice-kind-pill voice-kind-${badgeKind}`}
            data-testid="voice-run-kind-badge"
          >
            {badgeKind.toUpperCase()}
          </span>
          <span className="pill" data-testid="voice-warmth-badge">
            {metrics.sessionWarmth ? metrics.sessionWarmth.toUpperCase() : "NOT RUN"}
          </span>
        </div>
      </div>

      <div className="voice-preset-grid" role="group" aria-label="Voice preset selector">
        {presets.map((preset) => {
          const isSelected = selectedPresetId === preset.preset_id;
          return (
            <button
              key={preset.preset_id}
              type="button"
              disabled={!isIdle}
              data-testid={`voice-preset-${preset.preset_id}`}
              className={`voice-preset-card ${isSelected ? "voice-preset-selected" : ""}`}
              onClick={() => onSelectPreset(isSelected ? null : preset.preset_id)}
            >
              <div className="voice-preset-top">
                <strong>{preset.label}</strong>
                <span className={`voice-kind-pill voice-kind-${preset.run_kind}`}>
                  {preset.run_kind}
                </span>
              </div>
              <p className="voice-preset-desc">{preset.description}</p>
              <code className="voice-stage-meta">
                {preset.approved_providers.join(" → ")}
              </code>
            </button>
          );
        })}
      </div>

      {activePreset && (
        <>
          <div className="voice-stage-grid" aria-label="Per-stage readiness">
            {activePreset.stages.map((stage) => (
              <div
                key={stage.stage}
                className="voice-stage-box"
                data-testid={`voice-stage-${stage.stage}`}
              >
                <div className="voice-stage-head">
                  <strong>
                    {stage.stage} · {stage.role.toUpperCase()}
                  </strong>
                  <span className={`voice-kind-pill voice-kind-${stage.run_kind}`}>
                    {stage.ready ? (stage.external_egress ? "live" : "fixture") : "blocked"}
                  </span>
                </div>
                <span className="voice-stage-meta">{stage.label}</span>
                <code className="voice-stage-meta">{stage.model_id}</code>
                <span className="voice-stage-meta">
                  {stage.external_egress ? "Cloud egress approved only when selected" : "Local / zero cloud traffic"}
                </span>
                {stage.blocker && (
                  <span className="inline-err voice-stage-meta">{stage.blocker}</span>
                )}
              </div>
            ))}
          </div>

          {!activePreset.ready && activePreset.blocking_reason && (
            <div className="alert alert-warning" role="alert" data-testid="voice-preset-blocker">
              <strong>Live IN qualification blocked:</strong> {activePreset.blocking_reason}
            </div>
          )}

          <div className="voice-allowlist-row">
            <span>
              Allowed providers:{" "}
              <code data-testid="voice-allowlist">
                {activePreset.approved_providers.join(", ")}
              </code>
            </span>
            <span>
              {activePreset.external_egress
                ? "Cloud traffic restricted strictly to selected preset providers."
                : "Offline preset: zero external network requests."}
            </span>
          </div>
        </>
      )}

      <div className="voice-disclosure-box" role="note" data-testid="pre-input-disclosure">
        <strong>Pre-input Simulation Disclosure:</strong> {disclosureText}
        <label className="voice-disclosure-label">
          <input
            type="checkbox"
            data-testid="simulation-disclosure-checkbox"
            checked={simulationAcknowledged}
            disabled={!isIdle}
            onChange={(e) => onToggleDisclosureAck(e.target.checked)}
          />
          <span>
            I acknowledge this is a simulated Velora Finserve call and will use synthetic borrower
            details only (no real OTP, PIN, or banking credentials).
          </span>
        </label>
        {activePreset && !simulationAcknowledged && (
          <span className="inline-err" data-testid="disclosure-required-hint">
            Acknowledge the disclosure before starting a preset voice call or sending caller input.
          </span>
        )}
      </div>

      {metrics.stageError && (
        <div className="alert alert-error" role="alert" data-testid="voice-stage-error">
          <div className="alert-title-row">
            <strong>
              Stage error ({metrics.stageError.stage.toUpperCase()} · {metrics.stageError.code})
            </strong>
            {isLiveCall && (
              <button
                type="button"
                className="btn btn-danger btn-sm"
                data-testid="voice-error-hangup-btn"
                onClick={onHangUp}
              >
                Hang Up Cleanly
              </button>
            )}
          </div>
          <p>{metrics.stageError.message}</p>
          <p className="subtle">
            {metrics.stageError.fabricatedReply
              ? "Unexpected fabricated reply flag."
              : "No spoken reply was fabricated after the stage failure. Hang up cleanly or retry."}
          </p>
        </div>
      )}

      <div className="voice-metrics-grid" aria-label="Voice call timeline metrics and usage">
        <div className="voice-metric-card">
          <span className="meta-label">Active Month</span>
          <span className="voice-metric-val" data-testid="voice-active-month">
            {metrics.activeMonth ?? "—"}
          </span>
        </div>
        <div className="voice-metric-card">
          <span className="meta-label">Confirmed Demo Ref</span>
          <span className="voice-metric-val" data-testid="voice-confirmed-ref">
            {metrics.confirmedReference ?? "—"}
          </span>
        </div>
        <div className="voice-metric-card">
          <span className="meta-label">Speech End → First Audio</span>
          <span className="voice-metric-val" data-testid="voice-speech-to-render-ms">
            {fmtMs(metrics.latestSpeechEndToFirstRenderedMs)}
          </span>
        </div>
        <div className="voice-metric-card">
          <span className="meta-label">Turns (dup ignored)</span>
          <span className="voice-metric-val" data-testid="voice-turns-consumed">
            {metrics.turnsConsumed} ({metrics.duplicateTurnsIgnored})
          </span>
        </div>
        <div className="voice-metric-card">
          <span className="meta-label">STT Billable</span>
          <span className="voice-metric-val" data-testid="voice-stt-billable-ms">
            {metrics.sttBillableMs.toFixed(1)} ms
          </span>
        </div>
        <div className="voice-metric-card">
          <span className="meta-label">LLM Usage</span>
          <span className="voice-metric-val" data-testid="voice-llm-usage">
            {metrics.llmUsageTotal !== null
              ? `${metrics.llmUsageTotal} tok`
              : metrics.llmUsageSource === "unavailable_offline_fixture"
                ? "offline (n/a)"
                : "—"}
          </span>
        </div>
        <div className="voice-metric-card">
          <span className="meta-label">TTS Chars (spoken)</span>
          <span className="voice-metric-val" data-testid="voice-tts-chars">
            {metrics.ttsCharCount}
          </span>
        </div>
        <div className="voice-metric-card">
          <span className="meta-label">Latest Turn Warmth</span>
          <span className="voice-metric-val" data-testid="voice-latest-turn-warmth">
            {metrics.latestTurnWarmth ?? "—"}
          </span>
        </div>
      </div>

      <p className="voice-note">
        Timing note: ordinary latency is descriptive only pending baseline runs. Only sanitized
        caller-facing text is sent to TTS ({metrics.ttsSanitizedCount} replies sanitized this session).
      </p>
    </section>
  );
}
