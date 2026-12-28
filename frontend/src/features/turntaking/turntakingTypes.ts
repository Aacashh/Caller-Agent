/**
 * TypeScript contracts and pure reducer helpers for Ticket #7 Turn-Taking & Interruption UI.
 */

import type { CallEvent } from "../../contracts/protocol.ts";

export type TurnMode = "manual_test" | "shared_vad" | "provider_native";

export interface TurnTakingConfigSnapshot {
  turn_mode: TurnMode;
  complete_silence_ms: number;
  unfinished_silence_ms: number;
  backchannel_max_ms: number;
  takeover_min_ms?: number;
  signal_source?: string;
  silero_available?: boolean;
  unavailable_signals?: string[];
  vad_detail?: string;
}

export interface TurnTakingStatusResponse {
  supported_turn_modes: TurnMode[];
  unsupported_turn_modes: TurnMode[];
  default_complete_silence_ms: number;
  default_unfinished_silence_ms: number;
  default_backchannel_max_ms: number;
  signal_source: string;
  silero_available: boolean;
  unavailable_signals: string[];
  detail: string;
}

export interface BenchmarkTrialExample {
  trial_id: string;
  label: "interruption" | "acknowledgment";
  language: "EN" | "HI" | "HX";
  transcript: string;
  speech_duration_ms: number;
  onset_ms: number;
  playback_stop_ms: number | null;
  onset_to_stop_ms: number | null;
  decision: "backchannel_continue" | "takeover_stop";
  false_stop: boolean;
  missed_stop: boolean;
  signal_source: string;
  unavailable_signals: string[];
  is_fixture_sample: boolean;
  notes: string | null;
}

export interface TurnTakingBenchmarkResponse {
  evidence_kind: string;
  total_trials: number;
  sample_qualifies_full_benchmark: boolean;
  full_benchmark_required: {
    total_trials: number;
    interruptions_per_default: number;
    acknowledgments_per_default: number;
    per_language_each: number;
  };
  qualification_note: string;
  interruption_gate: {
    metric: string;
    goal_p95_ms: number;
    count: number;
    measured_count: number;
    missed_stop_count: number;
    p50_ms: number | null;
    p95_ms: number | null;
    max_ms: number | null;
    meets_goal_on_sample: boolean | null;
    by_language: Record<string, number>;
  };
  acknowledgment_gate: {
    metric: string;
    goal_max_rate: number;
    count: number;
    false_stop_count: number;
    false_stop_rate: number | null;
    meets_goal_on_sample: boolean | null;
    by_language: Record<string, number>;
  };
  ordinary_response_latency: {
    metric: string;
    count: number;
    p50_ms: number | null;
    p95_ms: number | null;
    note: string;
  };
  examples: BenchmarkTrialExample[];
  signal_source?: string;
  silero_available?: boolean;
  unavailable_signals?: string[];
}

export type DecisionCategory =
  | "wait"
  | "commit_turn"
  | "backchannel_continue"
  | "takeover_stop";

export interface TurnTakingDecisionEntry {
  eventId: string;
  sequence: number;
  eventType: string;
  turnId: string | null;
  decision: DecisionCategory;
  reason: string;
  onsetMs: number | null;
  appliedThresholdMs: number | null;
  playbackStopMs: number | null;
  onsetToStopMs: number | null;
  signalSource: string | null;
  unavailableSignals: string[];
  transcript: string;
  evidenceSummary: string;
  pauseResets: number | null;
  heardText: string | null;
  unheardTail: string | null;
  truncationCertainty: string | null;
  clarificationNeeded: boolean;
  clarificationNote: string | null;
  cancelledGeneration: number | null;
}

export interface LiveTurnTakingSummary {
  effectiveConfig: TurnTakingConfigSnapshot | null;
  decisions: TurnTakingDecisionEntry[];
  lastOrdinaryLatencyMs: number | null;
  ordinaryLatencyCount: number;
  lastInterruptionStopMs: number | null;
  takeoverCount: number;
  backchannelCount: number;
  falseStopCount: number;
  signalSource: string | null;
  unavailableSignals: string[];
}

