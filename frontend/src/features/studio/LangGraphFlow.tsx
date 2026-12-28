import { useMemo, useState } from "react";
import type { CallEvent } from "../../contracts/protocol.ts";
import type { PlaybackStatus } from "../playback/playbackTiming.ts";
import { StudioIcon, type StudioIconName } from "./StudioIcon.tsx";
import {
  buildLangGraphState,
  formatMs,
  formatSpend,
  type LangGraphNodeId,
  type LangGraphNodeState,
} from "./studioUtils.ts";

export interface LangGraphFlowProps {
  events: CallEvent[];
  activeTurnId: string | null;
  isCallLive: boolean;
  playbackStatus: PlaybackStatus;
  isProviderLive: boolean;
}

const NODE_DISPLAY: Record<LangGraphNodeId, { label: string; icon: StudioIconName }> = {
  vad_turn: { label: "Turn detection", icon: "wave" },
  stt_node: { label: "Recognition", icon: "mic" },
  policy_in: { label: "Input checks", icon: "shield" },
  verify_node: { label: "Verify account", icon: "shield" },
  lookup_node: { label: "EMI lookup", icon: "database" },
  consent_node: { label: "Check consent", icon: "message" },
  complaint_node: { label: "Complaint", icon: "file" },
  knowledge_node: { label: "Policy lookup", icon: "file" },
  tts_out: { label: "Reply check & playback", icon: "volume" },
};

const INPUT_NODES = ["vad_turn", "stt_node", "policy_in"] as const;
const TOOL_NODES = ["verify_node", "lookup_node", "consent_node", "complaint_node", "knowledge_node"] as const;

