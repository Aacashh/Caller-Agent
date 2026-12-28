/**
 * Client-side fallback waterfall builder matching backend/app/observability/otlp_builder.py.
 * Also applies defense-in-depth display redaction so secrets/OTPs never render in the DOM.
 */

import type {
  CallEvent,
  EvidenceCounts,
  TurnSummary,
  TurnWaterfallResponse,
  WaterfallSpan,
} from "../../contracts/protocol.ts";

import catalog from "../../../../backend/app/voice_models.json";

const REDACTED = "[REDACTED]";
const SENSITIVE_KEY_RE =
  /(api[_-]?key|x-api-key|secret|token|password|passwd|authorization|cookie|otp|pin|passcode|cvv|pan|aadhaar|ssn|raw[_-]?audio|pcm|audio[_-]?bytes|audio[_-]?base64|audio[_-]?b64|wav[_-]?bytes|credential|bearer)/i;
const BEARER_RE = /\bBearer\s+[A-Za-z0-9\-._~+/]+=*/gi;
const BASIC_RE = /\bBasic\s+[A-Za-z0-9+/=]{8,}/gi;
const KEY_RE = /\b(?:sk|pk|srv|mstr|key|sarvam|mistral)[-_][A-Za-z0-9_-]{10,}\b/gi;
const INLINE_KV_RE =
  /(\b(?:sarvam[_-]?api[_-]?key|mistral[_-]?key|x-api-key|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|secret|password|passwd|authorization|otp|pin|passcode)\b(?:\s+code)?(?:\s+is)?[\s]*[:=][\s]*)([^\s,;\"'\]\}]+)/gi;
const OTP_TEXT_RE =
  /(\b(?:otp|pin|passcode|verification\s+code|one[- ]time\s+password)\b(?:\s+is|\s+was|\s+number|\s+code)?[\s:=-]+)\d{4,8}\b/gi;
const LONG_DIGITS_RE = /\b\d{10,16}\b/g;

export function sanitizeDisplayText(value: string): string {
  return value
    .replace(BEARER_RE, `Bearer ${REDACTED}`)
    .replace(BASIC_RE, `Basic ${REDACTED}`)
    .replace(INLINE_KV_RE, `$1${REDACTED}`)
    .replace(OTP_TEXT_RE, `$1${REDACTED}`)
    .replace(KEY_RE, (id) => Object.hasOwn(catalog.models, id) || Object.hasOwn(catalog.pipelines, id) ? id : REDACTED)
    .replace(LONG_DIGITS_RE, REDACTED);
}

export function sanitizeDisplayValue(value: unknown): unknown {
  if (typeof value === "string") {
    return sanitizeDisplayText(value);
  }
  if (Array.isArray(value)) {
    return value.map((item) => sanitizeDisplayValue(item));
  }
  if (typeof value === "object" && value !== null) {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = SENSITIVE_KEY_RE.test(k) ? REDACTED : sanitizeDisplayValue(v);
    }
    return out;
  }
  return value;
}

export function buildPhoenixTraceUrl(phoenixBaseUrl: string, traceId: string): string {
  const normalized = phoenixBaseUrl.replace(/\/+$/, "");
  return `${normalized}/redirects/traces/${encodeURIComponent(traceId)}`;
}

export function summarizeLiveTurns(
  sessionId: string,
  events: CallEvent[],
  phoenixBaseUrl: string,
): TurnSummary[] {
  const byTurn = new Map<string, CallEvent[]>();
  const order: string[] = [];
  for (const ev of events) {
    if (ev.session_id !== sessionId || !ev.turn_id) continue;
    let bucket = byTurn.get(ev.turn_id);
    if (!bucket) {
      bucket = [];
      byTurn.set(ev.turn_id, bucket);
      order.push(ev.turn_id);
    }
    bucket.push(ev);
  }

  return order.map((turnId) => {
    const wf = buildLocalWaterfall(sessionId, turnId, byTurn.get(turnId) ?? [], phoenixBaseUrl);
    const tEvents = byTurn.get(turnId) ?? [];
    let sttPreview: string | null = null;
    let replyPreview: string | null = null;
    for (const ev of tEvents) {
      if ((ev.type === "stt.final" || ev.type === "turn.input_text") && ev.payload.text) {
        sttPreview = sanitizeDisplayText(String(ev.payload.text));
      } else if (ev.type === "llm.reply_text" && ev.payload.text) {
        replyPreview = sanitizeDisplayText(String(ev.payload.text));
      }
    }
    return {
      turn_id: turnId,
      session_id: sessionId,
      trace_id: wf.trace_id,
      phoenix_trace_url: wf.phoenix_trace_url,
      export_status: "pending",
      export_attempts: 0,
      export_last_error: null,
      first_offset_ms: wf.first_offset_ms,
      last_offset_ms: wf.last_offset_ms,
      duration_ms: wf.total_duration_ms,
      first_rendered_offset_ms: wf.first_rendered_offset_ms,
      event_count: tEvents.length,
      evidence_counts: wf.evidence_counts,
      unavailable_reasons: wf.unavailable_reasons,
      stt_preview: sttPreview,
      reply_preview: replyPreview,
    };
  });
}

function labelForEvent(ev: CallEvent): string {
  const payload = ev.payload ?? {};
  if (ev.type === "stt.partial") return "STT partial";
  if (ev.type === "stt.partials_unavailable") return "STT partials unavailable";
  if (ev.type === "stt.final") {
    return ev.evidence_type === "unavailable" ? "STT final (unavailable)" : "STT final";
  }
  if (ev.type === "turn.audio_started") return "Inbound audio capture";
  if (ev.type === "turn.input_text") return "Caller text input";
  if (ev.type === "turntaking.config_updated") return "Turn-taking config updated";
  if (ev.type === "turntaking.decision") {
    return `Turn-taking: ${String(payload.decision ?? "evaluated")}`;
  }
  if (ev.type === "interruption.evaluated") {
    return `Interruption evaluated (${String(payload.decision ?? "evaluated")})`;
  }
  if (ev.type === "interruption.backchannel") return "Backchannel acknowledged (playback kept)";
  if (ev.type === "interruption.takeover") return "Takeover interruption (playback stopped)";
  if (ev.type === "tool.outcome") {
    const toolName = String(payload.tool_name ?? payload.name ?? "tool");
    const status = payload.status ? String(payload.status) : "";
    return status ? `Tool: ${toolName} (${status})` : `Tool: ${toolName}`;
  }
  if (ev.type === "llm.reply_text") {
    const provider = payload.provider ? String(payload.provider) : "";
    return provider ? `Dialogue reply (${provider})` : "Dialogue reply";
  }
  if (ev.type === "tts.requested") return "TTS request";
  if (ev.type === "tts.first_audio_received") return "TTS first audio received";
  if (ev.type === "tts.audio_started") return "TTS synthesis & stream";
  if (ev.type === "tts.audio_completed") return "TTS stream complete";
  if (ev.type === "playback.started") return "Playback (first rendered sample)";
  if (ev.type === "playback.progress") return "Playback progress";
  if (ev.type === "playback.completed") return "Playback complete";
  if (ev.type === "playback.cancelled") return "Playback cancelled";
  if (ev.type === "turn.started") return "Turn started";
  if (ev.type === "turn.ended") return "Caller turn ended";
  if (ev.type === "lookup.config_updated") return "Lookup config updated";
  if (ev.type === "lookup.started") {
    return `Lookup started (${String(payload.month ?? "?")} gen ${String(payload.lookup_generation ?? "?")})`;
  }
  if (ev.type === "lookup.update_sent") {
    return `Lookup 2s update (${String(payload.month ?? "?")})`;
  }
  if (ev.type === "lookup.update_suppressed") {
    return `Lookup update suppressed (${String(payload.reason ?? "unknown")})`;
  }
  if (ev.type === "lookup.superseded") {
    return `Lookup superseded (${String(payload.superseded_month ?? "?")} -> ${String(payload.new_month ?? "?")})`;
  }
  if (ev.type === "lookup.stale_result_discarded") {
    return `Stale lookup discarded (${String(payload.month ?? "?")})`;
  }
  if (ev.type === "lookup.completed") {
    return `Lookup completed (${String(payload.month ?? "?")})`;
  }
  return `${ev.source}: ${ev.type}`;
}

function openInferenceKindForEvent(ev: CallEvent): string {
  if (ev.type.startsWith("tool.")) return "TOOL";
  if (ev.source === "llm" || ev.type.startsWith("llm.")) return "LLM";
  return "CHAIN";
}

export function buildLocalWaterfall(
  sessionId: string,
  turnId: string,
  events: CallEvent[],
  phoenixBaseUrl: string,
): TurnWaterfallResponse {
  const ordered = [...events].sort((a, b) => a.sequence - b.sequence);
  const traceId = ordered.find((e) => e.trace_id)?.trace_id ?? `local_${sessionId}_${turnId}`;
  const evidenceCounts: EvidenceCounts = { observed: 0, inferred: 0, unavailable: 0 };

  if (ordered.length === 0) {
    return {
      session_id: sessionId,
      turn_id: turnId,
      trace_id: traceId,
      phoenix_trace_url: buildPhoenixTraceUrl(phoenixBaseUrl, traceId),
      export_status: "pending",
      export_attempts: 0,
      export_last_error: null,
      exported_at_iso: null,
      first_offset_ms: 0,
      last_offset_ms: 0,
      total_duration_ms: 0,
      first_rendered_offset_ms: null,
      evidence_counts: evidenceCounts,
      unavailable_reasons: ["no_events_for_turn"],
      spans: [],
    };
  }

  const firstByType = new Map<string, number>();
  const lastByType = new Map<string, number>();
  let firstRenderedOffset: number | null = null;
  for (const ev of ordered) {
    if (!firstByType.has(ev.type)) firstByType.set(ev.type, ev.monotonic_offset_ms);
    lastByType.set(ev.type, ev.monotonic_offset_ms);
    evidenceCounts[ev.evidence_type] += 1;
    if (ev.type === "playback.started" && firstRenderedOffset === null) {
      firstRenderedOffset = ev.monotonic_offset_ms;
    }
  }

  const partials = ordered.filter((e) => e.type === "stt.partial");
  const partialEnd = new Map<string, number>();
  partials.forEach((p, idx) => {
    const end =
      idx + 1 < partials.length
        ? partials[idx + 1].monotonic_offset_ms
        : (lastByType.get("stt.final") ?? lastByType.get("turn.ended") ?? p.monotonic_offset_ms);
    partialEnd.set(p.event_id, Math.max(p.monotonic_offset_ms, end));
  });

  const lookupTerminalByGen = new Map<string, number>();
  for (const ev of ordered) {
    if (ev.type === "lookup.completed" || ev.type === "lookup.stale_result_discarded") {
      const gen = ev.payload.lookup_generation;
      if (gen !== undefined && gen !== null) {
        const key = String(gen);
        lookupTerminalByGen.set(key, Math.max(lookupTerminalByGen.get(key) ?? ev.monotonic_offset_ms, ev.monotonic_offset_ms));
      }
    } else if (ev.type === "lookup.superseded") {
      const gen = ev.payload.superseded_generation;
      if (gen !== undefined && gen !== null) {
        const key = String(gen);
        lookupTerminalByGen.set(key, Math.max(lookupTerminalByGen.get(key) ?? ev.monotonic_offset_ms, ev.monotonic_offset_ms));
      }
    }
  }

  const spans: WaterfallSpan[] = [];
  let minOffset = ordered[0].monotonic_offset_ms;
  let maxOffset = ordered[0].monotonic_offset_ms;

  for (const ev of ordered) {
    let start = ev.monotonic_offset_ms;
    let end = ev.monotonic_offset_ms;
    if (ev.type === "turn.audio_started") {
      end = lastByType.get("turn.ended") ?? start;
    } else if (ev.type === "stt.partial") {
      end = partialEnd.get(ev.event_id) ?? start;
    } else if (ev.type === "stt.final") {
      start = firstByType.get("turn.audio_started") ?? firstByType.get("turn.started") ?? start;
    } else if (ev.type === "lookup.started") {
      const gen = ev.payload.lookup_generation;
      if (gen !== undefined && gen !== null) {
        end = lookupTerminalByGen.get(String(gen)) ?? start;
      }
    } else if (ev.type === "llm.reply_text") {
      start =
        lastByType.get("lookup.completed") ??
        lastByType.get("stt.final") ??
        lastByType.get("turn.input_text") ??
        lastByType.get("turn.ended") ??
        start;
    } else if (ev.type === "tts.requested") {
      end = firstByType.get("tts.first_audio_received") ?? firstByType.get("tts.audio_started") ?? start;
    } else if (ev.type === "tts.audio_started") {
      end = lastByType.get("tts.audio_completed") ?? lastByType.get("playback.cancelled") ?? start;
    } else if (ev.type === "playback.started") {
      end = lastByType.get("playback.completed") ?? lastByType.get("playback.cancelled") ?? start;
    }
    const lo = Math.min(start, end);
    const hi = Math.max(start, end);
    minOffset = Math.min(minOffset, lo);
    maxOffset = Math.max(maxOffset, hi);

    spans.push({
      span_id: ev.span_id ?? `local_span_${ev.event_id}`,
      parent_span_id: ev.parent_event_id ? `local_span_${ev.parent_event_id}` : `local_root_${turnId}`,
      trace_id: traceId,
      event_id: ev.event_id,
      parent_event_id: ev.parent_event_id,
      sequence: ev.sequence,
      source: ev.source,
      type: ev.type,
      label: labelForEvent(ev),
      openinference_kind: openInferenceKindForEvent(ev),
      otel_kind: 1,
      evidence_type: ev.evidence_type,
      start_ms: lo,
      end_ms: hi,
      duration_ms: Math.max(0, hi - lo),
      start_time_unix_ns: 0,
      end_time_unix_ns: 0,
      playback_generation: ev.playback_generation,
      language: ev.language,
      is_root: false,
      is_first_rendered_marker: ev.type === "playback.started",
      is_error: ev.type === "error",
      links: [],
      attributes: sanitizeDisplayValue({
        "caller_agent.event_id": ev.event_id,
        "caller_agent.parent_event_id": ev.parent_event_id,
        "caller_agent.source": ev.source,
        "caller_agent.event_type": ev.type,
        "caller_agent.evidence_type": ev.evidence_type,
        "caller_agent.payload": ev.payload,
      }) as Record<string, unknown>,
    });
  }

  const rootSpan: WaterfallSpan = {
    span_id: `local_root_${turnId}`,
    parent_span_id: null,
    trace_id: traceId,
    event_id: null,
    parent_event_id: null,
    sequence: ordered[0].sequence,
    source: "orchestrator",
    type: "turn.root",
    label: `Turn ${turnId}`,
    openinference_kind: "CHAIN",
    otel_kind: 2,
    evidence_type: "observed",
    start_ms: minOffset,
    end_ms: maxOffset,
    duration_ms: Math.max(0, maxOffset - minOffset),
    start_time_unix_ns: 0,
    end_time_unix_ns: 0,
    playback_generation: Math.max(...ordered.map((e) => e.playback_generation)),
    language: ordered.find((e) => e.language)?.language ?? null,
    is_root: true,
    is_first_rendered_marker: false,
    is_error: ordered.some((e) => e.type === "error"),
    links: [],
    attributes: {
      "session.id": sessionId,
      "caller_agent.turn_id": turnId,
      "caller_agent.event_count": ordered.length,
    },
  };

  const types = new Set(ordered.map((e) => e.type));
  const unavailableReasons: string[] = [];
  for (const ev of ordered) {
    if (ev.evidence_type === "unavailable") {
      const r = `${ev.type}_unavailable`;
      if (!unavailableReasons.includes(r)) unavailableReasons.push(r);
    }
  }
  if (!types.has("stt.final")) unavailableReasons.push("stt.final_missing");
  if (!types.has("llm.reply_text")) unavailableReasons.push("llm.reply_text_missing");
  if (!types.has("playback.started")) unavailableReasons.push("playback.started_missing");

  return {
    session_id: sessionId,
    turn_id: turnId,
    trace_id: traceId,
    phoenix_trace_url: buildPhoenixTraceUrl(phoenixBaseUrl, traceId),
    export_status: "pending",
    export_attempts: 0,
    export_last_error: null,
    exported_at_iso: null,
    first_offset_ms: minOffset,
    last_offset_ms: maxOffset,
    total_duration_ms: Math.max(0, maxOffset - minOffset),
    first_rendered_offset_ms: firstRenderedOffset,
    evidence_counts: evidenceCounts,
    unavailable_reasons: unavailableReasons,
    spans: [rootSpan, ...spans],
  };
}
