import { useMemo } from "react";
import type { CallEvent } from "../../contracts/protocol.ts";
import { deriveLookupSummary } from "./lookupTypes.ts";
import "./lookup.css";

export interface LookupPanelProps {
  events: CallEvent[];
  lookupDelayMs: number;
  slowUpdateMs: number;
  isCallActive: boolean;
  onChangeLookupDelayMs: (ms: number) => void;
  onChangeSlowUpdateMs: (ms: number) => void;
  onApplyLookupConfig: () => void;
}

export function LookupPanel({
  events,
  lookupDelayMs,
  slowUpdateMs,
  isCallActive,
  onChangeLookupDelayMs,
  onChangeSlowUpdateMs,
  onApplyLookupConfig,
}: LookupPanelProps) {
  const summary = useMemo(() => deriveLookupSummary(events), [events]);

  return (
    <section
      className="card lk-card"
      aria-label="Lookup delay and mid-lookup correction panel"
      data-testid="lookup-panel"
    >
      <div className="card-header">
        <div>
          <h2>Lookup Generation &amp; Slow-Update Control (Ticket #8)</h2>
          <p className="subtle">
            Provider-independent month tracking, single 2 s update, and stale-result discard.
          </p>
        </div>
        <div className="lk-badges">
          <span className="lk-badge lk-badge-active" data-testid="lookup-active-badge">
            Active: {summary.activeMonth ?? "—"} · gen {summary.activeGeneration ?? "—"}
          </span>
          {summary.confirmedDemoReference && (
            <span className="lk-badge lk-badge-ref" data-testid="lookup-confirmed-ref">
              Ref: {summary.confirmedDemoReference}
            </span>
          )}
        </div>
      </div>

      <div className="lk-controls-grid">
        <label className="lk-field">
          <span>Lookup delay (ms)</span>
          <input
            aria-label="Lookup delay ms"
            type="number"
            min={0}
            max={30000}
            step={250}
            value={lookupDelayMs}
            onChange={(e) => {
              const v = Number(e.target.value);
              if (Number.isFinite(v)) {
                onChangeLookupDelayMs(Math.max(0, Math.min(30000, Math.round(v))));
              }
            }}
          />
        </label>

        <label className="lk-field">
          <span>Slow update threshold (ms)</span>
          <input
            aria-label="Slow update threshold ms"
            type="number"
            min={100}
            max={15000}
            step={100}
            value={slowUpdateMs}
            onChange={(e) => {
              const v = Number(e.target.value);
              if (Number.isFinite(v)) {
                onChangeSlowUpdateMs(Math.max(100, Math.min(15000, Math.round(v))));
              }
            }}
          />
        </label>
      </div>

      <div className="lk-action-row">
        <button
          type="button"
          className="btn btn-secondary"
          disabled={!isCallActive}
          onClick={onApplyLookupConfig}
        >
          Apply lookup timing
        </button>
        <span className="lk-mono">
          Active config:{" "}
          {summary.effectiveConfig
            ? `delay ${summary.effectiveConfig.lookup_delay_ms}ms · update ${summary.effectiveConfig.slow_update_ms}ms`
            : `delay ${lookupDelayMs}ms · update ${slowUpdateMs}ms (pending start)`}
        </span>
      </div>

      <div>
        <h3>Lookup Generations</h3>
        {summary.lookups.length === 0 ? (
          <p className="lk-empty">
            No delayed lookups yet. Set <code>lookup delay &gt; 0</code> to simulate slow EMI
            records and mid-lookup corrections.
          </p>
        ) : (
          <div className="lk-gen-list" data-testid="lookup-generation-list">
            {summary.lookups.map((item) => (
              <div
                className="lk-gen-row"
                key={item.lookupGeneration}
                data-testid={`lookup-gen-${item.lookupGeneration}`}
              >
                <div>
                  <strong>
                    gen {item.lookupGeneration} · {item.month || "—"}
                  </strong>
                  {item.supersededByGeneration !== null && (
                    <span className="lk-mono">
                      {" "}
                      → gen {item.supersededByGeneration} ({item.supersededByMonth ?? "?"})
                    </span>
                  )}
                  {item.arrivalOrder && (
                    <span className="lk-mono"> · {item.arrivalOrder}</span>
                  )}
                </div>
                <div className="lk-badges">
                  <span className={`lk-pill lk-status-${item.status}`}>
                    {item.status}
                  </span>
                  <span
                    className={`lk-pill lk-upd-${item.updateStatus}`}
                    data-testid={`lookup-update-status-${item.lookupGeneration}`}
                  >
                    update: {item.updateStatus}
                    {item.updateReason ? ` (${item.updateReason})` : ""}
                  </span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div>
        <h3>Ordered Lookup Lifecycle Timeline</h3>
        {summary.timeline.length === 0 ? (
          <p className="lk-empty">Waiting for lookup lifecycle events.</p>
        ) : (
          <div className="lk-timeline" data-testid="lookup-timeline">
            {summary.timeline.map((item) => (
              <div
                className={`lk-timeline-item lk-tone-${item.tone}`}
                key={item.eventId}
              >
                <div className="lk-timeline-top">
                  <strong>{item.label}</strong>
                  <span className="lk-mono">
                    #{item.sequence} · {Math.round(item.offsetMs)}ms
                  </span>
                </div>
                <div className="lk-mono">{item.detail}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