export function deriveTurnTakingSummary(events: CallEvent[]): LiveTurnTakingSummary {
  let effectiveConfig: TurnTakingConfigSnapshot | null = null;
  const decisions: TurnTakingDecisionEntry[] = [];
  let lastOrdinaryLatencyMs: number | null = null;
  let ordinaryLatencyCount = 0;
  let lastInterruptionStopMs: number | null = null;
  let takeoverCount = 0;
  let backchannelCount = 0;
  let falseStopCount = 0;
  let signalSource: string | null = null;
  const unavailableSet = new Set<string>();

  for (const ev of events) {
    const p = ev.payload ?? {};

    if (ev.type === "session.started" || ev.type === "turntaking.config_updated") {
      const cfg = p.turntaking as TurnTakingConfigSnapshot | undefined;
      if (cfg && typeof cfg === "object") {
        effectiveConfig = cfg;
        if (typeof cfg.signal_source === "string") signalSource = cfg.signal_source;
        if (Array.isArray(cfg.unavailable_signals)) {
          for (const sig of cfg.unavailable_signals) {
            if (typeof sig === "string") unavailableSet.add(sig);
          }
        }
      }
    }

    if (ev.type === "playback.started") {
      const ordinary = p.speech_end_to_first_rendered_audio_ms;
      if (typeof ordinary === "number" && Number.isFinite(ordinary)) {
        lastOrdinaryLatencyMs = ordinary;
        ordinaryLatencyCount += 1;
      }
    }

    if (
      ev.type === "turntaking.decision" ||
      ev.type === "interruption.backchannel" ||
      ev.type === "interruption.takeover"
    ) {
      const rawDecision = String(p.decision ?? "");
      if (
        rawDecision !== "wait" &&
        rawDecision !== "commit_turn" &&
        rawDecision !== "backchannel_continue" &&
        rawDecision !== "takeover_stop"
      ) {
        continue;
      }

      const evSig = typeof p.signal_source === "string" ? p.signal_source : signalSource;
      if (evSig) signalSource = evSig;

      const evUnavail = Array.isArray(p.unavailable_signals)
        ? p.unavailable_signals.filter((s): s is string => typeof s === "string")
        : [];
      for (const s of evUnavail) unavailableSet.add(s);

      const truncation = p.truncation as Record<string, unknown> | undefined;
      const evidence = p.evidence as Record<string, unknown> | undefined;
      const completeness = p.completeness as Record<string, unknown> | undefined;

      let evidenceSummary = String(p.reason ?? "");
      if (evidence?.matched_cue) {
        evidenceSummary = `${evidenceSummary} · cue="${String(evidence.matched_cue)}"`;
      } else if (completeness?.status) {
        evidenceSummary = `${evidenceSummary} · completeness=${String(completeness.status)}`;
      }
      if (evidence?.timer_reset === true) {
        evidenceSummary = `${evidenceSummary} · timer reset`;
      }
      if (typeof p.silence_elapsed_ms === "number") {
        evidenceSummary = `${evidenceSummary} · silence=${Math.round(p.silence_elapsed_ms)}ms`;
      }
      if (typeof p.speech_duration_ms === "number" && p.speech_duration_ms > 0) {
        evidenceSummary = `${evidenceSummary} · dur=${Math.round(p.speech_duration_ms)}ms`;
      }

      const onsetToStop =
        typeof p.onset_to_stop_ms === "number" && Number.isFinite(p.onset_to_stop_ms)
          ? p.onset_to_stop_ms
          : null;
      if (ev.type === "interruption.takeover") {
        takeoverCount += 1;
        if (p.false_stop === true) falseStopCount += 1;
        if (onsetToStop !== null) lastInterruptionStopMs = onsetToStop;
      } else if (ev.type === "interruption.backchannel") {
        backchannelCount += 1;
      }

      decisions.push({
        eventId: ev.event_id,
        sequence: ev.sequence,
        eventType: ev.type,
        turnId: ev.turn_id,
        decision: rawDecision,
        reason: String(p.reason ?? ""),
        onsetMs: typeof p.onset_ms === "number" ? p.onset_ms : null,
        appliedThresholdMs:
          typeof p.applied_threshold_ms === "number" ? p.applied_threshold_ms : null,
        playbackStopMs:
          typeof p.playback_stop_ms === "number" ? p.playback_stop_ms : null,
        onsetToStopMs: onsetToStop,
        signalSource: evSig,
        unavailableSignals: evUnavail,
        transcript: typeof p.transcript === "string" ? p.transcript : "",
        evidenceSummary,
        pauseResets: typeof p.pause_resets === "number" ? p.pause_resets : null,
        heardText:
          truncation && typeof truncation.heard_text === "string"
            ? truncation.heard_text
            : null,
        unheardTail:
          truncation && typeof truncation.unheard_tail === "string"
            ? truncation.unheard_tail
            : null,
        truncationCertainty:
          truncation && typeof truncation.truncation_certainty === "string"
            ? truncation.truncation_certainty
            : null,
        clarificationNeeded: Boolean(truncation?.clarification_needed),
        clarificationNote:
          truncation && typeof truncation.clarification_note === "string"
            ? truncation.clarification_note
            : null,
        cancelledGeneration:
          typeof p.cancelled_generation === "number" ? p.cancelled_generation : null,
      });
    }
  }

  return {
    effectiveConfig,
    decisions: decisions.slice().reverse(),
    lastOrdinaryLatencyMs,
    ordinaryLatencyCount,
    lastInterruptionStopMs,
    takeoverCount,
    backchannelCount,
    falseStopCount,
    signalSource,
    unavailableSignals: Array.from(unavailableSet),
  };
}

export function formatDecisionLabel(decision: DecisionCategory): string {
  switch (decision) {
    case "wait":
      return "Wait";
    case "commit_turn":
      return "Speak / Commit";
    case "backchannel_continue":
      return "Continue (Backchannel)";
    case "takeover_stop":
      return "Stop (Takeover)";
  }
}

export async function fetchTurnTakingStatus(): Promise<TurnTakingStatusResponse> {
  const res = await fetch("/api/turntaking/status", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Turn-taking status failed (${res.status})`);
  }
  return (await res.json()) as TurnTakingStatusResponse;
}

export async function fetchTurnTakingBenchmark(): Promise<TurnTakingBenchmarkResponse> {
  const res = await fetch("/api/turntaking/benchmark", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Turn-taking benchmark failed (${res.status})`);
  }
  return (await res.json()) as TurnTakingBenchmarkResponse;
}
