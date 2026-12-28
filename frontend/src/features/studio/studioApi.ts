/**
 * Safe, tolerant API client helpers for the Voice Agent Studio tabs.
 * Gracefully degrades when optional backend endpoints are offline or mocked in tests.
 */

import type { PersistedSessionSummary } from "../../contracts/protocol.ts";
import {
  FALLBACK_GUARDRAILS,
  FALLBACK_KNOWLEDGE_CATALOG,
  type GuardrailDescriptor,
  type KnowledgeCatalog,
} from "./studioUtils.ts";

export interface OverallUsageSummary {
  total_calls: number;
  live_calls: number;
  fixture_calls: number;
  total_turns: number;
  total_duration_ms: number;
  total_stt_billable_ms: number;
  total_llm_tokens: number;
  total_tts_chars: number;
  total_cost_inr: number;
  total_cost_usd?: number;
  currency: string;
}

export interface SessionUsageSummary {
  run_kind?: "live" | "fixture" | "local";
  providers?: {
    stt?: string | null;
    llm?: string | null;
    tts?: string | null;
    preset_id?: string | null;
  };
  stt_billable_ms?: number;
  llm_prompt_tokens?: number;
  llm_completion_tokens?: number;
  llm_total_tokens?: number;
  tts_char_count?: number;
  cost_inr?: {
    stt: number;
    llm: number;
    tts: number;
    total: number;
  };
  cost_usd?: { stt: number; llm: number; tts: number; total: number };
  latency_ms?: Record<string, number | null>;
  usage_incomplete?: boolean;
  currency?: string;
  is_estimated?: boolean;
  is_fixture_zero_cost?: boolean;
}

export interface EnrichedSessionSummary extends PersistedSessionSummary {
  run_kind?: "live" | "fixture" | "local";
  turn_mode?: string | null;
  providers?: {
    stt?: string | null;
    llm?: string | null;
    tts?: string | null;
    preset_id?: string | null;
    turn_mode?: string | null;
  };
  usage_summary?: SessionUsageSummary;
}

export interface SessionsListResponse {
  sessions: EnrichedSessionSummary[];
  overall_summary: OverallUsageSummary;
  db_enabled: boolean;
  trace_log_path: string;
}

function computeClientOverallSummary(sessions: EnrichedSessionSummary[]): OverallUsageSummary {
  let liveCalls = 0;
  let fixtureCalls = 0;
  let totalTurns = 0;
  let totalDurationMs = 0;
  let totalSttMs = 0;
  let totalLlmTokens = 0;
  let totalTtsChars = 0;
  let totalCostInr = 0;
  let totalCostUsd = 0;

  for (const s of sessions) {
    if (s.run_kind === "live" || s.mode === "live") liveCalls += 1;
    else fixtureCalls += 1;
    totalTurns += Number(s.turn_count ?? 0);
    totalDurationMs += Number(s.duration_ms ?? 0);
    const u = s.usage_summary;
    if (u) {
      totalSttMs += Number(u.stt_billable_ms ?? 0);
      totalLlmTokens += Number(u.llm_total_tokens ?? 0);
      totalTtsChars += Number(u.tts_char_count ?? 0);
      totalCostUsd += Number(u.cost_usd?.total ?? 0);
      totalCostInr += Number(u.cost_inr?.total ?? 0);
    }
  }

  return {
    total_calls: sessions.length,
    live_calls: liveCalls,
    fixture_calls: fixtureCalls,
    total_turns: totalTurns,
    total_duration_ms: totalDurationMs,
    total_stt_billable_ms: totalSttMs,
    total_llm_tokens: totalLlmTokens,
    total_tts_chars: totalTtsChars,
    total_cost_inr: totalCostInr,
    total_cost_usd: totalCostUsd,
    currency: "INR",
  };
}

export async function fetchSessionsWithSummary(limit = 50): Promise<SessionsListResponse> {
  const res = await fetch(`/api/observability/sessions?limit=${encodeURIComponent(String(limit))}`, {
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(`Failed to fetch sessions (${res.status})`);
  }
  const data = (await res.json()) as Record<string, unknown>;
  const sessions = Array.isArray(data.sessions) ? (data.sessions as EnrichedSessionSummary[]) : [];
  const overall =
    data.overall_summary && typeof data.overall_summary === "object"
      ? (data.overall_summary as OverallUsageSummary)
      : computeClientOverallSummary(sessions);
  return {
    sessions,
    overall_summary: overall,
    db_enabled: data.db_enabled !== false,
    trace_log_path:
      typeof data.trace_log_path === "string"
        ? data.trace_log_path
        : "backend/data/call_traces.jsonl",
  };
}

export async function fetchExportPayload(sessionId?: string): Promise<Record<string, unknown>> {
  const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const res = await fetch(`/api/observability/export${qs}`, { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Export endpoint failed (${res.status})`);
  }
  return (await res.json()) as Record<string, unknown>;
}

export async function fetchKnowledgeCatalog(): Promise<{ catalog: KnowledgeCatalog; live: boolean }> {
  if (import.meta.env.MODE === "demo") return { catalog: FALLBACK_KNOWLEDGE_CATALOG, live: false };
  try {
    const res = await fetch("/api/knowledge", { cache: "no-store" });
    if (!res.ok) {
      return { catalog: FALLBACK_KNOWLEDGE_CATALOG, live: false };
    }
    const data = (await res.json()) as Record<string, unknown>;
    if (!data || typeof data !== "object" || !("entity" in data) || !("topics" in data)) {
      return { catalog: FALLBACK_KNOWLEDGE_CATALOG, live: false };
    }
    const rawGuardrails = Array.isArray(data.guardrails) && data.guardrails.length > 0
      ? (data.guardrails as Array<Record<string, unknown>>)
      : null;
    const guardrails: GuardrailDescriptor[] = rawGuardrails
      ? rawGuardrails.map((g, idx) => ({
          id: typeof g.id === "string" ? g.id : `G${idx + 1}`,
          title: typeof g.title === "string" ? g.title : `Guardrail ${idx + 1}`,
          layer: typeof g.layer === "string" ? g.layer : "Backend",
          mechanism:
            typeof g.mechanism === "string" && g.mechanism
              ? g.mechanism
              : typeof g.enforcement === "string"
                ? g.enforcement
                : "",
          guarantee:
            typeof g.guarantee === "string" && g.guarantee
              ? g.guarantee
              : typeof g.module === "string" && g.module
                ? `Enforced in ${g.module}`
                : "Hard backend boundary",
        }))
      : FALLBACK_GUARDRAILS;
    return {
      live: true,
      catalog: {
        version: typeof data.version === "string" ? data.version : "velora-demo-v1",
        captured_date: typeof data.captured_date === "string" ? data.captured_date : undefined,
        entity: data.entity as KnowledgeCatalog["entity"],
        topics: (data.topics as KnowledgeCatalog["topics"]) ?? FALLBACK_KNOWLEDGE_CATALOG.topics,
        conflicts: Array.isArray(data.conflicts) ? (data.conflicts as KnowledgeCatalog["conflicts"]) : [],
        sources: Array.isArray(data.sources) ? (data.sources as KnowledgeCatalog["sources"]) : [],
        guardrails,
      },
    };
  } catch {
    return { catalog: FALLBACK_KNOWLEDGE_CATALOG, live: false };
  }
}
