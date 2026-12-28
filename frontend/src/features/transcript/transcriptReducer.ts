/**
 * Pure transcript state reducer (Ticket #2).
 *
 * Guarantees:
 * - Exactly one transcript row per turn within the active session.
 * - Provisional (`stt.partial`) text settles into final (`stt.final`) text.
 * - Idempotent finalization: repeated `stt.final` or late `stt.partial` events are ignored.
 * - Cross-session isolation: events from closed or prior sessions cannot edit the next call.
 * - Returned Unicode scripts (Devanagari, Latin, mixed) are preserved verbatim.
 */

import type { CallEvent, EvidenceType } from "../../contracts/protocol.ts";

export type TranscriptRowStatus = "provisional" | "final" | "unavailable" | "error";

export interface TranscriptRow {
  sessionId: string;
  turnId: string;
  text: string | null;
  status: TranscriptRowStatus;
  isFinal: boolean;
  evidenceType: EvidenceType;
  provider: string;
  model: string | null;
  mode: string | null;
  language: string | null;
  script: string | null;
  fixture: boolean;
  fixtureId: string | null;
  fixtureCode: string | null;
  expectedMeaning: string | null;
  partialsAvailable: boolean | null;
  firstPartialMs: number | null;
  finalMs: number | null;
  billableAudioMs: number | null;
  billableDurationSource: string | null;
  commitCount: number;
  duplicatesIgnored: number;
  errorCode: string | null;
  errorMessage: string | null;
  lastSequence: number;
}

export interface SttErrorBanner {
  code: string;
  message: string;
  recoverable: boolean;
  sessionId: string | null;
}

export interface TranscriptState {
  activeSessionId: string | null;
  displaySessionId: string | null;
  closedSessionIds: string[];
  rows: TranscriptRow[];
  error: SttErrorBanner | null;
}

export const INITIAL_TRANSCRIPT_STATE: TranscriptState = {
  activeSessionId: null,
  displaySessionId: null,
  closedSessionIds: [],
  rows: [],
  error: null,
};

function readString(obj: Record<string, unknown> | undefined, key: string): string | null {
  const val = obj?.[key];
  return typeof val === "string" && val.length > 0 ? val : null;
}

