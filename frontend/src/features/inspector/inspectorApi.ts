/**
 * Read-only HTTP client for Ticket #5 observability history, waterfall, and Phoenix health APIs.
 */

import type {
  ObservabilityHealth,
  PersistedSessionSummary,
  SessionDetailResponse,
  TurnWaterfallResponse,
} from "../../contracts/protocol.ts";

function isObservabilityHealth(data: unknown): data is ObservabilityHealth {
  return (
    typeof data === "object" &&
    data !== null &&
    "pending_count" in data &&
    "exported_count" in data &&
    "phoenix_ui_url" in data
  );
}

export async function fetchObservabilityHealth(): Promise<ObservabilityHealth | null> {
  const res = await fetch("/api/observability/health", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Observability health check failed (${res.status})`);
  }
  const data: unknown = await res.json();
  return isObservabilityHealth(data) ? data : null;
}

export async function fetchPersistedSessions(limit = 50): Promise<PersistedSessionSummary[]> {
  const res = await fetch(`/api/observability/sessions?limit=${encodeURIComponent(String(limit))}`, {
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(`Failed to fetch sessions (${res.status})`);
  }
  const data: unknown = await res.json();
  if (
    typeof data === "object" &&
    data !== null &&
    "sessions" in data &&
    Array.isArray((data as { sessions: unknown }).sessions)
  ) {
    return (data as { sessions: PersistedSessionSummary[] }).sessions;
  }
  return [];
}

export async function fetchSessionDetail(sessionId: string): Promise<SessionDetailResponse | null> {
  const res = await fetch(`/api/observability/sessions/${encodeURIComponent(sessionId)}`, {
    cache: "no-store",
  });
  if (res.status === 404) {
    return null;
  }
  if (!res.ok) {
    throw new Error(`Failed to fetch session ${sessionId} (${res.status})`);
  }
  const data: unknown = await res.json();
  if (
    typeof data === "object" &&
    data !== null &&
    "session" in data &&
    "turns" in data &&
    Array.isArray((data as { turns: unknown }).turns) &&
    "events" in data &&
    Array.isArray((data as { events: unknown }).events)
  ) {
    return data as SessionDetailResponse;
  }
  return null;
}

export async function fetchTurnWaterfall(
  sessionId: string,
  turnId: string,
): Promise<TurnWaterfallResponse | null> {
  const res = await fetch(
    `/api/observability/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}`,
    { cache: "no-store" },
  );
  if (res.status === 404) {
    return null;
  }
  if (!res.ok) {
    throw new Error(`Failed to fetch waterfall for ${turnId} (${res.status})`);
  }
  const data: unknown = await res.json();
  if (
    typeof data === "object" &&
    data !== null &&
    "trace_id" in data &&
    "spans" in data &&
    Array.isArray((data as { spans: unknown }).spans)
  ) {
    return data as TurnWaterfallResponse;
  }
  return null;
}
