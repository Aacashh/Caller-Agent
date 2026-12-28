/**
 * TypeScript contracts and pure reducer helpers for Ticket #8 mid-lookup correction UI.
 */

import type { CallEvent } from "../../contracts/protocol.ts";

export type LookupLifecycleStatus =
  | "pending"
  | "completed"
  | "superseded"
  | "discarded_stale";

export type ContextualUpdateStatus =
  | "pending"
  | "played"
  | "stopped"
  | "suppressed";

export interface LookupConfigSnapshot {
  lookup_delay_ms: number;
  slow_update_ms: number;
}

export interface LookupGenerationEntry {
  lookupGeneration: number;
  month: string;
  status: LookupLifecycleStatus;
  delayMs: number | null;
  slowUpdateMs: number | null;
  updateStatus: ContextualUpdateStatus;
  updateReason: string | null;
  updateText: string | null;
  updatePlaybackGeneration: number | null;
  supersededByGeneration: number | null;
  supersededByMonth: string | null;
  arrivalOrder: string | null;
  discardedBeforeDialogueState: boolean;
  lastSequence: number;
}

export interface LookupTimelineItem {
  eventId: string;
  sequence: number;
  type: string;
  offsetMs: number;
  label: string;
  detail: string;
  lookupGeneration: number | null;
  month: string | null;
  tone: "neutral" | "warn" | "ok" | "stale" | "cancelled";
}

export interface LiveLookupSummary {
  effectiveConfig: LookupConfigSnapshot | null;
  activeGeneration: number | null;
  activeMonth: string | null;
  supersededMonths: string[];
  confirmedDemoReference: string | null;
  lookups: LookupGenerationEntry[];
  timeline: LookupTimelineItem[];
}

function monthLabel(month: string | null): string {
  if (month === "2026-05") return "May 2026";
  if (month === "2026-06") return "June 2026";
  return month ?? "—";
}

