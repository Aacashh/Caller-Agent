import { useCallback, useEffect, useState } from "react";
import type {
  CallEvent,
  SessionDetailResponse,
  TurnWaterfallResponse,
} from "../../contracts/protocol.ts";
import {
  fetchObservabilityHealth,
  fetchSessionDetail,
  fetchTurnWaterfall,
} from "../inspector/inspectorApi.ts";
import { buildLocalWaterfall } from "../inspector/buildLocalWaterfall.ts";
import { StudioIcon } from "./StudioIcon.tsx";
import {
  fetchExportPayload,
  fetchSessionsWithSummary,
  type EnrichedSessionSummary,
  type OverallUsageSummary,
} from "./studioApi.ts";
import {
  buildLangGraphState,
  downloadJson,
  formatDuration,
  formatMs,
  formatSpend,
} from "./studioUtils.ts";

export interface TraceHistoryTabProps {
  liveEvents: CallEvent[];
  liveSessionId: string | null;
}

const EMPTY_SUMMARY: OverallUsageSummary = {
  total_calls: 0,
  live_calls: 0,
  fixture_calls: 0,
  total_turns: 0,
  total_duration_ms: 0,
  total_stt_billable_ms: 0,
  total_llm_tokens: 0,
  total_tts_chars: 0,
  total_cost_inr: 0,
  total_cost_usd: 0,
  currency: "INR",
};

