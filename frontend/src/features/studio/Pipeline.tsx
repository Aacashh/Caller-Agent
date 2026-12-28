import type { HealthResponse, VoicePresetId } from "../../contracts/protocol.ts";
import { blocker, matchPreset, models, pipelines, preset, pricingVersion, rateText, stages, type Selection } from "./catalog.ts";
import { formatMs, formatSpend, type SessionCostSummary } from "./studioUtils.ts";
import "./pipeline.css";

interface Props {
  value: Selection;
  onChange: (value: Selection) => void;
  locked: boolean;
  health: HealthResponse | null;
}

const labels = { stt: "Transcription", llm: "Dialogue", tts: "Voice" };

export function PipelinePicker({ value, onChange, locked, health }: Props) {
  const active = matchPreset(value);
  const status = health?.model_warmup;
  const warming = stages.filter(s => status?.[value[s]] === "warming");
  const failed = stages.filter(s => status?.[value[s]] === "failed");
  const reasons = [...new Set(stages.map(s => blocker(value[s], health)).filter(Boolean))];
  return (
    <div className="pipeline">
      <label className="setting-field">
        <span>Voice pipeline</span>
        <select value={active ?? ""} disabled={locked}
          onChange={e => onChange(preset(e.target.value as VoicePresetId))}>
          {!active && <option value="" disabled>Custom pipeline</option>}
          {Object.entries(pipelines).map(([id, [label]]) => (
            <option key={id} value={id}>{label}</option>
          ))}
        </select>
      </label>
      <div className="pipeline-summary">
        {stages.map(s => <span key={s}>{models[value[s]].label}</span>)}
        {models[value.stt].provider === "local" && value.tts.startsWith("local-") &&
          <span>Live captions with automatic turns · Sentence playback</span>}
        {models[value.stt].provider === "fixture" &&
          <small>Use text for your own questions. This pipeline skips microphone recognition.</small>}
        {warming.length > 0 && <small role="status">
          Warming up {warming.map(s => models[value[s]].label).join(", ")}. The first reply may take longer.
        </small>}
        {failed.length > 0 && <small role="status">
          Warm-up failed for {failed.map(s => models[value[s]].label).join(", ")}. The call will retry.
        </small>}
        {reasons.length > 0 && <p role="status">{reasons.join(" ")}</p>}
      </div>
    </div>
  );
}

type VoiceSettings = Record<string, string | number>;

export function StageControls({ value, onChange, locked, health, settings, onSettings }: Props & {
  settings: VoiceSettings;
  onSettings: (settings: VoiceSettings) => void;
}) {
  const controls = health?.voice_controls?.[value.tts] ?? {};
  return <>{stages.map(stage => (
    <label key={stage} className="setting-field">
      <span>{labels[stage]}</span>
      <select value={value[stage]} disabled={locked}
        onChange={e => onChange({ ...value, [stage]: e.target.value })}>
        {Object.entries(models).filter(([, m]) => m.stage === stage).map(([id, m]) => (
          <option key={id} value={id}>{m.label}{blocker(id, health) ? " · Setup needed" : ""}</option>
        ))}
      </select>
      <small>{rateText(models[value[stage]])}</small>
    </label>
  ))}
  {Object.entries(controls).map(([name, spec]) => {
    const current = settings[name] ?? spec.default;
    return <label key={value.tts + name} className="setting-field voice-control">
      <span>{spec.label} {typeof current === "number" && <output>{current}</output>}</span>
      {spec.options
        ? <select disabled={locked} value={current} onChange={e => onSettings({ ...settings, [name]: e.target.value })}>
            {Object.entries(spec.options).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        : <input type="range" disabled={locked} min={spec.min} max={spec.max} step={spec.step} value={current}
            onChange={e => onSettings({ ...settings, [name]: e.target.valueAsNumber })} />}
    </label>;
  })}
  {Object.keys(settings).length > 0 &&
    <button type="button" disabled={locked} onClick={() => onSettings({})}>Reset voice settings</button>}
  </>;
}

export function CallMetrics({ cost, selection }: { cost: SessionCostSummary; selection: Selection }) {
  const usage = {
    stt: `${(cost.sttBillableMs / 1000).toFixed(1)} s`,
    llm: `${cost.llmPromptTokens} in / ${cost.llmCompletionTokens} out`,
    tts: `${cost.ttsCharCount} chars`,
  };
  const inr = { stt: cost.sttCostInr, llm: cost.llmCostInr, tts: cost.ttsCostInr };
  const usdOnly = stages.some(s => models[selection[s]]?.provider === "mistral")
    && !stages.some(s => models[selection[s]]?.provider === "sarvam");
  return <details className="call-metrics">
    <summary>
      <span>Estimated cost <strong data-testid="session-cost-value">
        {cost.incomplete ? "Partial · " : ""}
        {usdOnly && !cost.totalCostUsd ? "$0.00" : formatSpend(cost.totalCostInr, cost.totalCostUsd)}
      </strong></span>
      <span>Avg. reply <strong>{formatMs(cost.latency.playback)}</strong></span>
    </summary>
    <div className="metric-rows">
      {stages.map(s => {
        const model = models[selection[s]];
        return <div key={s}>
          <span>{labels[s]} · {formatMs(cost.latency[s])}</span>
          <strong>{model?.provider === "mistral" && !cost.usd[s] ? "$0.00" : formatSpend(inr[s], cost.usd[s])}</strong>
          <small>{model?.label} · {usage[s]}</small>
          <small>{model && rateText(model)}</small>
        </div>;
      })}
    </div>
    <p>Mean times cover transcription after speech ends, dialogue with tools, and synthesis to first audio. Reply time ends at browser playback. A dash means no measurement.</p>
    <p>API estimates as of {pricingVersion}. Local compute and taxes excluded. <a href="https://docs.mistral.ai/inference/pricing" target="_blank" rel="noreferrer">Mistral rates</a> · <a href="https://www.sarvam.ai/api-pricing" target="_blank" rel="noreferrer">Sarvam rates</a></p>
  </details>;
}
