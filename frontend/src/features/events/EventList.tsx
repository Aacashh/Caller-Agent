import { useState } from "react";
import type { CallEvent } from "../../contracts/protocol.ts";

interface EventListProps {
  events: CallEvent[];
  onClearView: () => void;
}

export function EventList({ events, onClearView }: EventListProps) {
  const [sourceFilter, setSourceFilter] = useState<string>("all");
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const visibleEvents =
    sourceFilter === "all" ? events : events.filter((event) => event.source === sourceFilter);

  return (
    <section className="card event-card" aria-label="Ordered call event stream">
      <div className="card-header">
        <div>
          <h2>Ordered Event Stream</h2>
          <p className="subtle">
            Shared CallEvent contract consumed by Tickets #2–#5 (redacted, zero raw audio).
          </p>
        </div>
        <div className="event-toolbar">
          <select
            aria-label="Filter events by source"
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value)}
            className="filter-select"
          >
            <option value="all">All sources ({events.length})</option>
            <option value="orchestrator">orchestrator</option>
            <option value="audio">audio</option>
            <option value="stt">stt</option>
            <option value="llm">llm</option>
            <option value="tts">tts</option>
            <option value="playback">playback</option>
            <option value="client">client</option>
          </select>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClearView}>
            Clear View
          </button>
        </div>
      </div>

      {visibleEvents.length === 0 ? (
        <div className="empty-state">
          Start a local call to inspect ordered events (sequence, turn ID, monotonic offset, source, and type).
        </div>
      ) : (
        <div className="event-table-wrap">
          <table className="event-table" data-testid="event-list">
            <thead>
              <tr>
                <th>Seq</th>
                <th>Session</th>
                <th>Turn</th>
                <th>Offset</th>
                <th>Source</th>
                <th>Type</th>
                <th>Gen</th>
                <th>Evidence</th>
              </tr>
            </thead>
            <tbody>
              {visibleEvents.map((ev) => {
                const isExpanded = expandedId === ev.event_id;
                return (
                  <tr
                    key={`${ev.session_id}-${ev.event_id}`}
                    className={`event-row ${isExpanded ? "event-row-expanded" : ""}`}
                    onClick={() => setExpandedId(isExpanded ? null : ev.event_id)}
                  >
                    <td className="mono">{ev.sequence}</td>
                    <td className="mono session-chip" title={ev.session_id}>
                      {ev.session_id.slice(-6)}
                    </td>
                    <td className="mono">{ev.turn_id ?? "—"}</td>
                    <td className="mono">{ev.monotonic_offset_ms.toFixed(1)} ms</td>
                    <td>
                      <span className={`source-tag source-${ev.source}`}>{ev.source}</span>
                    </td>
                    <td className="mono type-cell">
                      <div>{ev.type}</div>
                      {isExpanded && (
                        <pre className="payload-preview">
                          {JSON.stringify(ev.payload, null, 2)}
                        </pre>
                      )}
                    </td>
                    <td className="mono">{ev.playback_generation}</td>
                    <td>
                      <span className={`evidence-tag evidence-${ev.evidence_type}`}>
                        {ev.evidence_type}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