function readNumber(obj: Record<string, unknown> | undefined, key: string): number | null {
  const val = obj?.[key];
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

function readBoolean(obj: Record<string, unknown> | undefined, key: string): boolean | null {
  const val = obj?.[key];
  return typeof val === "boolean" ? val : null;
}

function extractMeta(event: CallEvent): Record<string, unknown> | undefined {
  const meta = event.payload.metadata;
  return meta && typeof meta === "object" && !Array.isArray(meta)
    ? (meta as Record<string, unknown>)
    : undefined;
}

function createEmptyRow(sessionId: string, turnId: string, sequence: number): TranscriptRow {
  return {
    sessionId,
    turnId,
    text: null,
    status: "provisional",
    isFinal: false,
    evidenceType: "inferred",
    provider: "unknown",
    model: null,
    mode: null,
    language: null,
    script: null,
    fixture: false,
    fixtureId: null,
    fixtureCode: null,
    expectedMeaning: null,
    partialsAvailable: null,
    firstPartialMs: null,
    finalMs: null,
    billableAudioMs: null,
    billableDurationSource: null,
    commitCount: 0,
    duplicatesIgnored: 0,
    errorCode: null,
    errorMessage: null,
    lastSequence: sequence,
  };
}

export function applyTranscriptError(
  state: TranscriptState,
  error: SttErrorBanner,
): TranscriptState {
  return {
    ...state,
    error,
  };
}

export function clearTranscriptError(state: TranscriptState): TranscriptState {
  if (!state.error) return state;
  return { ...state, error: null };
}

export function applyCallEventToTranscript(
  state: TranscriptState,
  event: CallEvent,
): TranscriptState {
  if (event.type === "session.started") {
    const alreadyClosed = state.closedSessionIds.includes(event.session_id);
    if (alreadyClosed) {
      return state;
    }
    if (state.activeSessionId === event.session_id) {
      return state;
    }
    const closed =
      state.activeSessionId && !state.closedSessionIds.includes(state.activeSessionId)
        ? [...state.closedSessionIds, state.activeSessionId]
        : state.closedSessionIds;
    return {
      activeSessionId: event.session_id,
      displaySessionId: event.session_id,
      closedSessionIds: closed,
      rows: [],
      error: null,
    };
  }

  // Cross-session isolation: ignore events from closed or non-active sessions.
  if (state.closedSessionIds.includes(event.session_id)) {
    return state;
  }
  if (state.activeSessionId !== null && event.session_id !== state.activeSessionId) {
    return state;
  }

  if (event.type === "session.ended") {
    const closed = state.closedSessionIds.includes(event.session_id)
      ? state.closedSessionIds
      : [...state.closedSessionIds, event.session_id];
    return {
      ...state,
      activeSessionId: state.activeSessionId === event.session_id ? null : state.activeSessionId,
      closedSessionIds: closed,
    };
  }

  // If no session.started was seen before the first turn event (e.g., direct unit tests),
  // adopt this session ID strictly as active.
  const activeSessionId = state.activeSessionId ?? event.session_id;
  const displaySessionId = state.displaySessionId ?? event.session_id;
  const baseState =
    state.activeSessionId === activeSessionId
      ? state
      : { ...state, activeSessionId, displaySessionId };

  if (event.source !== "stt") {
    return baseState;
  }

  if (event.type === "error") {
    const code = readString(event.payload, "code") ?? "stt_error";
    const message =
      readString(event.payload, "message") ??
      "Speech recognition encountered a recoverable error.";
    const recoverable = readBoolean(event.payload, "recoverable") ?? true;
    const errorBanner: SttErrorBanner = {
      code,
      message,
      recoverable,
      sessionId: event.session_id,
    };
    if (!event.turn_id) {
      return { ...baseState, error: errorBanner };
    }
    const idx = baseState.rows.findIndex(
      (r) => r.sessionId === event.session_id && r.turnId === event.turn_id,
    );
    const existing = idx >= 0 ? baseState.rows[idx] : createEmptyRow(event.session_id, event.turn_id, event.sequence);
    const updated: TranscriptRow = {
      ...existing,
      status: existing.isFinal ? existing.status : "error",
      provider: readString(event.payload, "provider") ?? existing.provider,
      errorCode: code,
      errorMessage: message,
      lastSequence: Math.max(existing.lastSequence, event.sequence),
    };
    const rows =
      idx >= 0
        ? baseState.rows.map((r, i) => (i === idx ? updated : r))
        : [...baseState.rows, updated];
    return { ...baseState, rows, error: errorBanner };
  }

  if (!event.turn_id) {
    return baseState;
  }

  const idx = baseState.rows.findIndex(
    (r) => r.sessionId === event.session_id && r.turnId === event.turn_id,
  );
  const existing =
    idx >= 0 ? baseState.rows[idx] : createEmptyRow(event.session_id, event.turn_id, event.sequence);
  const meta = extractMeta(event);

  if (event.type === "stt.partials_unavailable") {
    if (existing.isFinal) {
      return baseState;
    }
    const updated: TranscriptRow = {
      ...existing,
      provider: readString(event.payload, "provider") ?? existing.provider,
      partialsAvailable: false,
      lastSequence: Math.max(existing.lastSequence, event.sequence),
    };
    const rows =
      idx >= 0
        ? baseState.rows.map((r, i) => (i === idx ? updated : r))
        : [...baseState.rows, updated];
    return { ...baseState, rows };
  }

  if (event.type === "stt.partial") {
    // Never overwrite a finalized turn with a late partial event.
    if (existing.isFinal) {
      const updated = { ...existing, duplicatesIgnored: existing.duplicatesIgnored + 1 };
      const rows = baseState.rows.map((r, i) => (i === idx ? updated : r));
      return { ...baseState, rows };
    }
    const text = typeof event.payload.text === "string" ? event.payload.text : existing.text;
    const firstPartial =
      existing.firstPartialMs ??
      readNumber(event.payload, "first_partial_ms") ??
      readNumber(meta, "first_partial_ms") ??
      event.monotonic_offset_ms;
    const updated: TranscriptRow = {
      ...existing,
      text,
      status: "provisional",
      isFinal: false,
      evidenceType: "inferred",
      provider: readString(event.payload, "provider") ?? existing.provider,
      model: readString(meta, "model") ?? existing.model,
      mode: readString(meta, "mode") ?? existing.mode,
      language: event.language ?? existing.language,
      script: readString(meta, "script") ?? existing.script,
      fixture: readBoolean(meta, "fixture") ?? existing.fixture,
      fixtureId: readString(meta, "fixture_id") ?? existing.fixtureId,
      partialsAvailable: readBoolean(event.payload, "partials_available") ?? true,
      firstPartialMs: firstPartial,
      lastSequence: Math.max(existing.lastSequence, event.sequence),
    };
    const rows =
      idx >= 0
        ? baseState.rows.map((r, i) => (i === idx ? updated : r))
        : [...baseState.rows, updated];
    return { ...baseState, rows };
  }

  if (event.type === "stt.final") {
    // Idempotent finalization: repeated stt.final yields exactly one committed turn.
    if (existing.isFinal) {
      const updated: TranscriptRow = {
        ...existing,
        duplicatesIgnored: existing.duplicatesIgnored + 1,
      };
      const rows = baseState.rows.map((r, i) => (i === idx ? updated : r));
      return { ...baseState, rows };
    }
    const text = typeof event.payload.text === "string" ? event.payload.text : null;
    const disconnected = readBoolean(meta, "disconnected") ?? false;
    const status: TranscriptRowStatus = disconnected
      ? "error"
      : text !== null
        ? "final"
        : "unavailable";
    const updated: TranscriptRow = {
      ...existing,
      text,
      status,
      isFinal: true,
      evidenceType: event.evidence_type,
      provider: readString(event.payload, "provider") ?? existing.provider,
      model: readString(meta, "model") ?? existing.model,
      mode: readString(meta, "mode") ?? existing.mode,
      language: event.language ?? existing.language,
      script: readString(meta, "script") ?? existing.script,
      fixture: readBoolean(meta, "fixture") ?? existing.fixture,
      fixtureId: readString(meta, "fixture_id") ?? existing.fixtureId,
      fixtureCode: readString(meta, "fixture_code") ?? existing.fixtureCode,
      expectedMeaning: readString(meta, "expected_meaning") ?? existing.expectedMeaning,
      partialsAvailable: readBoolean(event.payload, "partials_available") ?? existing.partialsAvailable,
      firstPartialMs:
        existing.firstPartialMs ??
        readNumber(event.payload, "first_partial_ms") ??
        readNumber(meta, "first_partial_ms"),
      finalMs:
        readNumber(event.payload, "final_ms") ??
        readNumber(meta, "final_ms") ??
        event.monotonic_offset_ms,
      billableAudioMs: readNumber(event.payload, "billable_audio_ms") ?? existing.billableAudioMs,
      billableDurationSource: readString(meta, "billable_duration_source") ?? existing.billableDurationSource,
      commitCount: 1,
      duplicatesIgnored: existing.duplicatesIgnored,
      errorCode: readString(meta, "error_code") ?? existing.errorCode,
      lastSequence: Math.max(existing.lastSequence, event.sequence),
    };
    const rows =
      idx >= 0
        ? baseState.rows.map((r, i) => (i === idx ? updated : r))
        : [...baseState.rows, updated];
    return { ...baseState, rows };
  }

  return baseState;
}
