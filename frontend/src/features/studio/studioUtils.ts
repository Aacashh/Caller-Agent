/**
 * Pure utilities for the Velora Finserve Voice Agent Studio:
 * - Live INR spend & usage estimation (matching backend cost_tracker.py rate card)
 * - LangGraph node/edge & per-turn execution state derivation
 * - Safe JSON trace download helper
 * - Built-in fallback Velora Finserve knowledge & 7 guardrails catalog
 */

import type { CallEvent, VoicePresetId } from "../../contracts/protocol.ts";
import { sanitizeDisplayValue } from "../inspector/buildLocalWaterfall.ts";
import type { PlaybackStatus } from "../playback/playbackTiming.ts";

import { models, preset, stages, type Stage, type Model } from "./catalog.ts";

export interface SessionCostSummary {
  runKind: "live" | "fixture" | "local";
  sttBillableMs: number;
  llmPromptTokens: number;
  llmCompletionTokens: number;
  llmTotalTokens: number;
  ttsCharCount: number;
  sttCostInr: number;
  llmCostInr: number;
  ttsCostInr: number;
  totalCostInr: number;
  totalCostUsd: number;
  usd: Record<Stage, number>;
  latency: Record<Stage | "playback", number | null>;
  incomplete: boolean;
  isFixtureZeroCost: boolean;
  isEstimated: boolean;
}

