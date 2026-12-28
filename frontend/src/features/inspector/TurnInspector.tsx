/**
 * Turn Inspector & Waterfall Timeline (Ticket #5 — A08, A09, R5).
 *
 * - Reads persisted calls & ordered turn waterfalls from local read-only SQLite APIs.
 * - Survives browser reload via URL query params + localStorage selection persistence.
 * - Supports pinning an earlier turn while live events continue (counting unseen events)
 *   and jumping back to live tracking with Jump to live.
 * - Displays overlapping intervals, first rendered sample marker, observed/inferred/unavailable
 *   badges, redacted span details, Phoenix export health, and a direct Phoenix trace link.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  CallEvent,
  ObservabilityHealth,
  PersistedSessionSummary,
  SessionDetailResponse,
  TurnSummary,
  TurnWaterfallResponse,
} from "../../contracts/protocol.ts";
import {
  buildLocalWaterfall,
  buildPhoenixTraceUrl,
  sanitizeDisplayText,
  sanitizeDisplayValue,
  summarizeLiveTurns,
} from "./buildLocalWaterfall.ts";
import {
  fetchObservabilityHealth,
  fetchPersistedSessions,
  fetchSessionDetail,
  fetchTurnWaterfall,
} from "./inspectorApi.ts";
import "./inspector.css";

const STORAGE_KEY = "caller_agent.inspector_selection";
const DEFAULT_PHOENIX_UI_URL = "http://127.0.0.1:6006";

interface StoredSelection {
  sessionId: string | null;
  turnId: string | null;
  pinned: boolean;
}

function readPersistedSelection(): StoredSelection {
  try {
    const params = new URLSearchParams(window.location.search);
    const qsSession = params.get("inspectorSession");
    const qsTurn = params.get("inspectorTurn");
    const qsPinned = params.get("inspectorPinned");
    if (qsSession) {
      return {
        sessionId: qsSession,
        turnId: qsTurn,
        pinned: qsPinned === "1",
      };
    }
  } catch {
    // Ignore URL parsing errors in non-browser test environments.
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return { sessionId: null, turnId: null, pinned: false };
    const parsed = JSON.parse(raw) as Partial<StoredSelection>;
    return {
      sessionId: typeof parsed.sessionId === "string" ? parsed.sessionId : null,
      turnId: typeof parsed.turnId === "string" ? parsed.turnId : null,
      pinned: Boolean(parsed.pinned),
    };
  } catch {
    return { sessionId: null, turnId: null, pinned: false };
  }
}

function writePersistedSelection(selection: StoredSelection): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(selection));
  } catch {
    // Ignore storage quota/privacy mode failures.
  }
  try {
    const url = new URL(window.location.href);
    if (selection.sessionId) {
      url.searchParams.set("inspectorSession", selection.sessionId);
    } else {
      url.searchParams.delete("inspectorSession");
    }
    if (selection.turnId) {
      url.searchParams.set("inspectorTurn", selection.turnId);
    } else {
      url.searchParams.delete("inspectorTurn");
    }
    if (selection.pinned) {
      url.searchParams.set("inspectorPinned", "1");
    } else {
      url.searchParams.delete("inspectorPinned");
    }
    window.history.replaceState(null, "", url.toString());
  } catch {
    // Ignore history API restrictions.
  }
}

function getLatestLiveTarget(liveEvents: CallEvent[], liveSessionId: string | null): {
  sessionId: string | null;
  turnId: string | null;
} {
  if (liveEvents.length === 0) {
    return { sessionId: liveSessionId, turnId: null };
  }
  const latestEvent = liveEvents[liveEvents.length - 1];
  const sessionId = liveSessionId ?? latestEvent.session_id;
  for (let i = liveEvents.length - 1; i >= 0; i -= 1) {
    if (liveEvents[i].session_id === sessionId && liveEvents[i].turn_id) {
      return { sessionId, turnId: liveEvents[i].turn_id };
    }
  }
  return { sessionId, turnId: null };
}

function shortId(id: string, keep = 10): string {
  if (id.length <= keep + 4) return id;
  return `${id.slice(0, keep)}…${id.slice(-4)}`;
}

interface TurnInspectorProps {
  liveEvents: CallEvent[];
  liveSessionId: string | null;
  isCallLive: boolean;
}

export function TurnInspector({ liveEvents, liveSessionId, isCallLive }: TurnInspectorProps) {
  const initialRef = useRef<StoredSelection | null>(null);
  if (initialRef.current === null) {
    initialRef.current = readPersistedSelection();
  }

  const [health, setHealth] = useState<ObservabilityHealth | null>(null);
  const [sessions, setSessions] = useState<PersistedSessionSummary[]>([]);
  const [sessionDetail, setSessionDetail] = useState<SessionDetailResponse | null>(null);
  const [serverWaterfall, setServerWaterfall] = useState<TurnWaterfallResponse | null>(null);
  const [apiError, setApiError] = useState<string | null>(null);

  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(
    initialRef.current.sessionId,
  );
  const [selectedTurnId, setSelectedTurnId] = useState<string | null>(initialRef.current.turnId);
  const [isPinned, setIsPinned] = useState<boolean>(initialRef.current.pinned);
  const [expandedSpanId, setExpandedSpanId] = useState<string | null>(null);

  // Track seen live event IDs at the moment of pinning so arriving events increment unseen count.
  const pinnedBaselineRef = useRef<Set<string>>(
    initialRef.current.pinned
      ? new Set(liveEvents.map((e) => `${e.session_id}:${e.event_id}`))
      : new Set(),
  );
  const [unseenLiveCount, setUnseenLiveCount] = useState<number>(0);

  const phoenixUiUrl = health?.phoenix_ui_url ?? DEFAULT_PHOENIX_UI_URL;

  const refreshHealthAndSessions = useCallback(async () => {
    try {
      const [h, s] = await Promise.all([fetchObservabilityHealth(), fetchPersistedSessions(50)]);
      setHealth(h);
      setSessions(s);
      setApiError(null);
    } catch (err) {
      setApiError(err instanceof Error ? sanitizeDisplayText(err.message) : "History API offline");
    }
  }, []);

  useEffect(() => {
    void refreshHealthAndSessions();
    const timer = window.setInterval(() => {
      void refreshHealthAndSessions();
    }, 4000);
    return () => window.clearInterval(timer);
  }, [refreshHealthAndSessions]);

  // Persist selection across browser reloads.
  useEffect(() => {
    if (selectedSessionId || isPinned) {
      writePersistedSelection({
        sessionId: selectedSessionId,
        turnId: selectedTurnId,
        pinned: isPinned,
      });
    }
  }, [selectedSessionId, selectedTurnId, isPinned]);

  // Track unseen live events while pinned; auto-follow only when NOT pinned.
  useEffect(() => {
    if (isPinned) {
      let unseen = 0;
      for (const ev of liveEvents) {
        if (!pinnedBaselineRef.current.has(`${ev.session_id}:${ev.event_id}`)) {
          unseen += 1;
        }
      }
      setUnseenLiveCount(unseen);
      return;
    }

    setUnseenLiveCount(0);
    const latest = getLatestLiveTarget(liveEvents, liveSessionId);
    if (latest.sessionId) {
      setSelectedSessionId(latest.sessionId);
      if (latest.turnId) {
        setSelectedTurnId(latest.turnId);
      }
    } else if (!selectedSessionId && sessions.length > 0) {
      setSelectedSessionId(sessions[0].session_id);
    }
  }, [isPinned, liveEvents, liveSessionId, selectedSessionId, sessions]);

  // Fetch persisted session detail (ordered events + turns + trace IDs) whenever selectedSessionId changes.
  useEffect(() => {
    if (!selectedSessionId) {
      setSessionDetail(null);
      return;
    }
    let cancelled = false;
    void fetchSessionDetail(selectedSessionId)
      .then((detail) => {
        if (cancelled) return;
        setSessionDetail(detail);
        if (!selectedTurnId && detail && detail.turns.length > 0) {
          setSelectedTurnId(
            isPinned
              ? detail.turns[0].turn_id
              : detail.turns[detail.turns.length - 1].turn_id,
          );
        } else if (
          detail &&
          selectedTurnId &&
          !detail.turns.some((t) => t.turn_id === selectedTurnId) &&
          !liveEvents.some((e) => e.session_id === selectedSessionId && e.turn_id === selectedTurnId)
        ) {
          setSelectedTurnId(detail.turns[0]?.turn_id ?? null);
        }
      })
      .catch(() => {
        if (!cancelled) setSessionDetail(null);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedSessionId, liveEvents.length, isPinned, selectedTurnId]);

  // Fetch exact server waterfall for the selected persisted turn.
  useEffect(() => {
    if (!selectedSessionId || !selectedTurnId) {
      setServerWaterfall(null);
      return;
    }
    let cancelled = false;
    void fetchTurnWaterfall(selectedSessionId, selectedTurnId)
      .then((wf) => {
        if (!cancelled) setServerWaterfall(wf);
      })
      .catch(() => {
        if (!cancelled) setServerWaterfall(null);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedSessionId, selectedTurnId, liveEvents.length]);

  const combinedSessions = useMemo(() => {
    const map = new Map<string, PersistedSessionSummary>();
    for (const s of sessions) {
      map.set(s.session_id, s);
    }
    if (liveSessionId && !map.has(liveSessionId)) {
      map.set(liveSessionId, {
        session_id: liveSessionId,
        mode: "live",
        fixture_id: null,
        started_at_iso: liveEvents[0]?.wall_time_iso ?? new Date().toISOString(),
        ended_at_iso: null,
        duration_ms: liveEvents[liveEvents.length - 1]?.monotonic_offset_ms ?? 0,
        event_count: liveEvents.filter((e) => e.session_id === liveSessionId).length,
        turn_count: new Set(
          liveEvents.filter((e) => e.session_id === liveSessionId && e.turn_id).map((e) => e.turn_id),
        ).size,
        last_sequence: liveEvents[liveEvents.length - 1]?.sequence ?? 0,
        audio_transient: true,
        status: isCallLive ? "active" : "ended",
        phoenix_session_url: `${phoenixUiUrl}/redirects/sessions/${encodeURIComponent(liveSessionId)}`,
      });
    }
    return Array.from(map.values());
  }, [sessions, liveSessionId, liveEvents, isCallLive, phoenixUiUrl]);

  const activeTurns: TurnSummary[] = useMemo(() => {
    if (!selectedSessionId) return [];
    const serverTurns =
      sessionDetail && sessionDetail.session.session_id === selectedSessionId
        ? sessionDetail.turns
        : [];
    const liveTurns = summarizeLiveTurns(selectedSessionId, liveEvents, phoenixUiUrl);
    if (serverTurns.length === 0) return liveTurns;
    const byId = new Map<string, TurnSummary>();
    for (const t of serverTurns) byId.set(t.turn_id, t);
    for (const lt of liveTurns) {
      const existing = byId.get(lt.turn_id);
      if (!existing || lt.event_count > existing.event_count) {
        byId.set(lt.turn_id, {
          ...lt,
          trace_id: existing?.trace_id ?? lt.trace_id,
          phoenix_trace_url: existing?.phoenix_trace_url ?? lt.phoenix_trace_url,
          export_status: existing?.export_status ?? lt.export_status,
        });
      }
    }
    return Array.from(byId.values());
  }, [selectedSessionId, sessionDetail, liveEvents, phoenixUiUrl]);

  const activeWaterfall: TurnWaterfallResponse | null = useMemo(() => {
    if (!selectedSessionId || !selectedTurnId) return null;
    const liveTurnEvents = liveEvents.filter(
      (e) => e.session_id === selectedSessionId && e.turn_id === selectedTurnId,
    );
    if (
      serverWaterfall &&
      serverWaterfall.session_id === selectedSessionId &&
      serverWaterfall.turn_id === selectedTurnId
    ) {
      return serverWaterfall;
    }
    if (liveTurnEvents.length > 0) {
      return buildLocalWaterfall(selectedSessionId, selectedTurnId, liveTurnEvents, phoenixUiUrl);
    }
    if (sessionDetail && sessionDetail.session.session_id === selectedSessionId) {
      const persistedTurnEvents = sessionDetail.events.filter((e) => e.turn_id === selectedTurnId);
      if (persistedTurnEvents.length > 0) {
        return buildLocalWaterfall(selectedSessionId, selectedTurnId, persistedTurnEvents, phoenixUiUrl);
      }
    }
    return null;
  }, [selectedSessionId, selectedTurnId, serverWaterfall, liveEvents, sessionDetail, phoenixUiUrl]);

  const pinCurrentSelection = useCallback(() => {
    pinnedBaselineRef.current = new Set(liveEvents.map((e) => `${e.session_id}:${e.event_id}`));
    setUnseenLiveCount(0);
    setIsPinned(true);
  }, [liveEvents]);

  const handleTogglePin = () => {
    if (isPinned) {
      setIsPinned(false);
      setUnseenLiveCount(0);
      pinnedBaselineRef.current = new Set();
    } else {
      pinCurrentSelection();
    }
  };

  const handleSelectSession = (nextSessionId: string) => {
    pinCurrentSelection();
    setSelectedSessionId(nextSessionId || null);
    setSelectedTurnId(null);
    setExpandedSpanId(null);
  };

  const handleSelectTurn = (nextTurnId: string) => {
    pinCurrentSelection();
    setSelectedTurnId(nextTurnId);
    setExpandedSpanId(null);
  };

  const handleJumpToLive = () => {
    setIsPinned(false);
    setUnseenLiveCount(0);
    pinnedBaselineRef.current = new Set();
    setExpandedSpanId(null);
    const latest = getLatestLiveTarget(liveEvents, liveSessionId);
    if (latest.sessionId) {
      setSelectedSessionId(latest.sessionId);
      setSelectedTurnId(latest.turnId);
    } else if (sessions.length > 0) {
      setSelectedSessionId(sessions[0].session_id);
      setSelectedTurnId(null);
    }
    void refreshHealthAndSessions();
  };

  const healthStatus = health?.status ?? "unavailable";
  const axisStart = activeWaterfall?.first_offset_ms ?? 0;
  const axisDuration = Math.max(activeWaterfall?.total_duration_ms ?? 0, 1);
  const firstRenderedPct =
    activeWaterfall && activeWaterfall.first_rendered_offset_ms !== null
      ? Math.max(
          0,
          Math.min(100, ((activeWaterfall.first_rendered_offset_ms - axisStart) / axisDuration) * 100),
        )
      : null;

  const traceLinkUrl = activeWaterfall
    ? activeWaterfall.phoenix_trace_url || buildPhoenixTraceUrl(phoenixUiUrl, activeWaterfall.trace_id)
    : null;

  return (
    <section className="card inspector-card" aria-label="Turn Inspector and Phoenix Trace">
      <div className="card-header">
        <div>
          <h2>Turn Inspector &amp; Phoenix Trace</h2>
          <p className="subtle">
            SQLite history, overlapping waterfall timing, turn pinning, and redacted Arize Phoenix export.
          </p>
        </div>
        <div className="inspector-header-actions">
          <span
            className={`pill phoenix-pill-${healthStatus}`}
            data-testid="phoenix-health-status"
          >
            Phoenix: {healthStatus.toUpperCase()}
          </span>
          <span className="pill" data-testid="phoenix-pending-count">
            Pending: {health?.pending_count ?? 0}
          </span>
          <a
            href={phoenixUiUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="trace-link"
          >
            Open Phoenix UI
          </a>
        </div>
      </div>

      <div className="inspector-health-bar" role="status">
        <div className="inspector-health-meta">
          <span>
            Exported: <strong>{health?.exported_count ?? 0}</strong>
          </span>
          <span>
            Failed: <strong>{health?.failed_count ?? 0}</strong>
          </span>
          <span>
            Collector: <strong>{health?.collector_reachable ? "Reachable" : "Offline (buffering locally)"}</strong>
          </span>
          {health && !health.phoenix_installed && (
            <span className="evidence-tag evidence-unavailable">
              arize-phoenix not installed offline
            </span>
          )}
        </div>
        {(health?.last_error || apiError) && (
          <span className="inline-err mono">
            {sanitizeDisplayText(apiError ?? health?.last_error ?? "")}
          </span>
        )}
      </div>

      <div className="inspector-controls">
        <div className="inspector-select-group">
          <label className="meta-label" htmlFor="inspector-session-select">
            Call Session
          </label>
          <select
            id="inspector-session-select"
            aria-label="Select persisted call session"
            className="filter-select"
            value={selectedSessionId ?? ""}
            onChange={(e) => handleSelectSession(e.target.value)}
          >
            {combinedSessions.length === 0 && <option value="">No persisted calls yet</option>}
            {combinedSessions.map((s) => (
              <option key={s.session_id} value={s.session_id}>
                {s.session_id} · {s.turn_count} turns · {s.event_count} events ({s.status})
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => void refreshHealthAndSessions()}
          >
            Refresh
          </button>
        </div>

        <div className="inspector-pin-group">
          <button
            type="button"
            className={`btn btn-secondary btn-sm ${isPinned ? "pin-active" : ""}`}
            onClick={handleTogglePin}
            aria-pressed={isPinned}
            data-testid="pin-turn-button"
          >
            {isPinned ? "Pinned" : "Pin Turn"}
          </button>
          {isPinned && unseenLiveCount > 0 && (
            <span className="unseen-badge" data-testid="unseen-live-count">
              {unseenLiveCount} new live {unseenLiveCount === 1 ? "event" : "events"}
            </span>
          )}
          <button
            type="button"
            className="btn btn-accent btn-sm"
            onClick={handleJumpToLive}
            data-testid="jump-to-live-button"
          >
            Jump to live
          </button>
        </div>
      </div>

      <div className="inspector-layout">
        <div className="turn-list" aria-label="Turns in selected call">
          {activeTurns.length === 0 ? (
            <div className="empty-state">
              No turns recorded for this call yet.
            </div>
          ) : (
            activeTurns.map((turn) => {
              const selected = turn.turn_id === selectedTurnId;
              return (
                <button
                  key={turn.turn_id}
                  type="button"
                  className={`turn-item ${selected ? "turn-item-selected" : ""}`}
                  onClick={() => handleSelectTurn(turn.turn_id)}
                  data-testid={`turn-item-${turn.turn_id}`}
                >
                  <div className="turn-item-top">
                    <span className="mono">{turn.turn_id}</span>
                    <span className={`export-badge export-${turn.export_status}`}>
                      {turn.export_status}
                    </span>
                  </div>
                  <div className="turn-item-meta">
                    <span>{turn.duration_ms.toFixed(1)} ms</span>
                    <span>{turn.event_count} events</span>
                    <span>
                      1st:{" "}
                      {turn.first_rendered_offset_ms !== null
                        ? `${turn.first_rendered_offset_ms.toFixed(1)} ms`
                        : "unavailable"}
                    </span>
                  </div>
                  <div className="turn-item-meta">
                    <span className="evidence-tag evidence-observed">
                      obs {turn.evidence_counts.observed}
                    </span>
                    <span className="evidence-tag evidence-inferred">
                      inf {turn.evidence_counts.inferred}
                    </span>
                    {turn.evidence_counts.unavailable > 0 && (
                      <span className="evidence-tag evidence-unavailable">
                        unavail {turn.evidence_counts.unavailable}
                      </span>
                    )}
                  </div>
                  {turn.stt_preview && (
                    <p className="turn-item-preview">{sanitizeDisplayText(turn.stt_preview)}</p>
                  )}
                </button>
              );
            })
          )}
        </div>

        <div className="waterfall-panel" data-testid="turn-waterfall-panel">
          {!activeWaterfall ? (
            <div className="empty-state">
              Select a turn to inspect its overlapping waterfall, evidence labels, and redacted Phoenix trace.
            </div>
          ) : (
            <>
              <div className="waterfall-summary">
                <div>
                  <strong className="mono" data-testid="selected-turn-id">
                    {activeWaterfall.turn_id}
                  </strong>
                  <p className="inspector-note">
                    Session: <span className="mono">{activeWaterfall.session_id}</span> · Trace:{" "}
                    <span className="mono" data-testid="selected-trace-id">
                      {activeWaterfall.trace_id}
                    </span>
                  </p>
                </div>
                <div className="inspector-header-actions">
                  <span
                    className={`first-rendered-badge ${
                      activeWaterfall.first_rendered_offset_ms === null ? "first-rendered-missing" : ""
                    }`}
                    data-testid="waterfall-first-rendered"
                  >
                    {activeWaterfall.first_rendered_offset_ms !== null
                      ? `First rendered: ${activeWaterfall.first_rendered_offset_ms.toFixed(1)} ms`
                      : "First rendered: unavailable"}
                  </span>
                  <span className={`export-badge export-${activeWaterfall.export_status}`}>
                    {activeWaterfall.export_status}
                  </span>
                  {traceLinkUrl && (
                    <a
                      href={traceLinkUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="trace-link"
                      data-testid="phoenix-trace-link"
                      title={activeWaterfall.trace_id}
                    >
                      Open Phoenix Trace ({shortId(activeWaterfall.trace_id, 8)})
                    </a>
                  )}
                </div>
              </div>

              {activeWaterfall.unavailable_reasons.length > 0 && (
                <div className="unavailable-callout" role="note" data-testid="unavailable-data-banner">
                  <strong>Unavailable evidence:</strong>{" "}
                  {activeWaterfall.unavailable_reasons.join(", ")}
                </div>
              )}

              <div className="waterfall-axis">
                <span>Span / Evidence</span>
                <div className="waterfall-axis-scale">
                  <span>{axisStart.toFixed(0)} ms</span>
                  <span>{(axisStart + axisDuration / 2).toFixed(0)} ms</span>
                  <span>{(axisStart + axisDuration).toFixed(0)} ms</span>
                </div>
                <span style={{ textAlign: "right" }}>Duration</span>
              </div>

              <div className="waterfall-rows" data-testid="waterfall-rows">
                {activeWaterfall.spans.map((span) => {
                  const leftPct = Math.max(0, Math.min(100, ((span.start_ms - axisStart) / axisDuration) * 100));
                  const rawWidthPct = ((span.end_ms - span.start_ms) / axisDuration) * 100;
                  const widthPct = Math.max(1.5, Math.min(100 - leftPct, rawWidthPct));
                  const expanded = expandedSpanId === span.span_id;
                  const barClass = span.is_error
                    ? "bar-error"
                    : span.evidence_type === "unavailable"
                      ? "bar-unavailable"
                      : `bar-${span.source}`;

                  return (
                    <div key={span.span_id}>
                      <button
                        type="button"
                        className={`waterfall-row-btn ${expanded ? "waterfall-row-selected" : ""}`}
                        onClick={() => setExpandedSpanId(expanded ? null : span.span_id)}
                        data-testid={`waterfall-span-${span.type}`}
                      >
                        <div className="waterfall-row-grid">
                          <div className="waterfall-label-cell">
                            <span className="waterfall-label-title">
                              {span.is_root ? span.label : `↳ ${span.label}`}
                            </span>
                            <div className="waterfall-label-sub">
                              <span className={`evidence-tag evidence-${span.evidence_type}`}>
                                {span.evidence_type}
                              </span>
                              <span className="source-tag">{span.openinference_kind}</span>
                              {span.is_first_rendered_marker && (
                                <span className="evidence-tag evidence-observed">1st sample</span>
                              )}
                            </div>
                          </div>

                          <div className="waterfall-track">
                            {firstRenderedPct !== null && (
                              <div
                                className="first-rendered-line"
                                style={{ left: `${firstRenderedPct}%` }}
                                title={`First rendered sample at ${activeWaterfall.first_rendered_offset_ms?.toFixed(1)} ms`}
                              />
                            )}
                            <div
                              className={`waterfall-bar ${barClass}`}
                              style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                              title={`${span.label}: ${span.start_ms.toFixed(1)}–${span.end_ms.toFixed(1)} ms`}
                            />
                          </div>

                          <span className="waterfall-duration">
                            {span.duration_ms.toFixed(1)} ms
                          </span>
                        </div>
                      </button>

                      {expanded && (
                        <div className="span-detail" data-testid="span-detail-panel">
                          <div className="span-detail-meta">
                            <span>span_id: {span.span_id}</span>
                            <span>parent_span_id: {span.parent_span_id ?? "root"}</span>
                            <span>event_id: {span.event_id ?? "turn.root"}</span>
                            <span>
                              window: {span.start_ms.toFixed(1)} → {span.end_ms.toFixed(1)} ms
                            </span>
                          </div>
                          <pre className="payload-preview">
                            {JSON.stringify(sanitizeDisplayValue(span.attributes), null, 2)}
                          </pre>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