export function deriveLookupSummary(events: CallEvent[]): LiveLookupSummary {
  let effectiveConfig: LookupConfigSnapshot | null = null;
  let activeGeneration: number | null = null;
  let activeMonth: string | null = null;
  const supersededMonthSet = new Set<string>();
  let confirmedDemoReference: string | null = null;
  const byGen = new Map<number, LookupGenerationEntry>();
  const pbGenToLookupGen = new Map<number, number>();
  const timeline: LookupTimelineItem[] = [];

  const ensureEntry = (gen: number, month: string, seq: number): LookupGenerationEntry => {
    const existing = byGen.get(gen);
    if (existing) {
      if (month && !existing.month) existing.month = month;
      existing.lastSequence = Math.max(existing.lastSequence, seq);
      return existing;
    }
    const created: LookupGenerationEntry = {
      lookupGeneration: gen,
      month,
      status: "pending",
      delayMs: null,
      slowUpdateMs: null,
      updateStatus: "pending",
      updateReason: null,
      updateText: null,
      updatePlaybackGeneration: null,
      supersededByGeneration: null,
      supersededByMonth: null,
      arrivalOrder: null,
      discardedBeforeDialogueState: false,
      lastSequence: seq,
    };
    byGen.set(gen, created);
    return created;
  };

  for (const ev of events) {
    const p = ev.payload ?? {};

    if (ev.type === "session.started" || ev.type === "lookup.config_updated") {
      const cfg = p.lookup as Partial<LookupConfigSnapshot> | undefined;
      if (cfg && typeof cfg === "object") {
        const delay =
          typeof cfg.lookup_delay_ms === "number" ? cfg.lookup_delay_ms : 0;
        const slow =
          typeof cfg.slow_update_ms === "number" ? cfg.slow_update_ms : 2000;
        effectiveConfig = { lookup_delay_ms: delay, slow_update_ms: slow };
      }
      if (ev.type === "session.started") {
        activeGeneration = null;
        activeMonth = null;
        supersededMonthSet.clear();
        confirmedDemoReference = null;
        byGen.clear();
        pbGenToLookupGen.clear();
        timeline.length = 0;
      }
      continue;
    }

    if (ev.type === "lookup.started") {
      const gen = typeof p.lookup_generation === "number" ? p.lookup_generation : null;
      const month = typeof p.month === "string" ? p.month : "";
      if (gen !== null) {
        const entry = ensureEntry(gen, month, ev.sequence);
        entry.status = "pending";
        entry.delayMs = typeof p.delay_ms === "number" ? p.delay_ms : null;
        entry.slowUpdateMs = typeof p.slow_update_ms === "number" ? p.slow_update_ms : null;
        activeGeneration = gen;
        activeMonth = month || activeMonth;
      }
      timeline.push({
        eventId: ev.event_id,
        sequence: ev.sequence,
        type: ev.type,
        offsetMs: ev.monotonic_offset_ms,
        label: `Lookup started · ${monthLabel(month || null)}`,
        detail: `gen ${gen ?? "?"} · delay ${String(p.delay_ms ?? "?")}ms · update @ ${String(p.slow_update_ms ?? "?")}ms`,
        lookupGeneration: gen,
        month: month || null,
        tone: "neutral",
      });
      continue;
    }

    if (ev.type === "lookup.update_sent") {
      const gen = typeof p.lookup_generation === "number" ? p.lookup_generation : null;
      const month = typeof p.month === "string" ? p.month : "";
      const pbGen =
        typeof p.playback_generation === "number"
          ? p.playback_generation
          : ev.playback_generation > 0
            ? ev.playback_generation
            : null;
      if (gen !== null) {
        const entry = ensureEntry(gen, month, ev.sequence);
        entry.updateStatus = "played";
        entry.updateText = typeof p.text === "string" ? p.text : null;
        entry.updatePlaybackGeneration = pbGen;
        if (pbGen !== null) {
          pbGenToLookupGen.set(pbGen, gen);
        }
      }
      timeline.push({
        eventId: ev.event_id,
        sequence: ev.sequence,
        type: ev.type,
        offsetMs: ev.monotonic_offset_ms,
        label: `2s contextual update played · ${monthLabel(month || null)}`,
        detail: typeof p.text === "string" ? p.text : `gen ${gen ?? "?"}`,
        lookupGeneration: gen,
        month: month || null,
        tone: "warn",
      });
      continue;
    }

    if (ev.type === "lookup.update_suppressed") {
      const gen = typeof p.lookup_generation === "number" ? p.lookup_generation : null;
      const month = typeof p.month === "string" ? p.month : "";
      const reason = typeof p.reason === "string" ? p.reason : "suppressed";
      if (gen !== null) {
        const entry = ensureEntry(gen, month, ev.sequence);
        entry.updateStatus = "suppressed";
        entry.updateReason = reason;
      }
      timeline.push({
        eventId: ev.event_id,
        sequence: ev.sequence,
        type: ev.type,
        offsetMs: ev.monotonic_offset_ms,
        label: `Update suppressed · ${monthLabel(month || null)}`,
        detail: `gen ${gen ?? "?"} · reason=${reason}`,
        lookupGeneration: gen,
        month: month || null,
        tone: "neutral",
      });
      continue;
    }

    if (ev.type === "playback.cancelled") {
      const pbGen =
        typeof p.cancelled_generation === "number"
          ? p.cancelled_generation
          : ev.playback_generation;
      const linkedLookupGen = pbGenToLookupGen.get(pbGen) ?? null;
      if (linkedLookupGen !== null) {
        const entry = byGen.get(linkedLookupGen);
        if (entry) {
          entry.updateStatus = "stopped";
          entry.updateReason = typeof p.reason === "string" ? p.reason : "cancelled";
          entry.lastSequence = Math.max(entry.lastSequence, ev.sequence);
        }
        timeline.push({
          eventId: ev.event_id,
          sequence: ev.sequence,
          type: ev.type,
          offsetMs: ev.monotonic_offset_ms,
          label: `Obsolete update stopped · ${monthLabel(entry?.month ?? null)}`,
          detail: `playback gen ${pbGen} cancelled (${String(p.reason ?? "interrupted")})`,
          lookupGeneration: linkedLookupGen,
          month: entry?.month ?? null,
          tone: "cancelled",
        });
      }
      continue;
    }

    if (ev.type === "lookup.superseded") {
      const oldGen =
        typeof p.superseded_generation === "number" ? p.superseded_generation : null;
      const oldMonth = typeof p.superseded_month === "string" ? p.superseded_month : "";
      const newGen = typeof p.new_generation === "number" ? p.new_generation : null;
      const newMonth = typeof p.new_month === "string" ? p.new_month : "";
      if (oldGen !== null) {
        const entry = ensureEntry(oldGen, oldMonth, ev.sequence);
        entry.status = "superseded";
        entry.supersededByGeneration = newGen;
        entry.supersededByMonth = newMonth || null;
      }
      if (oldMonth) supersededMonthSet.add(oldMonth);
      if (newGen !== null) activeGeneration = newGen;
      if (newMonth) activeMonth = newMonth;
      timeline.push({
        eventId: ev.event_id,
        sequence: ev.sequence,
        type: ev.type,
        offsetMs: ev.monotonic_offset_ms,
        label: `Superseded · ${monthLabel(oldMonth || null)} → ${monthLabel(newMonth || null)}`,
        detail: `gen ${oldGen ?? "?"} → gen ${newGen ?? "?"}`,
        lookupGeneration: oldGen,
        month: oldMonth || null,
        tone: "warn",
      });
      continue;
    }

    if (ev.type === "lookup.stale_result_discarded") {
      const gen = typeof p.lookup_generation === "number" ? p.lookup_generation : null;
      const month = typeof p.month === "string" ? p.month : "";
      const arrival = typeof p.arrival_order === "string" ? p.arrival_order : null;
      if (gen !== null) {
        const entry = ensureEntry(gen, month, ev.sequence);
        entry.status = "discarded_stale";
        entry.arrivalOrder = arrival;
        entry.discardedBeforeDialogueState = p.discarded_before_dialogue_state === true;
      }
      timeline.push({
        eventId: ev.event_id,
        sequence: ev.sequence,
        type: ev.type,
        offsetMs: ev.monotonic_offset_ms,
        label: `Stale result discarded · ${monthLabel(month || null)}`,
        detail: `gen ${gen ?? "?"} ignored (${arrival ?? "stale"}) before dialogue state`,
        lookupGeneration: gen,
        month: month || null,
        tone: "stale",
      });
      continue;
    }

    if (ev.type === "lookup.completed") {
      const gen = typeof p.lookup_generation === "number" ? p.lookup_generation : null;
      const month = typeof p.month === "string" ? p.month : "";
      if (gen !== null) {
        const entry = ensureEntry(gen, month, ev.sequence);
        entry.status = "completed";
      }
      if (month) activeMonth = month;
      timeline.push({
        eventId: ev.event_id,
        sequence: ev.sequence,
        type: ev.type,
        offsetMs: ev.monotonic_offset_ms,
        label: `Lookup completed · ${monthLabel(month || null)}`,
        detail: `gen ${gen ?? "?"} · elapsed ${String(p.elapsed_ms ?? "?")}ms`,
        lookupGeneration: gen,
        month: month || null,
        tone: "ok",
      });
      continue;
    }

    if (ev.type === "tool.outcome" || ev.type === "llm.reply_text") {
      const ref = p.confirmed_demo_reference;
      if (typeof ref === "string" && ref.length > 0) {
        confirmedDemoReference = ref;
        if (ev.type === "tool.outcome") {
          timeline.push({
            eventId: ev.event_id,
            sequence: ev.sequence,
            type: ev.type,
            offsetMs: ev.monotonic_offset_ms,
            label: `Complaint confirmed · ${ref}`,
            detail: `month=${monthLabel(typeof p.active_month === "string" ? p.active_month : activeMonth)}`,
            lookupGeneration: activeGeneration,
            month: typeof p.active_month === "string" ? p.active_month : activeMonth,
            tone: "ok",
          });
        }
      }
      if (ev.type === "llm.reply_text" && typeof p.active_month === "string" && activeMonth === null) {
        activeMonth = p.active_month;
      }
    }
  }

  return {
    effectiveConfig,
    activeGeneration,
    activeMonth,
    supersededMonths: Array.from(supersededMonthSet),
    confirmedDemoReference,
    lookups: Array.from(byGen.values()).sort(
      (a, b) => a.lookupGeneration - b.lookupGeneration,
    ),
    timeline,
  };
}
