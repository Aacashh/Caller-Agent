/**
 * India voice preset catalog helpers and timeline metrics reducer (Ticket #6).
 *
 * Pure functions keep preset readiness, live/fixture/blocked labeling, warm/cold tracking,
 * per-stage usage, and speech-end-to-first-rendered-audio timing easy to test independently.
 */

import type {
  CallEvent,
  VoicePresetDescriptor,
  VoicePresetsResponse,
  VoiceRunKind,
} from "../../contracts/protocol.ts";

export const DEFAULT_SIMULATION_DISCLOSURE =
  "Simulated Velora Finserve local assistant. Use synthetic test details only.";

export const FALLBACK_VOICE_PRESETS: VoicePresetDescriptor[] = [
  {
    preset_id: "in-fixture-offline",
    label: "IN · Offline Fixture (S1 + L1 + T1 doubles)",
    region: "IN",
    description:
      "Deterministic offline India voice pipeline exercising verified May EMI dispute and confirmation with zero cloud traffic.",
    mode: "fixture",
    turn_mode: "manual_test",
    run_kind: "fixture",
    ready: true,
    external_egress: false,
    approved_providers: ["fixture-saaras-v4", "scripted-emi-local", "fixture-bulbul-v4"],
    cloud_egress_policy: "offline_zero_cloud_traffic",
    mistral_authorizes_sarvam: false,
    blocking_reason: null,
    stages: [
      {
        stage: "S1",
        role: "stt",
        label: "Fixture Saaras v4",
        provider_id: "fixture-saaras-v4",
        model_id: "saaras:v4-fixture",
        ready: true,
        run_kind: "fixture",
        external_egress: false,
        blocker: null,
      },
      {
        stage: "L1",
        role: "llm",
        label: "Scripted EMI Local",
        provider_id: "scripted-emi-local",
        model_id: "scripted-emi-local",
        ready: true,
        run_kind: "fixture",
        external_egress: false,
        blocker: null,
      },
      {
        stage: "T1",
        role: "tts",
        label: "Fixture Bulbul v4 Flash",
        provider_id: "fixture-bulbul-v4",
        model_id: "bulbul:v4-flash (fixture)",
        ready: true,
        run_kind: "fixture",
        external_egress: false,
        blocker: null,
      },
    ],
  },
  {
    preset_id: "in-sarvam-live",
    label: "IN · Sarvam Live (S1 + L1 + T1)",
    region: "IN",
    description:
      "Live India cloud voice pipeline: Saaras v4 STT → Sarvam 105B Conversations → Bulbul v4 Flash TTS. Requires SARVAM_API_KEY on backend.",
    mode: "live",
    turn_mode: "manual_test",
    run_kind: "blocked",
    ready: false,
    external_egress: true,
    approved_providers: ["saaras-v4", "sarvam-105b-conversations", "bulbul-v4-flash"],
    cloud_egress_policy: "restricted_to_selected_providers_only",
    mistral_authorizes_sarvam: false,
    blocking_reason:
      "SARVAM_API_KEY is not configured on the backend. MISTRAL_KEY cannot authenticate Sarvam.",
    stages: [
      {
        stage: "S1",
        role: "stt",
        label: "Sarvam Saaras v4",
        provider_id: "saaras-v4",
        model_id: "saaras:v4",
        ready: false,
        run_kind: "blocked",
        external_egress: true,
        blocker:
          "SARVAM_API_KEY is not configured on the backend. MISTRAL_KEY cannot authenticate Sarvam.",
      },
      {
        stage: "L1",
        role: "llm",
        label: "Sarvam 105B Conversations",
        provider_id: "sarvam-105b-conversations",
        model_id: "sarvam-105b-conversations",
        ready: false,
        run_kind: "blocked",
        external_egress: true,
        blocker:
          "SARVAM_API_KEY is not configured on the backend. MISTRAL_KEY cannot authenticate Sarvam.",
      },
      {
        stage: "T1",
        role: "tts",
        label: "Sarvam Bulbul v4 Flash",
        provider_id: "bulbul-v4-flash",
        model_id: "bulbul:v4-flash",
        ready: false,
        run_kind: "blocked",
        external_egress: true,
        blocker:
          "SARVAM_API_KEY is not configured on the backend. MISTRAL_KEY cannot authenticate Sarvam.",
      },
    ],
  },
];