export function LangGraphFlow({
  events,
  activeTurnId,
  isCallLive,
  playbackStatus,
  isProviderLive,
}: LangGraphFlowProps) {
  const graph = useMemo(
    () => buildLangGraphState(events, activeTurnId, isCallLive, playbackStatus, isProviderLive),
    [events, activeTurnId, isCallLive, playbackStatus, isProviderLive],
  );

  const [selectedTurnIdx, setSelectedTurnIdx] = useState<number | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<LangGraphNodeId | null>(null);

  const activeTurn =
    selectedTurnIdx !== null && graph.turns[selectedTurnIdx]
      ? graph.turns[selectedTurnIdx]
      : graph.turns[graph.turns.length - 1] ?? null;

  const selectedNode: LangGraphNodeState | null = selectedNodeId
    ? graph.nodes[selectedNodeId]
    : null;

  const renderNode = (id: LangGraphNodeId) => {
    const node = graph.nodes[id];
    const display = NODE_DISPLAY[id];
    const isSelected = selectedNodeId === id;
    const isVisitedInTurn = activeTurn?.visitedNodes.includes(id) ?? false;
    const status = node.superseded ? "Superseded" : node.status;
    return (
      <button
        type="button"
        key={id}
        className={`lg-node lg-node-${node.status} ${isVisitedInTurn ? "lg-node-turn-hit" : ""}`}
        data-testid={`lg-node-${id}`}
        data-node-status={node.status}
        data-superseded={node.superseded}
        aria-pressed={isSelected}
        aria-label={`${display.label}, ${status}`}
        onClick={() => setSelectedNodeId((previous) => previous === id ? null : id)}
      >
        <StudioIcon name={display.icon} size={17} />
        <span>{display.label}</span>
        {node.superseded && <small>Superseded</small>}
      </button>
    );
  };

  return (
    <div className="studio-card langgraph-card" data-testid="langgraph-panel">
      <div className="panel-header-row">
        <div>
          <h2 className="panel-title">Call flow</h2>
          <p className="panel-subtitle">Select a stage to inspect its latest events.</p>
        </div>
        <div className="panel-badge-group">
          {graph.confirmedReference && (
            <span className="pill-badge badge-ok" title="Confirmed demo reference">
              {graph.confirmedReference}
            </span>
          )}
          {graph.supersededMonths.length > 0 && (
            <span className="pill-badge badge-warn">
              Superseded: {graph.supersededMonths.join(", ")}
            </span>
          )}
        </div>
      </div>

      <div className="lg-flow" aria-label="Call execution flow">
        <div className="lg-input-flow">
          {INPUT_NODES.map(renderNode)}
        </div>
        <div className="lg-flow-connector" aria-hidden="true"><StudioIcon name="arrowRight" size={15} /></div>
        <div className="lg-branch">
          <span>Dialogue &amp; simulated tools</span>
          <div className="lg-branch-grid">{TOOL_NODES.map(renderNode)}</div>
        </div>
        <div className="lg-flow-connector" aria-hidden="true"><StudioIcon name="arrowRight" size={15} /></div>
        <div className="lg-output-flow">{renderNode("tts_out")}</div>
      </div>

      <div className="lg-drawer">
        <div className="lg-drawer-top">
          <span className="drawer-label">
            {selectedNode ? NODE_DISPLAY[selectedNode.id].label : "Turn inspector"}
          </span>
          {selectedNode && (
            <button
              type="button"
              className="studio-link-btn"
              onClick={() => setSelectedNodeId(null)}
            >
              Back to Turn
            </button>
          )}
        </div>

        {selectedNode ? (
          <div className="node-detail-box" data-testid="lg-node-detail">
            <div className="node-detail-meta">
              <span className={`pill-badge badge-${selectedNode.status === "blocked" ? "err" : selectedNode.status === "warn" ? "warn" : "ok"}`}>
                {selectedNode.status.toUpperCase()}
              </span>
              <span className="mono muted-text">
                {selectedNode.visits.length > 0
                  ? `Visited: ${selectedNode.visits.join(", ")}`
                  : "Not visited yet"}
              </span>
            </div>
            <p className="node-detail-text">{selectedNode.lastDetail}</p>
            {selectedNode.lastEvents.length > 0 && (
              <pre className="json-mini">
                {JSON.stringify(
                  selectedNode.lastEvents[selectedNode.lastEvents.length - 1].payload,
                  null,
                  2,
                )}
              </pre>
            )}
          </div>
        ) : graph.turns.length === 0 ? (
          <div className="lg-empty">
            Turn details appear after the first caller message.
          </div>
        ) : (
          <>
            <div className="turn-stepper">
              {graph.turns.map((t, idx) => {
                const isActive = activeTurn?.turnId === t.turnId;
                return (
                  <button
                    key={t.turnId}
                    type="button"
                    className={`turn-chip ${isActive ? "turn-chip-active" : ""}`}
                    onClick={() => setSelectedTurnIdx(idx)}
                  >
                    {t.turnTag}
                    {t.interrupted ? " · Interrupted" : ""}
                    {t.supersededMonths.length > 0 ? " · Corrected" : ""}
                  </button>
                );
              })}
            </div>

            {activeTurn && (
              <div className="turn-detail-box" data-testid="lg-turn-detail">
                <div className="turn-kv-row">
                  <span className="kv-chip">
                    Branch: <strong>{activeTurn.activeBranch ?? "default"}</strong>
                  </span>
                  <span className="kv-chip">
                    Turn: <strong>{activeTurn.turnDecision ?? "—"}</strong>
                  </span>
                  <span className="kv-chip">
                    Latency: <strong>{formatMs(activeTurn.latencyMs)}</strong>
                  </span>
                  <span className="kv-chip">
                    Cost: <strong>{formatSpend(activeTurn.turnCostInr, activeTurn.turnCostUsd)}</strong>
                  </span>
                </div>

                {activeTurn.supersededMonths.length > 0 && (
                  <div className="superseded-banner">
                    Discarded the earlier lookup for <strong>{activeTurn.supersededMonths.join(", ")}</strong> after the caller corrected the month.
                  </div>
                )}

                {activeTurn.toolCalls.length === 0 ? (
                  <p className="muted-sm">No tool calls on {activeTurn.turnTag}.</p>
                ) : (
                  <div className="tool-io-list">
                    {activeTurn.toolCalls.map((tc) => (
                      <div
                        key={tc.eventId}
                        className={`tool-io-card ${tc.guardrailBlocked ? "tool-io-blocked" : ""}`}
                      >
                        <div className="tool-io-head">
                          <span className="mono tool-name">{tc.toolName}</span>
                          <span
                            className={`pill-badge ${
                              tc.guardrailBlocked
                                ? "badge-err"
                                : tc.status.includes("pending") || tc.status.includes("fail")
                                  ? "badge-warn"
                                  : "badge-ok"
                            }`}
                          >
                            {tc.guardrailBlocked ? "BLOCKED" : tc.status}
                          </span>
                        </div>
                        <div className="tool-io-cols">
                          <div>
                            <span className="io-label">Input</span>
                            <pre className="json-mini">{JSON.stringify(tc.input, null, 2)}</pre>
                          </div>
                          <div>
                            <span className="io-label">Output</span>
                            <pre className="json-mini">{JSON.stringify(tc.output, null, 2)}</pre>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
