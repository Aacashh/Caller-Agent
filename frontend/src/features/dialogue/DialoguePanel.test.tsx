import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CallEvent } from "../../contracts/protocol.ts";
import { DialoguePanel } from "./DialoguePanel.tsx";
import { createDialogueWsFactory } from "./dialogueWsFactory.ts";

function makeEvent(overrides: Partial<CallEvent>): CallEvent {
  return {
    event_id: overrides.event_id ?? "evt_1",
    session_id: overrides.session_id ?? "sess_1",
    sequence: overrides.sequence ?? 1,
    turn_id: overrides.turn_id ?? "turn_0001",
    parent_event_id: null,
    monotonic_offset_ms: overrides.monotonic_offset_ms ?? 10,
    wall_time_iso: "2026-12-23T12:00:00.000Z",
    source: overrides.source ?? "llm",
    type: overrides.type ?? "llm.reply_text",
    evidence_type: "observed",
    config_generation: 1,
    playback_generation: 0,
    language: overrides.language ?? "en-IN",
    trace_id: null,
    span_id: null,
    payload: overrides.payload ?? {},
  };
}

describe("DialoguePanel", () => {
  it("submits a text turn when live and displays blocked Sarvam credential notice", () => {
    const onSendTextTurn = vi.fn();
    render(
      <DialoguePanel
        events={[]}
        phase="live"
        activeSessionId="sess_1"
        dialogueProviders={[]}
        selectedProvider="sarvam-105b-conversations"
        selectedFixtureId="velora-emi-may-june-v1"
        onSelectProvider={vi.fn()}
        onSelectFixtureId={vi.fn()}
        onSendTextTurn={onSendTextTurn}
      />,
    );

    expect(screen.getByTestId("dialogue-provider-blocker")).toHaveTextContent(
      /Sarvam backend credential missing.*Mistral credentials cannot authenticate Sarvam/i,
    );
    const input = screen.getByTestId("dialogue-text-input");
    fireEvent.change(input, { target: { value: "My May EMI was debited" } });
    fireEvent.click(screen.getByRole("button", { name: "Send Text Turn" }));
    expect(onSendTextTurn).toHaveBeenCalledWith("My May EMI was debited");
  });

  it("displays redacted tool outcomes, active month, prompt version, and reference only after confirmation", () => {
    const events: CallEvent[] = [
      makeEvent({
        event_id: "evt_tool_blocked",
        sequence: 1,
        source: "policy",
        type: "tool.outcome",
        payload: {
          tool_name: "lookup_emi_record",
          status: "denied",
          guardrail_blocked: true,
          reason: "verification_required",
          active_month: null,
          action_id: null,
          confirmed_demo_reference: null,
          write_performed: false,
          reconciled_existing: false,
        },
      }),
      makeEvent({
        event_id: "evt_pending",
        sequence: 2,
        source: "llm",
        type: "llm.reply_text",
        payload: {
          text: "Complaint is pending.",
          prompt_version: "emi-support-v1",
          active_month: "2026-05",
          active_branch: "complaint_confirmed",
          verification_status: "verified",
          action_id: "act_sess1_202605_01",
          confirmed_demo_reference: null,
        },
      }),
    ];

    const { rerender } = render(
      <DialoguePanel
        events={events}
        phase="live"
        activeSessionId="sess_1"
        dialogueProviders={[]}
        selectedProvider="scripted-emi-local"
        selectedFixtureId="velora-emi-may-june-v1"
        onSelectProvider={vi.fn()}
        onSelectFixtureId={vi.fn()}
        onSendTextTurn={vi.fn()}
      />,
    );

    expect(screen.getByTestId("dialogue-prompt-version")).toHaveTextContent("emi-support-v1");
    expect(screen.getByTestId("dialogue-active-month")).toHaveTextContent("2026-05");
    expect(screen.getByTestId("dialogue-action-id")).toHaveTextContent("act_sess1_202605_01");
    expect(screen.getByTestId("dialogue-confirmed-ref")).toHaveTextContent("None confirmed yet");
    expect(screen.getByTestId("dialogue-tool-outcomes")).toHaveTextContent("BLOCKED: denied");

    const confirmedEvents: CallEvent[] = [
      ...events,
      makeEvent({
        event_id: "evt_tool_ok",
        sequence: 3,
        source: "llm",
        type: "tool.outcome",
        payload: {
          tool_name: "reconcile_or_create_complaint",
          status: "confirmed",
          guardrail_blocked: false,
          reason: "reconciled_by_action_id",
          active_month: "2026-05",
          action_id: "act_sess1_202605_01",
          confirmed_demo_reference: "DEMO-EMI-202605-001",
          write_performed: false,
          reconciled_existing: true,
        },
      }),
      makeEvent({
        event_id: "evt_confirmed",
        sequence: 4,
        source: "llm",
        type: "llm.reply_text",
        payload: {
          text: "Your simulated complaint is confirmed: DEMO-EMI-202605-001.",
          prompt_version: "emi-support-v1",
          active_month: "2026-05",
          active_branch: "complaint_confirmed",
          verification_status: "verified",
          action_id: "act_sess1_202605_01",
          confirmed_demo_reference: "DEMO-EMI-202605-001",
        },
      }),
    ];

    rerender(
      <DialoguePanel
        events={confirmedEvents}
        phase="live"
        activeSessionId="sess_1"
        dialogueProviders={[]}
        selectedProvider="scripted-emi-local"
        selectedFixtureId="velora-emi-may-june-v1"
        onSelectProvider={vi.fn()}
        onSelectFixtureId={vi.fn()}
        onSendTextTurn={vi.fn()}
      />,
    );

    expect(screen.getByTestId("dialogue-confirmed-ref")).toHaveTextContent("DEMO-EMI-202605-001");
    expect(screen.getByTestId("message-confirmed-ref")).toHaveTextContent("DEMO-EMI-202605-001");
    expect(screen.getByTestId("dialogue-tool-outcomes")).toHaveTextContent("reconciled: yes");
  });

  it("injects explicit llm provider and fixture_id only when non-default", () => {
    expect(createDialogueWsFactory("canned-local", "velora-emi-may-june-v1")).toBeUndefined();

    const sent: string[] = [];
    class FakeWS {
      send(data: string) {
        sent.push(data);
      }
    }
    vi.stubGlobal("WebSocket", FakeWS);
    try {
      const factory = createDialogueWsFactory("scripted-emi-local", "velora-emi-lost-ack-v1");
      expect(factory).toBeDefined();
      const ws = factory!("ws://127.0.0.1:8000/ws/call");
      ws.send(JSON.stringify({ type: "session.start", mode: "live", recording_consent: false }));
      ws.send(JSON.stringify({ type: "turn.text", text: "hi" }));
      expect(JSON.parse(sent[0]!)).toMatchObject({
        type: "session.start",
        fixture_id: "velora-emi-lost-ack-v1",
        providers: { llm: "scripted-emi-local", turn_mode: "manual_test" },
      });
      expect(JSON.parse(sent[1]!)).toEqual({ type: "turn.text", text: "hi" });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
