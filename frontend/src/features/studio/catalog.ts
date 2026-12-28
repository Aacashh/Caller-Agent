import catalog from "../../../../backend/app/voice_models.json";
import type { HealthResponse, VoicePresetId } from "../../contracts/protocol.ts";

export const stages = ["stt", "llm", "tts"] as const;
export type Stage = typeof stages[number];
export type Selection = Record<Stage, string>;
export type Model = {
  label: string;
  provider: string;
  stage: string;
  rate?: number;
  cached?: number;
  output?: number;
};
export const models: Record<string, Model> = catalog.models;
export const pipelines = catalog.pipelines;
export const pricingVersion = catalog.version;

export function preset(id: VoicePresetId): Selection {
  const [, stt, llm, tts] = pipelines[id] ?? [];
  return { stt, llm, tts };
}

export function matchPreset(selection: Selection): VoicePresetId | undefined {
  return (Object.keys(pipelines) as VoicePresetId[]).find(id =>
    stages.every(stage => preset(id)[stage] === selection[stage]));
}

export function blocker(id: string, health: HealthResponse | null): string | null {
  if (!health) return "Connect the local call service to start this pipeline.";
  if (health.model_blockers && Object.hasOwn(health.model_blockers, id)) return health.model_blockers[id];
  if (models[id]?.provider === "fixture") return null;
  if (models[id]?.provider === "sarvam") return health.providers?.sarvam_key_present ? null : "Configure Sarvam on the backend.";
  return "Update the call service to enable this model.";
}

export function rateText(model: Model): string {
  if (!model.rate) return model.provider === "local" ? "Local · No API fee" : "Sample · No API fee";
  const symbol = model.provider === "mistral" ? "$" : "₹";
  if (model.stage === "llm") {
    const cache = model.cached !== model.rate ? ` · ${symbol}${model.cached} cached` : "";
    return `${symbol}${model.rate} in · ${symbol}${model.output} out${cache} / 1M tokens`;
  }
  return `${symbol}${model.rate} / ${model.stage === "tts" ? "1,000 characters" : "audio minute"}`;
}