export function formatDuration(ms: number): string {
  const safe = Math.max(0, Math.floor(ms / 1000));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function formatInr(amount: number, decimals = 4): string {
  const safe = Number.isFinite(amount) ? Math.max(0, amount) : 0;
  if (decimals === 2 || safe >= 1) {
    return `₹${safe.toFixed(2)}`;
  }
  return `₹${safe.toFixed(decimals)}`;
}

export function formatMs(ms: number | null | undefined): string {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return "—";
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`;
  return `${Math.round(ms)}ms`;
}

export function formatSpend(inr = 0, usd = 0): string {
  const dollar = usd < 0.000001 ? "<$0.000001" : "$" + usd.toFixed(6);
  if (usd > 0) return inr > 0 ? formatInr(inr) + " + " + dollar : dollar;
  return formatInr(inr, inr ? 4 : 2);
}

const latencyKeys = {
  "stt.final": ["stt", "finalize_ms"],
  "llm.reply_text": ["llm", "dialogue_ms"],
  "tts.first_audio_received": ["tts", "ttfa_ms"],
  "playback.started": ["playback", "speech_end_to_first_rendered_audio_ms"],
} as const;

export function computeLiveSessionCost(
  events: CallEvent[],
  providers?: { presetId?: VoicePresetId | null; stt?: string; llm?: string; tts?: string },
): SessionCostSummary {
  const session = events.find(ev => ev.type === "session.started")?.payload;
  const id = session?.preset_id as VoicePresetId | undefined;
  const selected = {
    ...(!session && providers?.presetId && preset(providers.presetId)), ...(!session && providers),
    ...(id && preset(id)), ...session?.providers as Record<Stage, string> | undefined,
  };
  const snapshot = session?.pricing as Partial<Record<Stage, Model>> | undefined;
  let sttBillableMs = 0, llmPromptTokens = 0, llmCompletionTokens = 0, cached = 0, ttsCharCount = 0;
  let incomplete = false;
  const samples: Record<Stage | "playback", number[]> = { stt: [], llm: [], tts: [], playback: [] };
  const count = (n: unknown) => typeof n === "number" && Number.isFinite(n) && n > 0 ? n : 0;
  for (const ev of events) {
    const p = ev.payload;
    const timing = latencyKeys[ev.type as keyof typeof latencyKeys];
    if (timing) {
      const [stage, key] = timing;
      const value = p[key];
      if (typeof value === "number" && value >= 0) samples[stage].push(value);
    }
    if (ev.type === "stt.final") {
      if (typeof p.provider === "string") selected.stt ??= p.provider;
      sttBillableMs += count(p.billable_audio_ms ?? p.stt_billable_ms ?? p.audio_duration_ms);
    } else if (ev.type === "llm.reply_text" || ev.type === "llm.usage" || (ev.type === "error" && p.llm_usage)) {
      if (typeof p.provider === "string") selected.llm ??= p.provider;
      const usage = (p.llm_usage ?? p.usage ?? {}) as Record<string, unknown>;
      const prompt = usage.prompt ?? usage.prompt_tokens ?? usage.input_tokens;
      const completion = usage.completion ?? usage.completion_tokens ?? usage.output_tokens;
      llmPromptTokens += count(prompt);
      cached += Math.min(count(prompt), count(usage.cached ?? usage.cached_tokens ?? usage.cached_prompt_tokens));
      llmCompletionTokens += count(completion);
      if (prompt == null || completion == null || usage.complete === false) incomplete = true;
    } else if (ev.type === "tts.requested") {
      if (typeof p.provider === "string") selected.tts ??= p.provider;
      ttsCharCount += count(p.tts_char_count ?? p.char_count ?? Array.from(String(p.spoken_text ?? "")).length);
    }
  }
  const inr = { stt: 0, llm: 0, tts: 0 };
  const usd = { ...inr };
  let live = false;
  for (const stage of stages) {
    const model = snapshot?.[stage] ?? models[selected[stage] ?? ""];
    if (!model?.rate) continue;
    live = true;
    const amounts = model.provider === "mistral" ? usd : inr;
    if (stage === "stt") amounts.stt = sttBillableMs / 60000 * model.rate;
    if (stage === "llm") amounts.llm = ((llmPromptTokens - cached) * model.rate +
      cached * (model.cached ?? model.rate) + llmCompletionTokens * (model.output ?? 0)) / 1e6;
    if (stage === "tts") amounts.tts = ttsCharCount / 1000 * model.rate;
  }
  const mean = (a: number[]) => a.length ? a.reduce((s, v) => s + v, 0) / a.length : null;
  return {
    runKind: live ? "live" : stages.some(s => models[selected[s] ?? ""]?.provider === "fixture") ? "fixture" : "local",
    sttBillableMs, llmPromptTokens, llmCompletionTokens, llmTotalTokens: llmPromptTokens + llmCompletionTokens,
    ttsCharCount, sttCostInr: inr.stt, llmCostInr: inr.llm, ttsCostInr: inr.tts,
    totalCostInr: inr.stt + inr.llm + inr.tts, usd, totalCostUsd: usd.stt + usd.llm + usd.tts,
    isFixtureZeroCost: !live, isEstimated: live, incomplete: incomplete && !!models[selected.llm ?? ""]?.rate,
    latency: { stt: mean(samples.stt), llm: mean(samples.llm), tts: mean(samples.tts), playback: mean(samples.playback) },
  };
}

export function downloadJson(filename: string, payload: unknown): void {
  const json = JSON.stringify(payload, null, 2);
  const blob = new Blob([json], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function buildLocalSessionExport(
  sessionId: string | null,
  events: CallEvent[],
  cost: SessionCostSummary,
): Record<string, unknown> {
  return {
    exported_at_iso: new Date().toISOString(),
    scope: "session",
    session_id: sessionId ?? "local-unsaved",
    audio_retained: false,
    usage_summary: cost,
    event_count: events.length,
    events: sanitizeDisplayValue(events),
  };
}

// ---------------------------------------------------------------------------
// LangGraph Node & Branching State Derivation
// ---------------------------------------------------------------------------

export type LangGraphNodeId =
  | "vad_turn"
  | "stt_node"
  | "policy_in"
  | "verify_node"
  | "lookup_node"
  | "consent_node"
  | "complaint_node"
  | "knowledge_node"
  | "tts_out";

export type NodeStatus = "idle" | "active" | "ok" | "warn" | "blocked";

export interface LangGraphNodeState {
  id: LangGraphNodeId;
  label: string;
  subtitle: string;
  status: NodeStatus;
  visits: string[]; // e.g. ["T1", "T2"]
  superseded: boolean;
  lastDetail: string;
  lastEvents: CallEvent[];
}

export interface LangGraphEdge {
  from: LangGraphNodeId;
  to: LangGraphNodeId;
  active: boolean;
  visited: boolean;
  warn?: boolean;
}

export interface TurnToolCallSummary {
  eventId: string;
  toolName: string;
  status: string;
  guardrailBlocked: boolean;
  activeMonth: string | null;
  confirmedReference: string | null;
  reason: string | null;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
}

export interface TurnExecutionRecord {
  turnId: string;
  turnTag: string; // "T1", "T2"
  language: string | null;
  callerText: string;
  replyText: string;
  activeBranch: string | null;
  turnDecision: string | null;
  latencyMs: number | null;
  interrupted: boolean;
  confirmedReference: string | null;
  supersededMonths: string[];
  visitedNodes: LangGraphNodeId[];
  toolCalls: TurnToolCallSummary[];
  turnCostInr: number;
  turnCostUsd: number;
  events: CallEvent[];
}

export interface LangGraphState {
  nodes: Record<LangGraphNodeId, LangGraphNodeState>;
  edges: LangGraphEdge[];
  activeNodeId: LangGraphNodeId | null;
  turns: TurnExecutionRecord[];
  latestBranch: string | null;
  latestDecision: string | null;
  supersededMonths: string[];
  confirmedReference: string | null;
}

const NODE_META: Array<{ id: LangGraphNodeId; label: string; subtitle: string }> = [
  { id: "vad_turn", label: "Turn Detection", subtitle: "VAD · 450/1200ms" },
  { id: "stt_node", label: "STT", subtitle: "Speech recognition" },
  { id: "policy_in", label: "Redaction & Guardrails", subtitle: "OTP / PII Scrub" },
  { id: "verify_node", label: "Account Verify", subtitle: "verify_simulated_account" },
  { id: "lookup_node", label: "EMI Lookup API", subtitle: "lookup_emi_record" },
  { id: "consent_node", label: "Consent Gate", subtitle: "Explicit Write Ack" },
  { id: "complaint_node", label: "Complaint API", subtitle: "Idempotent Reconcile" },
  { id: "knowledge_node", label: "Velora Policy RAG", subtitle: "Demo Rules" },
  { id: "tts_out", label: "Reply Gate & TTS", subtitle: "Speech synthesis" },
];

const GRAPH_EDGE_DEFS: Array<[LangGraphNodeId, LangGraphNodeId]> = [
  ["vad_turn", "stt_node"],
  ["stt_node", "policy_in"],
  ["policy_in", "verify_node"],
  ["policy_in", "lookup_node"],
  ["policy_in", "consent_node"],
  ["policy_in", "complaint_node"],
  ["policy_in", "knowledge_node"],
  ["verify_node", "tts_out"],
  ["lookup_node", "tts_out"],
  ["consent_node", "tts_out"],
  ["complaint_node", "tts_out"],
  ["knowledge_node", "tts_out"],
  ["policy_in", "tts_out"],
];

function classifyToolToNode(toolName: string): LangGraphNodeId {
  const name = toolName.toLowerCase();
  if (name.includes("verify")) return "verify_node";
  if (name.includes("lookup_emi") || name.includes("reconciliation") || name.includes("emi_record")) {
    return "lookup_node";
  }
  if (name.includes("consent")) return "consent_node";
  if (name.includes("complaint")) return "complaint_node";
  if (name.includes("policy") || name.includes("knowledge") || name.includes("guidance")) {
    return "knowledge_node";
  }
  return "lookup_node";
}

function classifyBranchToNode(branch: string): LangGraphNodeId | null {
  const b = branch.toLowerCase();
  if (b.includes("verif")) return "verify_node";
  if (b.includes("lookup") || b.includes("supersed") || b.includes("month")) return "lookup_node";
  if (b.includes("consent")) return "consent_node";
  if (b.includes("complaint") || b.includes("pending") || b.includes("confirm")) return "complaint_node";
  if (b.includes("policy") || b.includes("scope") || b.includes("uncertain") || b.includes("guidance")) {
    return "knowledge_node";
  }
  return null;
}

export function buildLangGraphState(
  events: CallEvent[],
  activeTurnId: string | null,
  isCallLive: boolean,
  playbackStatus: PlaybackStatus,
  _isProviderLive = false,
): LangGraphState {
  const nodes = {} as Record<LangGraphNodeId, LangGraphNodeState>;
  for (const meta of NODE_META) {
    nodes[meta.id] = {
      id: meta.id,
      label: meta.label,
      subtitle: meta.subtitle,
      status: "idle",
      visits: [],
      superseded: false,
      lastDetail: "Waiting for turn events",
      lastEvents: [],
    };
  }

  const visitedEdges = new Set<string>();
  const activeEdges = new Set<string>();
  const supersededMonthSet = new Set<string>();
  let latestBranch: string | null = null;
  let latestDecision: string | null = null;
  let confirmedReference: string | null = null;
  let activeNodeId: LangGraphNodeId | null = null;

  const turnOrder: string[] = [];
  const turnMap = new Map<string, CallEvent[]>();

  for (const ev of events) {
    const p = ev.payload ?? {};
    if (ev.type === "turntaking.decision" && typeof p.decision === "string") {
      latestDecision = p.decision;
    } else if (ev.type === "interruption.backchannel") {
      latestDecision = "backchannel_continue";
    } else if (ev.type === "interruption.takeover") {
      latestDecision = "takeover_stop";
    } else if (ev.type === "lookup.superseded" && typeof p.superseded_month === "string") {
      supersededMonthSet.add(p.superseded_month);
    }

    if (ev.turn_id) {
      let bucket = turnMap.get(ev.turn_id);
      if (!bucket) {
        bucket = [];
        turnMap.set(ev.turn_id, bucket);
        turnOrder.push(ev.turn_id);
      }
      bucket.push(ev);
    }
  }

  const turns: TurnExecutionRecord[] = turnOrder.map((turnId, idx) => {
    const turnTag = `T${idx + 1}`;
    const tEvents = turnMap.get(turnId) ?? [];
    const visitedSet = new Set<LangGraphNodeId>();
    const toolCalls: TurnToolCallSummary[] = [];
    const turnSuperseded: string[] = [];
    let callerText = "";
    let replyText = "";
    let language: string | null = null;
    let activeBranch: string | null = null;
    let turnDecision: string | null = null;
    let latencyMs: number | null = null;
    let interrupted = false;
    let turnRef: string | null = null;


    const markNode = (id: LangGraphNodeId, status: NodeStatus, detail: string, ev: CallEvent) => {
      visitedSet.add(id);
      const n = nodes[id];
      if (!n.visits.includes(turnTag)) n.visits.push(turnTag);
      n.lastEvents = [...n.lastEvents.slice(-5), ev];
      if (detail) n.lastDetail = detail;
      // Preserve highest severity status: blocked > warn > ok
      if (status === "blocked") n.status = "blocked";
      else if (status === "warn" && n.status !== "blocked") n.status = "warn";
      else if (n.status === "idle") n.status = status;
    };

    for (const ev of tEvents) {
      const p = ev.payload ?? {};
      if (ev.language && !language) language = ev.language;


      if (ev.type === "turn.started" || ev.type === "turn.audio_started" || ev.type === "turntaking.decision") {
        const dec = typeof p.decision === "string" ? p.decision : ev.type;
        if (ev.type === "turntaking.decision") turnDecision = dec;
        markNode("vad_turn", "ok", `Decision: ${dec}`, ev);
      }

      if (ev.type === "interruption.backchannel") {
        turnDecision = "backchannel_continue";
        markNode("vad_turn", "ok", "Backchannel ignored — playback kept", ev);
      }

      if (ev.type === "interruption.takeover") {
        turnDecision = "takeover_stop";
        interrupted = true;
        markNode("vad_turn", "warn", "Takeover barge-in — playback stopped", ev);
      }

      if (ev.type === "stt.partial" || ev.type === "stt.final" || ev.type === "turn.input_text") {
        const text = typeof p.text === "string" ? p.text : "";
        if (text && (ev.type === "stt.final" || ev.type === "turn.input_text")) {
          callerText = text;
        }
        markNode("stt_node", ev.evidence_type === "unavailable" ? "warn" : "ok", text || ev.type, ev);
        visitedEdges.add("vad_turn->stt_node");
        markNode("policy_in", "ok", "Credential & OTP redaction passed", ev);
        visitedEdges.add("stt_node->policy_in");
      }

      if (ev.type === "policy.redacted" || (ev.source === "policy" && ev.type !== "reply_policy_gate")) {
        const blocked = Boolean(p.blocked || p.guardrail_blocked);
        markNode(
          "policy_in",
          blocked ? "blocked" : "warn",
          String(p.reason ?? "Sensitive pattern scrubbed"),
          ev,
        );
      }

      if (ev.type === "lookup.started" || ev.type === "lookup.completed") {
        const month = typeof p.month === "string" ? p.month : "—";
        markNode("lookup_node", "ok", `${ev.type === "lookup.started" ? "Checking" : "Completed"} ${month}`, ev);
        visitedEdges.add("policy_in->lookup_node");
      }

      if (ev.type === "lookup.superseded" || ev.type === "lookup.stale_result_discarded") {
        const oldMonth = typeof p.superseded_month === "string" ? p.superseded_month : String(p.month ?? "—");
        nodes.lookup_node.superseded = true;
        turnSuperseded.push(oldMonth);
        supersededMonthSet.add(oldMonth);
        markNode("lookup_node", "warn", `Superseded ${oldMonth} — stale result discarded`, ev);
        visitedEdges.add("policy_in->lookup_node");
      }

      if (ev.type === "tool.outcome") {
        const toolName = String(p.tool_name ?? p.name ?? "tool");
        const status = String(p.status ?? "ok");
        const blocked = Boolean(p.guardrail_blocked);
        const ref = typeof p.confirmed_demo_reference === "string" ? p.confirmed_demo_reference : null;
        if (ref) {
          turnRef = ref;
          confirmedReference = ref;
        }
        const targetNode = classifyToolToNode(toolName);
        const nodeStatus: NodeStatus = blocked
          ? "blocked"
          : status.includes("pending") || status.includes("fail") || status.includes("unverified")
            ? "warn"
            : "ok";
        markNode(targetNode, nodeStatus, `${toolName} -> ${status}`, ev);
        visitedEdges.add(`policy_in->${targetNode}`);
        visitedEdges.add(`${targetNode}->tts_out`);

        toolCalls.push({
          eventId: ev.event_id,
          toolName,
          status,
          guardrailBlocked: blocked,
          activeMonth: typeof p.active_month === "string" ? p.active_month : null,
          confirmedReference: ref,
          reason: typeof p.reason === "string" ? p.reason : null,
          input: sanitizeDisplayValue(
            (p.arguments ?? p.input ?? {
              active_month: p.active_month ?? null,
              action_id: p.action_id ?? null,
            }) as Record<string, unknown>,
          ) as Record<string, unknown>,
          output: sanitizeDisplayValue(p) as Record<string, unknown>,
        });
      }

      if (ev.type === "llm.reply_text") {
        replyText = typeof p.text === "string" ? p.text : replyText;
        if (typeof p.active_branch === "string") {
          activeBranch = p.active_branch;
          latestBranch = p.active_branch;
          const bNode = classifyBranchToNode(p.active_branch);
          if (bNode) {
            markNode(bNode, "ok", `Branch: ${p.active_branch}`, ev);
            visitedEdges.add(`policy_in->${bNode}`);
            visitedEdges.add(`${bNode}->tts_out`);
          }
        }
        if (typeof p.confirmed_demo_reference === "string" && p.confirmed_demo_reference) {
          turnRef = p.confirmed_demo_reference;
          confirmedReference = p.confirmed_demo_reference;
        }
        markNode("tts_out", "ok", `Reply ready (${String(p.provider ?? "local")})`, ev);
        visitedEdges.add("policy_in->tts_out");
      }

      if (ev.type === "tts.requested" || ev.type === "tts.audio_started" || ev.type === "playback.started") {
        if (ev.type === "playback.started") {

          if (typeof p.speech_end_to_first_rendered_audio_ms === "number") {
            latencyMs = p.speech_end_to_first_rendered_audio_ms;
          }
        }
        markNode("tts_out", "ok", ev.type, ev);
      }

      if (ev.type === "playback.cancelled") {
        interrupted = true;
        markNode("tts_out", "warn", `Playback interrupted (${String(p.reason ?? "barge_in")})`, ev);
      }
    }

    const start = events.find(e => e.type === "session.started");
    const turnCost = computeLiveSessionCost(start ? [start, ...tEvents] : tEvents);

    return {
      turnId,
      turnTag,
      language,
      callerText,
      replyText,
      activeBranch,
      turnDecision,
      latencyMs,
      interrupted,
      confirmedReference: turnRef,
      supersededMonths: turnSuperseded,
      visitedNodes: Array.from(visitedSet),
      toolCalls,
      turnCostInr: turnCost.totalCostInr,
      turnCostUsd: turnCost.totalCostUsd,
      events: tEvents,
    };
  });

  // Highlight currently active node for live animation
  if (isCallLive) {
    if (playbackStatus === "playing" || playbackStatus === "synthesizing") {
      activeNodeId = "tts_out";
      activeEdges.add("policy_in->tts_out");
    } else if (activeTurnId) {
      const latestTurn = turns[turns.length - 1];
      if (latestTurn && latestTurn.turnId === activeTurnId) {
        const lastVisited = latestTurn.visitedNodes[latestTurn.visitedNodes.length - 1];
        activeNodeId = lastVisited ?? "stt_node";
      } else {
        activeNodeId = "vad_turn";
      }
    } else {
      activeNodeId = "vad_turn";
    }
    if (activeNodeId) {
      nodes[activeNodeId].status = "active";
    }
  }

  const edges: LangGraphEdge[] = GRAPH_EDGE_DEFS.map(([from, to]) => {
    const key = `${from}->${to}`;
    const isActive =
      activeEdges.has(key) ||
      (activeNodeId !== null && (to === activeNodeId || from === activeNodeId) && visitedEdges.has(key));
    return {
      from,
      to,
      active: isActive,
      visited: visitedEdges.has(key),
      warn: to === "lookup_node" && nodes.lookup_node.superseded,
    };
  });

  return {
    nodes,
    edges,
    activeNodeId,
    turns,
    latestBranch,
    latestDecision,
    supersededMonths: Array.from(supersededMonthSet),
    confirmedReference,
  };
}

// ---------------------------------------------------------------------------
// Built-in Fallback Velora Finserve Knowledge & Guardrails (when API offline)
// ---------------------------------------------------------------------------

export interface GuardrailDescriptor {
  id: string;
  title: string;
  layer: string;
  mechanism: string;
  guarantee: string;
}

export interface KnowledgeTopic {
  topic: string;
  title: string;
  category?: string;
  summary?: string;
  business_rules?: string[];
  source_urls?: string[];
  guidance?: Record<string, string>;
}

export interface KnowledgeConflict {
  topic: string;
  summary: string;
  sources: string[];
  agent_rule: string;
}

export interface KnowledgeCatalog {
  version: string;
  captured_date?: string;
  entity: {
    legal_name: string;
    rbi_registration?: string;
    cin?: string;
    registered_office?: string;
    website?: string;
    grievance_officer?: {
      name?: string;
      email?: string;
      phone?: string;
      escalation_timeline?: string;
    };
    rbi_ombudsman_url?: string;
  };
  topics: Record<string, KnowledgeTopic>;
  conflicts: KnowledgeConflict[];
  sources: Array<{ title: string; url: string; category?: string; summary?: string }>;
  guardrails: GuardrailDescriptor[];
}

export const FALLBACK_GUARDRAILS: GuardrailDescriptor[] = [
  {
    id: "G1",
    title: "Credential Isolation",
    layer: "Backend Config & Env",
    mechanism: "Provider keys load exclusively server-side; Mistral keys never authorize Sarvam; blocked from Phoenix child env.",
    guarantee: "Zero API keys ever enter browser bundles, WebSocket frames, traces, or logs.",
  },
  {
    id: "G2",
    title: "OTP & PII Redaction",
    layer: "Inbound Policy & Event Bus",
    mechanism: "Regex + key-based scrubbing on every persisted event, trace attribute, JSONL record, and UI payload preview.",
    guarantee: "OTPs, PINs, PAN/Aadhaar, bearer tokens, and long digit sequences are replaced with [REDACTED].",
  },
  {
    id: "G3",
    title: "Verification Gate",
    layer: "Tool Execution Layer",
    mechanism: "EMI reconciliation and complaint tools enforce server-side verification state before reading or mutating borrower rows.",
    guarantee: "Unverified callers cannot inspect account amounts or trigger complaint writes.",
  },
  {
    id: "G4",
    title: "Stale Lookup Superseding",
    layer: "Orchestrator Async Barrier",
    mechanism: "Monotonic lookup_generation counters discard delayed responses from superseded months (e.g. June → May).",
    guarantee: "Out-of-order API results never overwrite the caller's corrected active month.",
  },
  {
    id: "G5",
    title: "Explicit Consent & Idempotency",
    layer: "Complaint API Boundary",
    mechanism: "Requires explicit affirmative consent prior to write; reconciles lost-ack retries using idempotency action keys.",
    guarantee: "Zero unauthorized or duplicate dispute complaints are created.",
  },
  {
    id: "G6",
    title: "Outbound Reply Policy Gate",
    layer: "Post-LLM Sanitizer",
    mechanism: "Enforces speakable plain text, blocks fabricated reference numbers on pending/failed tickets, and prohibits guaranteed refunds.",
    guarantee: "Confirmed demo references are spoken only when returned by a verified tool outcome.",
  },
  {
    id: "G7",
    title: "Loopback & Transient Audio",
    layer: "Transport & AudioWorklet",
    mechanism: "127.0.0.1 origin guard, single-session WebSocket lock (4409 on 2nd tab), zero disk/SQLite audio storage.",
    guarantee: "Raw microphone and TTS audio remain strictly transient in RAM.",
  },
];

export const FALLBACK_KNOWLEDGE_CATALOG: KnowledgeCatalog = {
  version: "fallback-local-v1",
  entity: {
    legal_name: "Velora Finserve (fictional)",
    website: "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md",
    grievance_officer: {
      email: "grievanceredressal@velorafinserve.example",
      escalation_timeline: "Escalation to RBI Ombudsman after 30 days if unresolved.",
    },
    rbi_ombudsman_url: "https://cms.rbi.org.in",
  },
  topics: {
    emi_reconciliation: {
      topic: "emi_reconciliation",
      title: "EMI Reconciliation & Unposted Debits",
      category: "repayment_and_disputes",
      business_rules: [
        "Verify borrower identity before revealing EMI status or filing reconciliation disputes.",
        "Advise against duplicate manual payment while an AutoPay/eNACH debit is pending reconciliation.",
        "Never guarantee a refund timeline until bank settlement confirms reversal.",
      ],
      source_urls: ["https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md"],
      guidance: {
        "en-IN": "Do not pay again while the earlier debit is under reconciliation. Refunds are subject to bank settlement verification.",
      },
    },
    grievance_escalation: {
      topic: "grievance_escalation",
      title: "Grievance Redressal & RBI Ombudsman",
      category: "compliance",
      business_rules: [
        "Level 1: Customer support ticket & Grievance Redressal Officer (grievanceredressal@velorafinserve.example).",
        "Level 2: RBI Integrated Ombudsman Scheme (cms.rbi.org.in) if unresolved or no reply within 30 days.",
        "15-day escalation-only reference applies to delayed complaint follow-ups.",
      ],
      source_urls: ["https://cms.rbi.org.in", "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md"],
    },
    charges_kfs: {
      topic: "charges_kfs",
      title: "Key Fact Statement (KFS) & Penal Charges",
      category: "digital_lending_rbi",
      business_rules: [
        "Refer borrowers to their loan-specific Key Fact Statement (KFS) for exact APR, bounce fees, and penal charges.",
        "Under RBI guidelines, penal charges are transparent non-capitalized charges rather than penal interest.",
      ],
      source_urls: ["https://www.rbi.org.in"],
    },
    digital_lending_rbi: {
      topic: "digital_lending_rbi",
      title: "RBI Digital Lending Directions & Data Privacy",
      category: "digital_lending_rbi",
      business_rules: [
        "Explicit purpose-limited consent for data access; cooling-off / look-up period as disclosed in KFS.",
        "All loan disbursements and repayments flow directly between borrower and regulated entity bank accounts.",
      ],
      source_urls: ["https://www.rbi.org.in"],
    },
  },
  conflicts: [
    {
      topic: "live_knowledge_loading",
      summary: "Displaying built-in fallback rules because GET /api/knowledge is offline or still loading.",
      sources: ["local-fallback"],
      agent_rule: "Reconnect backend to inspect the Velora Finserve demo rules and policy conflicts.",
    },
  ],
  sources: [
    { title: "Velora Finserve demo rules", url: "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md", category: "product" },
    { title: "RBI Integrated Ombudsman CMS Portal", url: "https://cms.rbi.org.in", category: "rbi" },
  ],
  guardrails: FALLBACK_GUARDRAILS,
};
