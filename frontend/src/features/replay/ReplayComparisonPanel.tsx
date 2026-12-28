import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import type {
  PromptVariantDescriptor,
  ReplayComparisonResponse,
  ReplayNonComparableResponse,
  ReplayRunMode,
  ReplayRunModeDescriptor,
  ReplayRunResult,
  ReplaySnapshotRecord,
} from "../../contracts/protocol.ts";
import {
  createReplaySnapshot,
  deleteReplaySnapshot,
  fetchReplayPrompts,
  fetchReplaySnapshots,
  runReplayComparison,
  seedDemoReplaySnapshots,
} from "./replayApi.ts";
import "./replay.css";

const DEFAULT_PROMPT_A = "emi-support-v1";
const DEFAULT_PROMPT_B = "emi-support-v1-wrong-month-control";

function RunColumn({
  run,
  divergenceIndex,
  divergenceStage,
}: {
  run: ReplayRunResult;
  divergenceIndex: number | null;
  divergenceStage: string | null;
}) {
  return (
    <div className="replay-run-col" data-testid={`replay-run-${run.slot.toLowerCase()}`}>
      <div className="replay-run-header">
        <div>
          <span className="meta-label">Run {run.slot}</span>
          <div className="mono-value" data-testid={`replay-version-${run.slot.toLowerCase()}`}>
            {run.prompt_version}
          </div>
          {run.is_test_variant && (
            <span className="chip replay-badge-test" data-testid={`replay-test-badge-${run.slot.toLowerCase()}`}>
              TEST VARIANT ({run.role})
            </span>
          )}
        </div>
        <div style={{ textAlign: "right" }}>
          <div className="mono" data-testid={`replay-latency-${run.slot.toLowerCase()}`}>
            {run.elapsed_ms.toFixed(2)} ms
          </div>
          <div className="subtle">
            {run.run_mode === "fixture" ? "fixture double" : run.execution_provider}
          </div>
        </div>
      </div>

      {run.warning && (
        <div className="alert alert-warning" style={{ marginTop: 0, padding: "8px 10px", fontSize: 11 }}>
          {run.warning}
        </div>
      )}

      <div>
        <span className="meta-label">Assistant Reply ({run.language})</span>
        <p className="replay-reply-box" data-testid={`replay-reply-${run.slot.toLowerCase()}`}>
          {run.reply_text}
        </p>
      </div>

      <div>
        <span className="meta-label">Ordered Tool Calls ({run.tool_calls.length})</span>
        {run.tool_calls.length === 0 ? (
          <div className="subtle">No tool calls invoked.</div>
        ) : (
          <div className="replay-tool-list">
            {run.tool_calls.map((tc) => {
              const isDivergent =
                divergenceIndex === tc.index &&
                (divergenceStage === "tool_arguments" ||
                  divergenceStage === "tool_call" ||
                  divergenceStage === "tool_outcome");
              return (
                <div
                  key={`${run.slot}-${tc.index}-${tc.tool_name}`}
                  className={`replay-tool-item ${isDivergent ? "replay-tool-divergent" : ""}`}
                  data-testid={`replay-tool-${run.slot.toLowerCase()}-${tc.index}`}
                >
                  <div className="replay-tool-top">
                    <span className="mono">
                      #{tc.index} {tc.tool_name}
                    </span>
                    <span className="evidence-tag">
                      {isDivergent ? "FIRST DIVERGENCE · " : ""}
                      {tc.status}
                    </span>
                  </div>
                  <div className="mono" style={{ color: "#cbd5e1", wordBreak: "break-word" }}>
                    args: {JSON.stringify(tc.arguments)}
                  </div>
                  <div className="subtle">
                    month: {tc.active_month ?? "—"} · write: {tc.write_performed ? "yes" : "no"} · ref:{" "}
                    {tc.confirmed_demo_reference ?? "none"}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="stat-grid" style={{ marginBottom: 0 }}>
        <div className="stat-box">
          <span className="meta-label">Final Active Month</span>
          <span className="mono-value">{run.final_active_month ?? "—"}</span>
        </div>
        <div className="stat-box">
          <span className="meta-label">Final Complaints</span>
          <span className="mono-value" data-testid={`replay-complaints-${run.slot.toLowerCase()}`}>
            {run.final_complaint_count}
          </span>
        </div>
      </div>

      <div>
        <span className="meta-label">Expected Action Checks</span>
        <div className="replay-tool-list">
          {run.expected_action_check.checks.map((chk) => (
            <div key={chk.name} className="mono" style={{ fontSize: 11 }}>
              <span className={chk.passed ? "replay-check-pass" : "replay-check-fail"}>
                {chk.passed ? "PASS" : "FAIL"}
              </span>{" "}
              {chk.name}: actual={JSON.stringify(chk.actual)} (expected={JSON.stringify(chk.expected)})
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function ReplayComparisonPanel() {
  const [prompts, setPrompts] = useState<PromptVariantDescriptor[]>([]);
  const [runModes, setRunModes] = useState<ReplayRunModeDescriptor[]>([]);
  const [snapshots, setSnapshots] = useState<ReplaySnapshotRecord[]>([]);
  const [selectedSnapshotId, setSelectedSnapshotId] = useState<string>("");
  const [promptA, setPromptA] = useState<string>(DEFAULT_PROMPT_A);
  const [promptB, setPromptB] = useState<string>(DEFAULT_PROMPT_B);
  const [runMode, setRunMode] = useState<ReplayRunMode>("fixture");
  const [isRunning, setIsRunning] = useState(false);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [statusNote, setStatusNote] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [comparison, setComparison] = useState<ReplayComparisonResponse | null>(null);
  const [nonComparable, setNonComparable] = useState<ReplayNonComparableResponse | null>(null);

  // Create synthetic text snapshot draft state.
  const [draftLabel, setDraftLabel] = useState("");
  const [draftText, setDraftText] = useState("I meant May 2026, not June—please check May EMI.");
  const [draftLanguage, setDraftLanguage] = useState("en-IN");
  const [draftVerification, setDraftVerification] = useState<"verified" | "unverified" | "failed">("verified");
  const [draftActiveMonth, setDraftActiveMonth] = useState<string>("2026-06");

  const reloadAll = useCallback(async () => {
    try {
      const [promptData, snapList] = await Promise.all([
        fetchReplayPrompts(),
        fetchReplaySnapshots(),
      ]);
      if (Array.isArray(promptData.prompts)) {
        setPrompts(promptData.prompts);
      }
      if (Array.isArray(promptData.run_modes)) {
        setRunModes(promptData.run_modes);
      }
      setSnapshots(snapList);
      setSelectedSnapshotId((prev) =>
        snapList.some((s) => s.snapshot_id === prev) ? prev : (snapList[0]?.snapshot_id ?? ""),
      );
      setLoadError(null);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Failed to load replay catalog.");
    }
  }, []);

  useEffect(() => {
    void reloadAll();
  }, [reloadAll]);

  const selectedSnapshot = useMemo(
    () => snapshots.find((s) => s.snapshot_id === selectedSnapshotId) ?? null,
    [snapshots, selectedSnapshotId],
  );
  const activeRunMode = useMemo(
    () => runModes.find((m) => m.id === runMode) ?? null,
    [runModes, runMode],
  );

  const handleSeedDemos = useCallback(async () => {
    setStatusNote(null);
    try {
      const updated = await seedDemoReplaySnapshots();
      setSnapshots(updated);
      if (!selectedSnapshotId && updated[0]) {
        setSelectedSnapshotId(updated[0].snapshot_id);
      }
      setStatusNote(`Demo snapshots synced (${updated.length} saved, text-only).`);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Failed to seed demo snapshots.");
    }
  }, [selectedSnapshotId]);

  const handleDeleteSelected = useCallback(async () => {
    if (!selectedSnapshot) return;
    setStatusNote(null);
    try {
      await deleteReplaySnapshot(selectedSnapshot.snapshot_id);
      const next = snapshots.filter((s) => s.snapshot_id !== selectedSnapshot.snapshot_id);
      setSnapshots(next);
      setSelectedSnapshotId(next[0]?.snapshot_id ?? "");
      if (comparison?.snapshot_id === selectedSnapshot.snapshot_id) {
        setComparison(null);
      }
      setStatusNote(`Deleted snapshot '${selectedSnapshot.label}' from replay selection.`);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Failed to delete snapshot.");
    }
  }, [comparison?.snapshot_id, selectedSnapshot, snapshots]);

  const handleCreateSnapshot = useCallback(
    async (e: FormEvent) => {
      e.preventDefault();
      if (!draftText.trim()) return;
      setStatusNote(null);
      try {
        const created = await createReplaySnapshot({
          label: draftLabel.trim() || `Custom ${draftLanguage} turn`,
          caller_turn_text: draftText.trim(),
          caller_language: draftLanguage,
          verification_status: draftVerification,
          active_month: draftActiveMonth || null,
          expected_action:
            draftVerification === "verified"
              ? { tool_name: "lookup_emi_record", month: "2026-05", max_new_complaints: 0 }
              : null,
        });
        setSnapshots((prev) => [created, ...prev]);
        setSelectedSnapshotId(created.snapshot_id);
        setDraftLabel("");
        setShowCreateForm(false);
        setStatusNote(`Saved sanitized text snapshot '${created.label}' (no audio stored).`);
      } catch (err) {
        setLoadError(err instanceof Error ? err.message : "Failed to save snapshot.");
      }
    },
    [draftActiveMonth, draftLabel, draftLanguage, draftText, draftVerification],
  );

  const handleSwapOrder = useCallback(() => {
    setPromptA(promptB);
    setPromptB(promptA);
  }, [promptA, promptB]);

  const handleRunCompare = useCallback(async () => {
    if (!selectedSnapshotId) return;
    setIsRunning(true);
    setNonComparable(null);
    setLoadError(null);
    try {
      const outcome = await runReplayComparison({
        snapshotId: selectedSnapshotId,
        promptA,
        promptB,
        runMode,
        executionOrder: "a_then_b",
      });
      if (outcome.ok) {
        setComparison(outcome.data);
        setNonComparable(null);
      } else {
        setComparison(null);
        setNonComparable(outcome.error);
      }
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Replay comparison request failed.");
    } finally {
      setIsRunning(false);
    }
  }, [promptA, promptB, runMode, selectedSnapshotId]);

  const handleProbeIncompatible = useCallback(async () => {
    setIsRunning(true);
    setComparison(null);
    setNonComparable(null);
    try {
      const outcome = await runReplayComparison({
        snapshot: {
          snapshot_id: "snap_incompatible_probe",
          schema_version: "dialogue-state-v0",
          fixture_revision: "1999-01-01.r0",
        },
        promptA,
        promptB,
        runMode: "fixture",
      });
      if (!outcome.ok) {
        setNonComparable(outcome.error);
      }
    } finally {
      setIsRunning(false);
    }
  }, [promptA, promptB]);

  const divergenceClass = comparison
    ? comparison.first_divergence.type === "none"
      ? "replay-divergence-none"
      : comparison.first_divergence.type === "wording_only"
        ? "replay-divergence-wording"
        : "replay-divergence-fail"
    : "";

  return (
    <section
      className="card replay-card"
      aria-label="Prompt replay and side-by-side comparison"
      data-testid="replay-comparison-panel"
    >
      <div className="card-header">
        <div>
          <h2>Prompt Replay &amp; Side-by-Side Comparison (Ticket #9)</h2>
          <p className="subtle">
            Replay a sanitized synthetic text turn against two prompt versions with isolated state and zero microphone.
          </p>
        </div>
        <div className="replay-header-badges">
          <span className="chip chip-local">TEXT ONLY · NO AUDIO</span>
          <span className={`pill ${runMode === "fixture" ? "pill-pb-completed" : "pill-connecting"}`}>
            {runMode === "fixture" ? "FIXTURE (OFFLINE)" : "LIVE SARVAM"}
          </span>
        </div>
      </div>

      {loadError && (
        <div className="alert alert-error" role="alert" style={{ marginTop: 0, marginBottom: 12 }}>
          {loadError}
        </div>
      )}

      {statusNote && (
        <div className="disclosure-bar" style={{ marginBottom: 12 }} data-testid="replay-status-note">
          {statusNote}
        </div>
      )}

      <div className="replay-snapshot-bar">
        <label className="replay-field">
          <span className="meta-label">Saved Synthetic Snapshot ({snapshots.length})</span>
          <select
            aria-label="Replay snapshot"
            data-testid="replay-snapshot-select"
            className="filter-select"
            value={selectedSnapshotId}
            onChange={(e) => setSelectedSnapshotId(e.target.value)}
            disabled={snapshots.length === 0}
          >
            {snapshots.length === 0 && <option value="">No saved snapshots</option>}
            {snapshots.map((snap) => (
              <option key={snap.snapshot_id} value={snap.snapshot_id}>
                {snap.label} [{snap.caller_language}]
              </option>
            ))}
          </select>
        </label>

        <div className="replay-actions-inline">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            data-testid="replay-seed-btn"
            onClick={() => void handleSeedDemos()}
          >
            Seed Demo Snapshots
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="replay-new-btn"
            onClick={() => setShowCreateForm((v) => !v)}
          >
            {showCreateForm ? "Cancel" : "+ Save Synthetic Snapshot"}
          </button>
          <button
            type="button"
            className="btn btn-danger btn-sm"
            data-testid="replay-delete-btn"
            disabled={!selectedSnapshot}
            onClick={() => void handleDeleteSelected()}
          >
            Delete Selected
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            data-testid="replay-probe-incompatible-btn"
            onClick={() => void handleProbeIncompatible()}
          >
            Test Incompatible (A13)
          </button>
        </div>
      </div>

      {showCreateForm && (
        <form className="replay-form" onSubmit={(e) => void handleCreateSnapshot(e)} data-testid="replay-create-form">
          <label className="replay-field">
            <span className="meta-label">Snapshot Label</span>
            <input
              type="text"
              className="replay-input"
              placeholder="e.g. EN May correction check"
              value={draftLabel}
              onChange={(e) => setDraftLabel(e.target.value)}
            />
          </label>
          <label className="replay-field">
            <span className="meta-label">Caller Language</span>
            <select
              className="filter-select"
              value={draftLanguage}
              onChange={(e) => setDraftLanguage(e.target.value)}
            >
              <option value="en-IN">en-IN (English)</option>
              <option value="hi-Latn">hi-Latn (Hinglish)</option>
              <option value="hi-IN">hi-IN (Hindi)</option>
            </select>
          </label>
          <label className="replay-field">
            <span className="meta-label">Verification Status</span>
            <select
              className="filter-select"
              value={draftVerification}
              onChange={(e) =>
                setDraftVerification(e.target.value as "verified" | "unverified" | "failed")
              }
            >
              <option value="verified">verified</option>
              <option value="unverified">unverified</option>
              <option value="failed">failed</option>
            </select>
          </label>
          <label className="replay-field">
            <span className="meta-label">Prior Active Month</span>
            <select
              className="filter-select"
              value={draftActiveMonth}
              onChange={(e) => setDraftActiveMonth(e.target.value)}
            >
              <option value="2026-06">2026-06 (June overdue)</option>
              <option value="2026-05">2026-05 (May unposted debit)</option>
              <option value="">None</option>
            </select>
          </label>
          <label className="replay-field replay-form-full">
            <span className="meta-label">Caller Turn Text (OTPs/secrets scrubbed automatically; no audio stored)</span>
            <textarea
              className="replay-textarea"
              value={draftText}
              onChange={(e) => setDraftText(e.target.value)}
              required
            />
          </label>
          <div className="replay-form-full replay-actions-inline">
            <button type="submit" className="btn btn-primary btn-sm" data-testid="replay-save-snapshot-submit">
              Save Sanitized Snapshot
            </button>
          </div>
        </form>
      )}

      {selectedSnapshot && (
        <div className="replay-snapshot-meta" data-testid="replay-snapshot-meta">
          <span className="chip">schema: {selectedSnapshot.schema_version}</span>
          <span className="chip">fixture: {selectedSnapshot.fixture_id}@{selectedSnapshot.fixture_revision}</span>
          <span className="chip">verify: {selectedSnapshot.verification_status}</span>
          <span className="chip">prior month: {selectedSnapshot.active_month ?? "none"}</span>
          <span className="chip">model: {selectedSnapshot.model_id}</span>
          <span className="chip">
            turn: &ldquo;{selectedSnapshot.caller_turn_text}&rdquo;
          </span>
        </div>
      )}

      <div className="replay-controls-grid">
        <label className="replay-field" style={{ minWidth: 0 }}>
          <span className="meta-label">Prompt A</span>
          <select
            aria-label="Prompt A"
            data-testid="replay-prompt-a-select"
            className="filter-select"
            value={promptA}
            onChange={(e) => setPromptA(e.target.value)}
          >
            {prompts.map((p) => (
              <option key={p.prompt_version} value={p.prompt_version}>
                {p.label}
              </option>
            ))}
          </select>
        </label>

        <button
          type="button"
          className="btn btn-secondary btn-sm"
          data-testid="replay-swap-btn"
          onClick={handleSwapOrder}
          title="Swap Prompt A and Prompt B order"
        >
          ⇄ Swap A/B
        </button>

        <label className="replay-field" style={{ minWidth: 0 }}>
          <span className="meta-label">Prompt B</span>
          <select
            aria-label="Prompt B"
            data-testid="replay-prompt-b-select"
            className="filter-select"
            value={promptB}
            onChange={(e) => setPromptB(e.target.value)}
          >
            {prompts.map((p) => (
              <option key={p.prompt_version} value={p.prompt_version}>
                {p.label}
              </option>
            ))}
          </select>
        </label>

        <label className="replay-field" style={{ minWidth: 0 }}>
          <span className="meta-label">Provider Mode (Explicit)</span>
          <select
            aria-label="Replay provider mode"
            data-testid="replay-mode-select"
            className="filter-select"
            value={runMode}
            onChange={(e) => setRunMode(e.target.value as ReplayRunMode)}
          >
            <option value="fixture">Fixture Replay (Offline)</option>
            <option value="live">
              Live Sarvam 105B{activeRunMode && !activeRunMode.ready ? " (blocked)" : ""}
            </option>
          </select>
        </label>

        <button
          type="button"
          className="btn btn-accent"
          data-testid="replay-run-btn"
          disabled={!selectedSnapshotId || isRunning}
          onClick={() => void handleRunCompare()}
        >
          {isRunning ? "Running..." : "Run Comparison"}
        </button>
      </div>

      {runMode === "live" && activeRunMode && !activeRunMode.ready && activeRunMode.blocker && (
        <div className="alert alert-warning" role="alert" data-testid="replay-live-blocker">
          <strong>Live replay blocked:</strong> {activeRunMode.blocker}
        </div>
      )}

      {nonComparable && (
        <div
          className="alert alert-error"
          role="alert"
          data-testid="replay-non-comparable"
        >
          <strong>
            {nonComparable.status === "blocked" ? "Replay blocked" : "Non-comparable snapshot"} ({nonComparable.code}):
          </strong>{" "}
          {nonComparable.message}
          {nonComparable.reasons && nonComparable.reasons.length > 0 && (
            <ul className="replay-reason-list">
              {nonComparable.reasons.map((r) => (
                <li key={`${r.code}-${r.field}`}>
                  <span className="mono">{r.field}</span> ({r.code}): {r.message}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {comparison && (
        <div data-testid="replay-results">
          {comparison.uses_test_variant && (
            <div className="alert alert-warning" style={{ marginTop: 0 }}>
              <strong>Test variant included:</strong> At least one selected prompt is explicitly marked{" "}
              <code>is_test_variant: true</code> for controlled replay evaluation and is not a production prompt.
            </div>
          )}

          <div className="replay-summary-strip">
            <span
              className={`chip ${comparison.behavior_passed ? "chip-ok" : "chip-err"}`}
              data-testid="replay-behavior-badge"
            >
              Behavior: {comparison.behavior_passed ? "PASS" : "FAIL"}
            </span>
            <span
              className={`chip ${comparison.behavior_match ? "chip-ok" : "chip-err"}`}
              data-testid="replay-behavior-match-badge"
            >
              Tool Actions: {comparison.behavior_match ? "MATCH" : "MISMATCH"}
            </span>
            <span
              className={`chip ${comparison.wording_differs ? "replay-badge-test" : "chip-ok"}`}
              data-testid="replay-wording-badge"
            >
              Wording: {comparison.wording_differs ? "DIFFERS" : "IDENTICAL"}
            </span>
            <span className="chip" data-testid="replay-disclosure-badge">
              {comparison.disclosure}
            </span>
          </div>

          <div className={`replay-divergence-box ${divergenceClass}`} data-testid="replay-first-divergence">
            <strong>
              First divergence: {comparison.first_divergence.type}
              {comparison.first_divergence.index !== null
                ? ` @ index ${comparison.first_divergence.index}`
                : ""}
            </strong>{" "}
            — {comparison.first_divergence.detail}
          </div>

          <div className="replay-columns">
            <RunColumn
              run={comparison.run_a}
              divergenceIndex={comparison.first_divergence.index}
              divergenceStage={comparison.first_divergence.stage}
            />
            <RunColumn
              run={comparison.run_b}
              divergenceIndex={comparison.first_divergence.index}
              divergenceStage={comparison.first_divergence.stage}
            />
          </div>

          <div className="replay-invariants-row" data-testid="replay-invariants">
            <span>digest match: {comparison.invariants.same_pre_turn_digest ? "yes" : "no"}</span>
            <span>clock held constant: {comparison.invariants.same_fixture_clock ? "yes" : "no"}</span>
            <span>model constant: {comparison.invariants.same_model_id ? "yes" : "no"}</span>
            <span>
              original complaints: {comparison.invariants.original_complaint_count_before} →{" "}
              {comparison.invariants.original_complaint_count_after}
            </span>
            <span>original unmutated: {comparison.invariants.original_snapshot_unmutated ? "yes" : "no"}</span>
          </div>
        </div>
      )}
    </section>
  );
}
