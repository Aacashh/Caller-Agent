import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CallEvent } from "../../../contracts/protocol.ts";
import { LookupPanel } from "../LookupPanel.tsx";
import { deriveLookupSummary } from "../lookupTypes.ts";

function makeEvent(
  sequence: number,
  type: string,
  payload: Record<string, unknown>,
  extra?: Partial<CallEvent>,
): CallEvent {
  return {
    event_id: `evt_${sequence}`,
    session_id: "sess_lk_test",
    sequence,
    turn_id: "turn_0002",
    parent_event_id: null,
    monotonic_offset_ms: sequence * 100,
    wall_time_iso: "2026-12-23T12:00:00.000Z",
    source: "orchestrator",
    type,
    evidence_type: "observed",
    config_generation: 1,
    playback_generation: 0,
    language: "en-IN",
    trace_id: null,
    span_id: null,
    payload,
    ...extra,
  };
}

describe("LookupPanel & deriveLookupSummary (Ticket #8)", () => {
  it("tracks pre-2s June suppression, superseding to May, late June discard, and confirmed May ref", () => {
    const events: CallEvent[] = [
      makeEvent(1, "session.started", {
        lookup: { lookup_delay_ms: 4000, slow_update_ms: 2000 },
      }),
      makeEvent(2, "lookup.started", {
        lookup_generation: 1,
        month: "2026-06",
        delay_ms: 4000,
        slow_update_ms: 2000,
      }),
      makeEvent(3, "lookup.update_suppressed", {
        lookup_generation: 1,
        month: "2026-06",
        reason: "superseded_before_update",
      }),
      makeEvent(4, "lookup.superseded", {
        superseded_generation: 1,
        superseded_month: "2026-06",
        new_generation: 2,
        new_month: "2026-05",
      }),
      makeEvent(5, "lookup.started", {
        lookup_generation: 2,
        month: "2026-05",
        delay_ms: 4000,
        slow_update_ms: 2000,
      }),
      makeEvent(6, "lookup.stale_result_discarded", {
        lookup_generation: 1,
        month: "2026-06",
        active_generation: 2,
        active_month: "2026-05",
        arrival_order: "before_active_completed",
        discarded_before_dialogue_state: true,
      }),
      makeEvent(7, "lookup.completed", {
        lookup_generation: 2,
        month: "2026-05",
        elapsed_ms: 1400,
      }),
      makeEvent(
        8,
        "tool.outcome",
        {
          tool_name: "reconcile_or_create_complaint",
          active_month: "2026-05",
          confirmed_demo_reference: "DEMO-EMI-202605-001",
        },
        { source: "llm" },
      ),
    ];

    const summary = deriveLookupSummary(events);
    expect(summary.activeGeneration).toBe(2);
    expect(summary.activeMonth).toBe("2026-05");
    expect(summary.confirmedDemoReference).toBe("DEMO-EMI-202605-001");
    expect(summary.lookups[0]?.status).toBe("discarded_stale");
    expect(summary.lookups[0]?.updateStatus).toBe("suppressed");
    expect(summary.lookups[0]?.arrivalOrder).toBe("before_active_completed");
    expect(summary.lookups[1]?.status).toBe("completed");

    const onApply = vi.fn();
    render(
      <LookupPanel
        events={events}
        lookupDelayMs={4000}
        slowUpdateMs={2000}
        isCallActive
        onChangeLookupDelayMs={vi.fn()}
        onChangeSlowUpdateMs={vi.fn()}
        onApplyLookupConfig={onApply}
      />,
    );

    expect(screen.getByTestId("lookup-active-badge")).toHaveTextContent(
      "Active: 2026-05 · gen 2",
    );
    expect(screen.getByTestId("lookup-confirmed-ref")).toHaveTextContent(
      "Ref: DEMO-EMI-202605-001",
    );
    expect(screen.getByTestId("lookup-gen-1")).toHaveTextContent("discarded_stale");
    expect(screen.getByTestId("lookup-update-status-1")).toHaveTextContent(
      "update: suppressed (superseded_before_update)",
    );
    expect(screen.getByTestId("lookup-gen-2")).toHaveTextContent("completed");
    expect(screen.getByTestId("lookup-timeline")).toHaveTextContent(
      "Complaint confirmed · DEMO-EMI-202605-001",
    );

    fireEvent.click(screen.getByRole("button", { name: "Apply lookup timing" }));
    expect(onApply).toHaveBeenCalledTimes(1);
  });

  it("marks contextual update as stopped when playback is cancelled mid-update", () => {
    const events: CallEvent[] = [
      makeEvent(1, "session.started", {
        lookup: { lookup_delay_ms: 4000, slow_update_ms: 2000 },
      }),
      makeEvent(2, "lookup.started", {
        lookup_generation: 1,
        month: "2026-06",
        delay_ms: 4000,
        slow_update_ms: 2000,
      }),
      makeEvent(
        3,
        "lookup.update_sent",
        {
          lookup_generation: 1,
          month: "2026-06",
          text: "Checking your June EMI record, one moment.",
          playback_generation: 2,
        },
        { playback_generation: 2 },
      ),
      makeEvent(
        4,
        "playback.cancelled",
        {
          cancelled_generation: 2,
          reason: "takeover_stop:takeover_phrase_cue",
        },
        { source: "playback", playback_generation: 2 },
      ),
    ];

    render(
      <LookupPanel
        events={events}
        lookupDelayMs={4000}
        slowUpdateMs={2000}
        isCallActive={false}
        onChangeLookupDelayMs={vi.fn()}
        onChangeSlowUpdateMs={vi.fn()}
        onApplyLookupConfig={vi.fn()}
      />,
    );

    expect(screen.getByTestId("lookup-update-status-1")).toHaveTextContent(
      "update: stopped",
    );
    expect(screen.getByTestId("lookup-timeline")).toHaveTextContent(
      "Obsolete update stopped · June 2026",
    );
  });
});