export function TraceHistoryTab({ liveEvents, liveSessionId }: TraceHistoryTabProps) {
  const [sessions, setSessions] = useState<EnrichedSessionSummary[]>([]);
  const [overall, setOverall] = useState<OverallUsageSummary>(EMPTY_SUMMARY);
  const [traceLogPath, setTraceLogPath] = useState("backend/data/call_traces.jsonl");
  const [phoenixBaseUrl, setPhoenixBaseUrl] = useState("http://127.0.0.1:6006");
  const [loading, setLoading] = useState(true);
  const [offlineNote, setOfflineNote] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [detail, setDetail] = useState<SessionDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [selectedTurnId, setSelectedTurnId] = useState<string | null>(null);
  const [waterfall, setWaterfall] = useState<TurnWaterfallResponse | null>(null);
  const [exportStatus, setExportStatus] = useState<string | null>(null);

  const loadSessions = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchSessionsWithSummary(50);
      setSessions(res.sessions);
      setOverall(res.overall_summary);
      setTraceLogPath(res.trace_log_path);
      setOfflineNote(null);
      setSelectedSessionId((previous) => (
        res.sessions.some((session) => session.session_id === previous)
          ? previous
          : res.sessions[0]?.session_id ?? null
      ));
    } catch {
      setOfflineNote("Couldn’t refresh saved sessions. You can export the available session list.");
    } finally {
      setLoading(false);
    }

    try {
      const health = await fetchObservabilityHealth();
      if (health?.phoenix_ui_url) {
        setPhoenixBaseUrl(health.phoenix_ui_url);
      }
    } catch {
      // Optional Phoenix health probe
    }
  }, []);

  useEffect(() => {
    void loadSessions();
  }, [loadSessions]);

  useEffect(() => {
    if (!selectedSessionId) {
      setDetail(null);
      setSelectedTurnId(null);
      setWaterfall(null);
      return;
    }
    let cancelled = false;
    setDetailLoading(true);
    setDetail(null);
    setSelectedTurnId(null);
    setWaterfall(null);
    void fetchSessionDetail(selectedSessionId)
      .then((res) => {
        if (cancelled) return;
        setDetail(res);
        if (res && res.turns.length > 0) {
          setSelectedTurnId(res.turns[0].turn_id);
        } else {
          setSelectedTurnId(null);
          setWaterfall(null);
        }
      })
      .catch(() => {
        if (!cancelled) setDetail(null);
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedSessionId]);

  useEffect(() => {
    if (!selectedSessionId || !selectedTurnId) {
      setWaterfall(null);
      return;
    }
    let cancelled = false;
    setWaterfall(null);
    void fetchTurnWaterfall(selectedSessionId, selectedTurnId)
      .then((wf) => {
        if (cancelled) return;
        if (wf) {
          setWaterfall(wf);
        } else if (detail) {
          const turnEvents = detail.events.filter((e) => e.turn_id === selectedTurnId);
          setWaterfall(buildLocalWaterfall(selectedSessionId, selectedTurnId, turnEvents, phoenixBaseUrl));
        }
      })
      .catch(() => {
        if (cancelled || !detail) return;
        const turnEvents = detail.events.filter((e) => e.turn_id === selectedTurnId);
        setWaterfall(buildLocalWaterfall(selectedSessionId, selectedTurnId, turnEvents, phoenixBaseUrl));
      });
    return () => {
      cancelled = true;
    };
  }, [selectedSessionId, selectedTurnId, detail, phoenixBaseUrl]);

  const handleExportAll = async () => {
    setExportStatus("Exporting…");
    try {
      const payload = await fetchExportPayload();
      downloadJson(`velora-caller-agent-traces-${new Date().toISOString().slice(0, 10)}.json`, payload);
      setExportStatus("Exported all traces JSON");
    } catch {
      downloadJson("velora-caller-agent-live-fallback.json", {
        exported_at_iso: new Date().toISOString(),
        scope: "live_fallback",
        overall_summary: overall,
        sessions,
        live_session_id: liveSessionId,
        live_event_count: liveEvents.length,
      });
      setExportStatus("Exported fallback JSON (backend export offline)");
    }
    window.setTimeout(() => setExportStatus(null), 3500);
  };

  const handleExportSession = async (sessionId: string) => {
    try {
      const payload = await fetchExportPayload(sessionId);
      downloadJson(`trace-${sessionId}.json`, payload);
    } catch {
      if (detail && detail.session.session_id === sessionId) {
        downloadJson(`trace-${sessionId}.json`, detail);
      }
    }
  };

  const selectedGraph = detail
    ? buildLangGraphState(detail.events, null, false, "idle", detail.session.mode === "live")
    : null;

  const totalDuration = waterfall?.total_duration_ms || 1;

  return (
    <div className="history-tab-wrap" data-testid="trace-history-tab">
      <header className="studio-page-heading">
        <h1>Trace <em>history</em></h1>
        <p>Review saved calls, turn timing and provider usage.</p>
      </header>
      <section className="studio-card summary-strip-card">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Call summary</h2>
            <p className="panel-subtitle">Local archive · <code className="inline-code">{traceLogPath}</code></p>
          </div>
          <div className="summary-actions">
            {exportStatus && <span className="muted-text" role="status">{exportStatus}</span>}
            <button
              type="button"
              className="studio-btn studio-btn-ghost studio-btn-sm"
              onClick={() => void loadSessions()}
            >
              <StudioIcon name="refresh" size={15} />Refresh
            </button>
            <button
              type="button"
              className="studio-btn studio-btn-accent studio-btn-sm"
              onClick={() => void handleExportAll()}
            >
              <StudioIcon name="download" size={16} />Export All Traces (JSON)
            </button>
          </div>
        </div>

        <div className="kpi-grid">
          <div className="kpi-card">
            <span className="kpi-label">Total Calls</span>
            <strong className="kpi-value">{overall.total_calls}</strong>
            <span className="kpi-sub">
              {overall.live_calls} live · {overall.fixture_calls} fixture
            </span>
          </div>
          <div className="kpi-card">
            <span className="kpi-label">Total Turns</span>
            <strong className="kpi-value">{overall.total_turns}</strong>
          </div>
          <div className="kpi-card">
            <span className="kpi-label">Total Call Time</span>
            <strong className="kpi-value">{formatDuration(overall.total_duration_ms)}</strong>
            <span className="kpi-sub">STT billable {formatMs(overall.total_stt_billable_ms)}</span>
          </div>
          <div className="kpi-card kpi-highlight">
            <span className="kpi-label">Estimated spend</span>
            <strong className="kpi-value">{formatSpend(overall.total_cost_inr, overall.total_cost_usd)}</strong>
            <span className="kpi-sub">
              {overall.total_llm_tokens.toLocaleString()} tokens · {overall.total_tts_chars.toLocaleString()} characters
            </span>
          </div>
        </div>

        {offlineNote && <p className="subtle-warn">{offlineNote}</p>}
      </section>

      <div className="history-split-grid">
        <section className="studio-card sessions-list-card">
          <div className="panel-header-row">
            <h3 className="panel-title-sm">Saved Sessions</h3>
            <span className="mono muted-text">{sessions.length}</span>
          </div>

          {loading ? (
            <div className="empty-placeholder">Loading sessions…</div>
          ) : sessions.length === 0 ? (
            <div className="empty-placeholder">
              Complete a call to see its trace here.
            </div>
          ) : (
            <div className="session-list">
              {sessions.map((s) => {
                const isSelected = selectedSessionId === s.session_id;
                const costInr = s.usage_summary?.cost_inr?.total ?? 0;
                const costUsd = s.usage_summary?.cost_usd?.total ?? 0;
                const playbackLatency = s.usage_summary?.latency_ms?.playback;
                const runKind = s.run_kind ?? s.usage_summary?.run_kind ?? s.mode ?? "local";
                const isLiveKind = runKind === "live";
                return (
                  <article key={s.session_id} className={`session-item ${isSelected ? "is-selected" : ""}`}>
                    <button type="button" className="session-item-select" aria-pressed={isSelected} onClick={() => setSelectedSessionId(s.session_id)}>
                      <span className="session-item-top">
                        <code className="session-id-code">{s.session_id}</code>
                        <span className={`pill-badge ${isLiveKind ? "badge-ok" : "badge-cyan"}`}>
                          {runKind}
                        </span>
                      </span>
                      <span className="session-item-meta">{new Date(s.started_at_iso).toLocaleString()}</span>
                      <span className="session-item-stats">
                        <span>{formatDuration(s.duration_ms)}</span>
                        <span>{s.turn_count} turns</span>
                        <strong className="cost-inline">{s.usage_summary?.usage_incomplete ? "Partial · " : ""}{formatSpend(costInr, costUsd)}</strong>
                      </span>
                      {playbackLatency != null && <span className="session-item-meta">Avg. first audio {formatMs(playbackLatency)}</span>}
                    </button>
                    <div className="session-item-actions">
                      <button
                        type="button"
                        className="studio-link-btn"
                        onClick={() => void handleExportSession(s.session_id)}
                      >
                        Export JSON
                      </button>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </section>

        <section className="studio-card session-detail-card">
          {detailLoading ? (
            <div className="empty-placeholder">Loading session detail…</div>
          ) : !detail ? (
            <div className="empty-placeholder">
              {selectedSessionId ? "Details are unavailable for this session." : "Select a saved call to view its details."}
            </div>
          ) : (
            <div className="session-detail-body">
              <div className="panel-header-row">
                <div>
                  <h3 className="panel-title-sm">
                    Session <code>{detail.session.session_id}</code>
                  </h3>
                  <p className="panel-subtitle">
                    {detail.turns.length} turns · {detail.events.length} redacted events
                  </p>
                </div>
                <div className="summary-actions">
                  {detail.session.phoenix_session_url && (
                    <a
                      href={detail.session.phoenix_session_url}
                      target="_blank"
                      rel="noreferrer"
                      className="studio-btn studio-btn-ghost studio-btn-sm"
                    >
                      Open Phoenix ↗
                    </a>
                  )}
                  <button
                    type="button"
                    className="studio-btn studio-btn-secondary studio-btn-sm"
                    onClick={() => void handleExportSession(detail.session.session_id)}
                  >
                    Export JSON
                  </button>
                </div>
              </div>

              {selectedGraph && selectedGraph.turns.length > 0 && (
                <div className="detail-section">
                  <span className="drawer-label">Call path</span>
                  <div className="path-chips">
                    {Object.values(selectedGraph.nodes)
                      .filter((n) => n.visits.length > 0)
                      .map((n) => (
                        <span
                          key={n.id}
                          className={`pill-badge ${n.superseded ? "badge-warn" : n.status === "blocked" ? "badge-err" : "badge-ok"}`}
                        >
                          {n.label} ({n.visits.join(",")})
                        </span>
                      ))}
                  </div>
                </div>
              )}

              <div className="detail-section">
                <span className="drawer-label">Turns and tool outcomes</span>
                <div className="history-turns-list">
                  {detail.turns.map((t) => {
                    const turnEvents = detail.events.filter(e => e.turn_id === t.turn_id);
                    const cues = turnEvents.find(e => e.type === "llm.reply_text")?.payload;
                    const receipt = turnEvents.find(e => e.type === "tool.outcome" && e.payload.grievance_save)?.payload;
                    const isActive = selectedTurnId === t.turn_id;
                    const gTurn = selectedGraph?.turns.find((gt) => gt.turnId === t.turn_id);
                    return (
                      <button
                        type="button"
                        key={t.turn_id}
                        className={`history-turn-card ${isActive ? "is-selected" : ""}`}
                        aria-pressed={isActive}
                        onClick={() => setSelectedTurnId(t.turn_id)}
                      >
                        <span className="history-turn-head">
                          <code className="mono">{t.turn_id}</code>
                          <span className="mono muted-text">
                            {formatMs(t.duration_ms)}
                            {t.first_rendered_offset_ms !== null ? ` · 1st audio @ ${formatMs(t.first_rendered_offset_ms)}` : ""}
                          </span>
                        </span>
                        {cues?.tone != null && (
                          <span className="history-line">
                            <strong>Intent</strong> {String(cues.intent)} · <strong>Estimated tone</strong> {String(cues.tone)}
                          </span>
                        )}
                        {receipt && (
                          <span className="history-line">
                            <strong>Demo grievance · {String(receipt.grievance_save)}</strong>
                            {" · "}{String(receipt.confirmed_demo_reference)}{" · "}{String(receipt.active_month ?? "")}
                            {receipt.grievance_issue ? " · " + String(receipt.grievance_issue) : ""}
                          </span>
                        )}
                        {t.stt_preview && (
                          <span className="history-line">
                            <strong>Caller:</strong> {t.stt_preview}
                          </span>
                        )}
                        {t.reply_preview && (
                          <span className="history-line">
                            <strong>Velora AI:</strong> {t.reply_preview}
                          </span>
                        )}
                        {gTurn && gTurn.toolCalls.length > 0 && (
                          <span className="history-tool-tags">
                            {gTurn.toolCalls.map((tc) => (
                              <span
                                key={tc.eventId}
                                className={`pill-badge ${tc.guardrailBlocked ? "badge-err" : "badge-cyan"}`}
                              >
                                {tc.toolName}: {tc.status}
                              </span>
                            ))}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>

              {waterfall && waterfall.spans.length > 0 && (
                <div className="detail-section">
                  <div className="panel-header-row">
                    <span className="drawer-label">
                      Latency Waterfall — <code>{waterfall.turn_id}</code>
                    </span>
                    <a
                      href={waterfall.phoenix_trace_url}
                      target="_blank"
                      rel="noreferrer"
                      className="studio-link-btn"
                    >
                      Trace in Phoenix ↗
                    </a>
                  </div>
                  <div className="waterfall-bars">
                    {waterfall.spans.slice(0, 14).map((span) => {
                      const leftPct = Math.max(
                        0,
                        Math.min(100, ((span.start_ms - waterfall.first_offset_ms) / totalDuration) * 100),
                      );
                      const widthPct = Math.max(
                        2,
                        Math.min(100 - leftPct, (span.duration_ms / totalDuration) * 100),
                      );
                      return (
                        <div key={span.span_id} className="wf-row">
                          <span className="wf-label" title={span.label}>
                            {span.label}
                          </span>
                          <div className="wf-track">
                            <div
                              className={`wf-bar ${span.is_error ? "wf-err" : span.is_first_rendered_marker ? "wf-marker" : span.openinference_kind === "TOOL" ? "wf-tool" : span.openinference_kind === "LLM" ? "wf-llm" : ""}`}
                              style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                            />
                          </div>
                          <span className="wf-dur mono">{formatMs(span.duration_ms)}</span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