export async function fetchVoicePresets(): Promise<VoicePresetsResponse> {
  const res = await fetch("/api/voice/presets", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Voice presets request failed (${res.status})`);
  }
  return (await res.json()) as VoicePresetsResponse;
}

export interface VoiceStageError {
  stage: string;
  code: string;
  message: string;
  recoverable: boolean;
  fabricatedReply: boolean;
  turnId: string | null;
}

export interface VoiceCallMetrics {
  presetId: string | null;
  runKind: VoiceRunKind | "local" | null;
  sessionWarmth: "cold" | "warm" | null;
  latestTurnWarmth: "cold" | "warm" | null;
  simulationAcknowledged: boolean;
  approvedProviders: string[];
  activeMonth: string | null;
  confirmedReference: string | null;
  turnsConsumed: number;
  duplicateTurnsIgnored: number;
  sttBillableMs: number;
  llmUsageTotal: number | null;
  llmUsageSource: string | null;
  ttsCharCount: number;
  latestSpeechEndToFirstRenderedMs: number | null;
  latestSpokenText: string | null;
  ttsSanitizedCount: number;
  stageError: VoiceStageError | null;
}

function asFiniteNum(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function reduceVoiceCallMetrics(
  events: CallEvent[],
  sessionId: string | null,
): VoiceCallMetrics {
  const scoped = sessionId ? events.filter((ev) => ev.session_id === sessionId) : [];
  let presetId: string | null = null;
  let runKind: VoiceRunKind | "local" | null = null;
  let sessionWarmth: "cold" | "warm" | null = null;
  let latestTurnWarmth: "cold" | "warm" | null = null;
  let simulationAcknowledged = false;
  let approvedProviders: string[] = [];
  let activeMonth: string | null = null;
  let confirmedReference: string | null = null;
  let turnsConsumed = 0;
  let duplicateTurnsIgnored = 0;
  let sttBillableMs = 0;
  let llmUsageTotal: number | null = null;
  let llmUsageSource: string | null = null;
  let ttsCharCount = 0;
  let latestSpeechEndToFirstRenderedMs: number | null = null;
  let latestSpokenText: string | null = null;
  let ttsSanitizedCount = 0;
  let stageError: VoiceStageError | null = null;

  for (const ev of scoped) {
    if (ev.type === "session.started") {
      presetId = typeof ev.payload.preset_id === "string" ? ev.payload.preset_id : null;
      const rk = ev.payload.run_kind;
      runKind = rk === "live" || rk === "fixture" || rk === "blocked" || rk === "local" ? rk : null;
      sessionWarmth =
        ev.payload.run_warmth === "cold" || ev.payload.run_warmth === "warm"
          ? ev.payload.run_warmth
          : null;
      simulationAcknowledged = ev.payload.simulation_acknowledged === true;
      approvedProviders = Array.isArray(ev.payload.approved_providers)
        ? ev.payload.approved_providers.map((item) => String(item))
        : [];
      continue;
    }

    if (ev.type === "stt.final") {
      const billable = asFiniteNum(ev.payload.stt_billable_ms ?? ev.payload.billable_audio_ms);
      if (billable !== null) {
        sttBillableMs = Math.round((sttBillableMs + billable) * 100) / 100;
      }
      if (ev.payload.run_warmth === "cold" || ev.payload.run_warmth === "warm") {
        latestTurnWarmth = ev.payload.run_warmth;
      }
      continue;
    }

    if (ev.type === "tool.outcome") {
      if (typeof ev.payload.confirmed_demo_reference === "string") {
        confirmedReference = ev.payload.confirmed_demo_reference;
      }
      if (typeof ev.payload.active_month === "string") {
        activeMonth = ev.payload.active_month;
      }
      continue;
    }

    if (ev.type === "llm.reply_text") {
      turnsConsumed += 1;
      if (typeof ev.payload.active_month === "string") {
        activeMonth = ev.payload.active_month;
      }
      if (typeof ev.payload.confirmed_demo_reference === "string") {
        confirmedReference = ev.payload.confirmed_demo_reference;
      }
      if (ev.payload.run_warmth === "cold" || ev.payload.run_warmth === "warm") {
        latestTurnWarmth = ev.payload.run_warmth;
      }
      if (ev.payload.tts_sanitized === true) {
        ttsSanitizedCount += 1;
      }
      const usage = ev.payload.llm_usage as Record<string, unknown> | undefined;
      if (usage) {
        const total = asFiniteNum(usage.total);
        if (total !== null) {
          llmUsageTotal = (llmUsageTotal ?? 0) + total;
        }
        if (typeof usage.usage_source === "string") {
          llmUsageSource = usage.usage_source;
        }
      }
      continue;
    }

    if (ev.type === "tts.requested") {
      const chars = asFiniteNum(ev.payload.tts_char_count ?? ev.payload.char_count);
      if (chars !== null) {
        ttsCharCount += chars;
      }
      if (typeof ev.payload.spoken_text === "string") {
        latestSpokenText = ev.payload.spoken_text;
      }
      continue;
    }

    if (ev.type === "playback.started") {
      const se2r = asFiniteNum(ev.payload.speech_end_to_first_rendered_audio_ms);
      if (se2r !== null) {
        latestSpeechEndToFirstRenderedMs = se2r;
      }
      continue;
    }

    if (ev.type === "error" && (ev.source === "stt" || ev.source === "llm" || ev.source === "tts")) {
      stageError = {
        stage: typeof ev.payload.stage === "string" ? ev.payload.stage : ev.source,
        code: typeof ev.payload.code === "string" ? ev.payload.code : `${ev.source}_error`,
        message: typeof ev.payload.message === "string" ? ev.payload.message : "Stage failed.",
        recoverable: ev.payload.recoverable !== false,
        fabricatedReply: ev.payload.fabricated_reply === true,
        turnId: ev.turn_id,
      };
      continue;
    }

    if (ev.type === "session.ended") {
      const consumed = asFiniteNum(ev.payload.turns_consumed);
      if (consumed !== null) turnsConsumed = consumed;
      const dups = asFiniteNum(ev.payload.duplicate_turns_ignored);
      if (dups !== null) duplicateTurnsIgnored = dups;
      if (typeof ev.payload.active_month === "string") {
        activeMonth = ev.payload.active_month;
      }
      const usage = ev.payload.stage_usage as Record<string, unknown> | undefined;
      if (usage) {
        const endStt = asFiniteNum(usage.stt_billable_ms);
        if (endStt !== null) sttBillableMs = endStt;
        const endTts = asFiniteNum(usage.tts_char_count);
        if (endTts !== null) ttsCharCount = endTts;
        const endLlm = usage.llm_usage as Record<string, unknown> | undefined;
        if (endLlm) {
          const endTotal = asFiniteNum(endLlm.total);
          if (endTotal !== null) llmUsageTotal = endTotal;
          if (typeof endLlm.usage_source === "string") {
            llmUsageSource = endLlm.usage_source;
          }
        }
      }
    }
  }

  return {
    presetId,
    runKind,
    sessionWarmth,
    latestTurnWarmth,
    simulationAcknowledged,
    approvedProviders,
    activeMonth,
    confirmedReference,
    turnsConsumed,
    duplicateTurnsIgnored,
    sttBillableMs,
    llmUsageTotal,
    llmUsageSource,
    ttsCharCount,
    latestSpeechEndToFirstRenderedMs,
    latestSpokenText,
    ttsSanitizedCount,
    stageError,
  };
}
