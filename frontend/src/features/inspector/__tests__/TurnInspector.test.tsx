import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  CallEvent,
  ObservabilityHealth,
  SessionDetailResponse,
  TurnWaterfallResponse,
} from "../../../contracts/protocol.ts";
import { TurnInspector } from "../TurnInspector.tsx";

const TRACE_T1 = "11112222333344445555666677778888";
const TRACE_T2 = "aaaabbbbccccddddeeeeffff00001111";
const PHOENIX_URL = "http://127.0.0.1:6006";

function makeEvent(overrides: Partial<CallEvent>): CallEvent {
  return {
    event_id: overrides.event_id ?? "evt_1",
    session_id: overrides.session_id ?? "sess_persisted_1",
    sequence: overrides.sequence ?? 1,
    turn_id: overrides.turn_id ?? "turn_0001",
    parent_event_id: overrides.parent_event_id ?? null,
    monotonic_offset_ms: overrides.monotonic_offset_ms ?? 50,
    wall_time_iso: overrides.wall_time_iso ?? "2026-12-23T12:00:00.050Z",
    source: overrides.source ?? "orchestrator",
    type: overrides.type ?? "turn.started",
    evidence_type: overrides.evidence_type ?? "observed",
    config_generation: 1,
    playback_generation: overrides.playback_generation ?? 0,
    language: overrides.language ?? null,
    trace_id: overrides.trace_id ?? TRACE_T1,
    span_id: overrides.span_id ?? `span_${overrides.event_id ?? "evt_1"}`,
    payload: overrides.payload ?? {},
  };
}

const SAMPLE_WATERFALL_T1: TurnWaterfallResponse = {
  session_id: "sess_persisted_1",
  turn_id: "turn_0001",
  trace_id: TRACE_T1,
  phoenix_trace_url: `${PHOENIX_URL}/redirects/traces/${TRACE_T1}`,
  export_status: "pending",
  export_attempts: 1,
  export_last_error: "URLError: Connection refused",
  exported_at_iso: null,
  first_offset_ms: 50,
  last_offset_ms: 305,
  total_duration_ms: 255,
  first_rendered_offset_ms: 205,
  evidence_counts: { observed: 4, inferred: 1, unavailable: 1 },
  unavailable_reasons: ["stt.final_unavailable"],
  spans: [
    {
      span_id: "root_t1",
      parent_span_id: null,
      trace_id: TRACE_T1,
      event_id: null,
      parent_event_id: null,
      sequence: 2,
      source: "orchestrator",
      type: "turn.root",
      label: "Turn turn_0001",
      openinference_kind: "CHAIN",
      otel_kind: 2,
      evidence_type: "observed",
      start_ms: 50,
      end_ms: 305,
      duration_ms: 255,
      start_time_unix_ns: 0,
      end_time_unix_ns: 0,
      playback_generation: 1,
      language: "hi-IN",
      is_root: true,
      is_first_rendered_marker: false,
      is_error: false,
      links: [],
      attributes: { "session.id": "sess_persisted_1" },
    },
    {
      span_id: "span_audio",
      parent_span_id: "root_t1",
      trace_id: TRACE_T1,
      event_id: "evt_audio",
      parent_event_id: null,
      sequence: 3,
      source: "audio",
      type: "turn.audio_started",
      label: "Inbound audio capture",
      openinference_kind: "CHAIN",
      otel_kind: 1,
      evidence_type: "observed",
      start_ms: 50,
      end_ms: 190,
      duration_ms: 140,
      start_time_unix_ns: 0,
      end_time_unix_ns: 0,
      playback_generation: 0,
      language: null,
      is_root: false,
      is_first_rendered_marker: false,
      is_error: false,
      links: [],
      attributes: { "caller_agent.payload": { sample_rate_hz: 16000 } },
    },
    {
      span_id: "span_partial",
      parent_span_id: "root_t1",
      trace_id: TRACE_T1,
      event_id: "evt_partial",
      parent_event_id: null,
      sequence: 4,
      source: "stt",
      type: "stt.partial",
      label: "STT partial",
      openinference_kind: "CHAIN",
      otel_kind: 3,
      evidence_type: "inferred",
      start_ms: 70,
      end_ms: 190,
      duration_ms: 120,
      start_time_unix_ns: 0,
      end_time_unix_ns: 0,
      playback_generation: 0,
      language: "hi-IN",
      is_root: false,
      is_first_rendered_marker: false,
      is_error: false,
      links: [],
      attributes: {
        "caller_agent.payload": {
          text: "My fake OTP is [REDACTED]",
          api_key: "[REDACTED]",
        },
      },
    },
    {
      span_id: "span_stt_final",
      parent_span_id: "root_t1",
      trace_id: TRACE_T1,
      event_id: "evt_final",
      parent_event_id: null,
      sequence: 5,
      source: "stt",
      type: "stt.final",
      label: "STT final (unavailable)",
      openinference_kind: "CHAIN",
      otel_kind: 3,
      evidence_type: "unavailable",
      start_ms: 50,
      end_ms: 190,
      duration_ms: 140,
      start_time_unix_ns: 0,
      end_time_unix_ns: 0,
      playback_generation: 0,
      language: null,
      is_root: false,
      is_first_rendered_marker: false,
      is_error: false,
      links: [],
      attributes: { "caller_agent.payload": { text: null, partials_available: false } },
    },
    {
      span_id: "span_pb",
      parent_span_id: "root_t1",
      trace_id: TRACE_T1,
      event_id: "evt_pb",
      parent_event_id: null,
      sequence: 6,
      source: "playback",
      type: "playback.started",
      label: "Playback (first rendered sample)",
      openinference_kind: "CHAIN",
      otel_kind: 1,
      evidence_type: "observed",
      start_ms: 205,
      end_ms: 305,
      duration_ms: 100,
      start_time_unix_ns: 0,
      end_time_unix_ns: 0,
      playback_generation: 1,
      language: null,
      is_root: false,
      is_first_rendered_marker: true,
      is_error: false,
      links: [],
      attributes: { "caller_agent.first_rendered_sample": true },
    },
  ],
};

const SAMPLE_SESSION_DETAIL: SessionDetailResponse = {
  session: {
    session_id: "sess_persisted_1",
    mode: "fixture",
    fixture_id: "canned-call-v1",
    started_at_iso: "2026-12-23T12:00:00.000Z",
    ended_at_iso: "2026-12-23T12:00:00.345Z",
    duration_ms: 345,
    event_count: 6,
    turn_count: 1,
    last_sequence: 6,
    audio_transient: true,
    status: "ended",
    phoenix_session_url: `${PHOENIX_URL}/redirects/sessions/sess_persisted_1`,
  },
  turns: [
    {
      turn_id: "turn_0001",
      session_id: "sess_persisted_1",
      trace_id: TRACE_T1,
      phoenix_trace_url: `${PHOENIX_URL}/redirects/traces/${TRACE_T1}`,
      export_status: "pending",
      export_attempts: 1,
      export_last_error: "URLError: Connection refused",
      first_offset_ms: 50,
      last_offset_ms: 305,
      duration_ms: 255,
      first_rendered_offset_ms: 205,
      event_count: 5,
      evidence_counts: { observed: 4, inferred: 1, unavailable: 1 },
      unavailable_reasons: ["stt.final_unavailable"],
      stt_preview: "May EMI check",
      reply_preview: "Simulated reply",
    },
  ],
  events: [
    makeEvent({ event_id: "evt_audio", sequence: 3, type: "turn.audio_started", source: "audio", monotonic_offset_ms: 50 }),
    makeEvent({ event_id: "evt_pb", sequence: 6, type: "playback.started", source: "playback", monotonic_offset_ms: 205 }),
  ],
};

let currentHealth: ObservabilityHealth;

beforeEach(() => {
  window.localStorage.clear();
  window.history.replaceState(null, "", "/");
  currentHealth = {
    status: "pending",
    collector_reachable: false,
    pending_count: 2,
    exported_count: 0,
    failed_count: 0,
    total_count: 2,
    last_exported_at_iso: null,
    last_error: "URLError: Connection refused",
    phoenix_ui_url: PHOENIX_URL,
    phoenix_project_url: `${PHOENIX_URL}/redirects/projects/caller-agent-local`,
    otlp_endpoint: `${PHOENIX_URL}/v1/traces`,
    project_name: "caller-agent-local",
    phoenix_installed: false,
    db_enabled: true,
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string | URL | Request) => {
      const url = String(input);
      if (url.includes("/api/observability/health")) {
        return { ok: true, status: 200, json: async () => currentHealth };
      }
      if (url.includes("/api/observability/sessions/sess_persisted_1/turns/turn_0001")) {
        return { ok: true, status: 200, json: async () => SAMPLE_WATERFALL_T1 };
      }
      if (url.includes("/api/observability/sessions/sess_persisted_1")) {
        return { ok: true, status: 200, json: async () => SAMPLE_SESSION_DETAIL };
      }
      if (url.includes("/api/observability/sessions")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ sessions: [SAMPLE_SESSION_DETAIL.session], db_enabled: true }),
        };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("TurnInspector", () => {
  it("renders Phoenix pending health, waterfall evidence badges, first rendered marker, and trace link", async () => {
    render(<TurnInspector liveEvents={[]} liveSessionId={null} isCallLive={false} />);

    await waitFor(() => {
      expect(screen.getByTestId("selected-trace-id")).toHaveTextContent(TRACE_T1);
      expect(screen.getByTestId("waterfall-span-stt.partial")).toBeInTheDocument();
    });

    expect(screen.getByTestId("phoenix-health-status")).toHaveTextContent("Phoenix: PENDING");
    expect(screen.getByTestId("phoenix-pending-count")).toHaveTextContent("Pending: 2");
    expect(screen.getByText(/arize-phoenix not installed offline/i)).toBeInTheDocument();
    expect(screen.getByTestId("waterfall-first-rendered")).toHaveTextContent("First rendered: 205.0 ms");
    expect(screen.getByTestId("unavailable-data-banner")).toHaveTextContent("stt.final_unavailable");

    const link = screen.getByTestId("phoenix-trace-link");
    expect(link).toHaveAttribute("href", `${PHOENIX_URL}/redirects/traces/${TRACE_T1}`);

    // Evidence badges distinct across spans.
    expect(screen.getByTestId("waterfall-span-stt.partial")).toHaveTextContent("inferred");
    expect(screen.getByTestId("waterfall-span-stt.final")).toHaveTextContent("unavailable");
    expect(screen.getByTestId("waterfall-span-playback.started")).toHaveTextContent("observed");
    expect(screen.getByTestId("waterfall-span-playback.started")).toHaveTextContent("1st sample");

    // Expand redacted span details.
    fireEvent.click(screen.getByTestId("waterfall-span-stt.partial"));
    expect(screen.getByTestId("span-detail-panel")).toHaveTextContent("[REDACTED]");
  });

  it("retains selected call, turn, and trace correlation across simulated browser reload", async () => {
    const first = render(<TurnInspector liveEvents={[]} liveSessionId={null} isCallLive={false} />);
    await waitFor(() => {
      expect(screen.getByTestId("selected-trace-id")).toHaveTextContent(TRACE_T1);
      expect(screen.getByTestId("waterfall-span-stt.partial")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("turn-item-turn_0001"));
    expect(window.location.search).toContain("inspectorSession=sess_persisted_1");
    expect(window.location.search).toContain("inspectorTurn=turn_0001");
    first.unmount();

    // Re-mount mimicking a full reload reading persisted URL/localStorage selection.
    render(<TurnInspector liveEvents={[]} liveSessionId={null} isCallLive={false} />);
    await waitFor(() => {
      expect(screen.getByTestId("selected-turn-id")).toHaveTextContent("turn_0001");
      expect(screen.getByTestId("selected-trace-id")).toHaveTextContent(TRACE_T1);
    });
    expect(screen.getByTestId("pin-turn-button")).toHaveAttribute("aria-pressed", "true");
  });

  it("keeps pinned turn stationary as new live events arrive and Jump to live catches up", async () => {
    const turn1Events = [
      makeEvent({
        event_id: "live_1",
        session_id: "sess_live_9",
        sequence: 1,
        turn_id: "turn_0001",
        trace_id: TRACE_T1,
        type: "turn.started",
        monotonic_offset_ms: 10,
      }),
      makeEvent({
        event_id: "live_2",
        session_id: "sess_live_9",
        sequence: 2,
        turn_id: "turn_0001",
        trace_id: TRACE_T1,
        type: "playback.started",
        source: "playback",
        monotonic_offset_ms: 80,
      }),
    ];

    const { rerender } = render(
      <TurnInspector liveEvents={turn1Events} liveSessionId="sess_live_9" isCallLive={true} />,
    );
    await waitFor(() => {
      expect(screen.getByTestId("selected-turn-id")).toHaveTextContent("turn_0001");
    });

    // Pin turn 1.
    fireEvent.click(screen.getByTestId("pin-turn-button"));
    expect(screen.getByTestId("pin-turn-button")).toHaveTextContent("Pinned");

    // New live turn 2 events arrive while pinned -> selection MUST NOT move.
    const turn2Events = [
      ...turn1Events,
      makeEvent({
        event_id: "live_3",
        session_id: "sess_live_9",
        sequence: 3,
        turn_id: "turn_0002",
        trace_id: TRACE_T2,
        type: "turn.started",
        monotonic_offset_ms: 200,
      }),
      makeEvent({
        event_id: "live_4",
        session_id: "sess_live_9",
        sequence: 4,
        turn_id: "turn_0002",
        trace_id: TRACE_T2,
        type: "llm.reply_text",
        source: "llm",
        monotonic_offset_ms: 240,
        payload: { text: "Checking May EMI" },
      }),
    ];
    rerender(
      <TurnInspector liveEvents={turn2Events} liveSessionId="sess_live_9" isCallLive={true} />,
    );

    expect(screen.getByTestId("selected-turn-id")).toHaveTextContent("turn_0001");
    expect(screen.getByTestId("selected-trace-id")).toHaveTextContent(TRACE_T1);
    expect(screen.getByTestId("unseen-live-count")).toHaveTextContent("2 new live events");

    // Jump to live unpins and jumps directly to turn 2.
    fireEvent.click(screen.getByTestId("jump-to-live-button"));
    await waitFor(() => {
      expect(screen.getByTestId("selected-turn-id")).toHaveTextContent("turn_0002");
      expect(screen.getByTestId("selected-trace-id")).toHaveTextContent(TRACE_T2);
    });
    expect(screen.queryByTestId("unseen-live-count")).not.toBeInTheDocument();
  });

  it("scrubs accidental secret and OTP values before rendering span details", async () => {
    const fakeSecret = "sk-ui-leak-9876543210abcdef";
    const fakeOtp = "654321";
    const dirtyEvents = [
      makeEvent({
        event_id: "dirty_1",
        session_id: "sess_live_sec",
        sequence: 1,
        turn_id: "turn_0001",
        trace_id: TRACE_T1,
        type: "turn.input_text",
        source: "client",
        payload: {
          text: `My fake OTP is ${fakeOtp} and key ${fakeSecret}`,
          api_key: fakeSecret,
          otp: fakeOtp,
        },
      }),
    ];

    const { container } = render(
      <TurnInspector liveEvents={dirtyEvents} liveSessionId="sess_live_sec" isCallLive={true} />,
    );
    await waitFor(() => {
      expect(screen.getByTestId("waterfall-span-turn.input_text")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("waterfall-span-turn.input_text"));
    expect(container.textContent).not.toContain(fakeSecret);
    expect(container.textContent).not.toContain(fakeOtp);
    expect(container.textContent).toContain("[REDACTED]");
  });

  it("displays healthy Phoenix status once collector is reachable and queue is empty", async () => {
    currentHealth = {
      ...currentHealth,
      status: "healthy",
      collector_reachable: true,
      pending_count: 0,
      exported_count: 2,
      last_error: null,
      phoenix_installed: true,
    };
    render(<TurnInspector liveEvents={[]} liveSessionId={null} isCallLive={false} />);
    await waitFor(() => {
      expect(screen.getByTestId("phoenix-health-status")).toHaveTextContent("Phoenix: HEALTHY");
      expect(screen.getByTestId("phoenix-pending-count")).toHaveTextContent("Pending: 0");
    });
  });

  it("maps Sprint 1 lookup, tool, turntaking, and interruption events cleanly in local waterfall", async () => {
    const sprintEvents = [
      makeEvent({
        event_id: "sp_1",
        session_id: "sess_s1",
        sequence: 1,
        turn_id: "turn_0003",
        type: "lookup.started",
        source: "orchestrator",
        monotonic_offset_ms: 100,
        payload: { lookup_generation: 2, month: "2026-05" },
      }),
      makeEvent({
        event_id: "sp_2",
        session_id: "sess_s1",
        sequence: 2,
        turn_id: "turn_0003",
        type: "lookup.completed",
        source: "orchestrator",
        monotonic_offset_ms: 500,
        payload: { lookup_generation: 2, month: "2026-05" },
      }),
      makeEvent({
        event_id: "sp_3",
        session_id: "sess_s1",
        sequence: 3,
        turn_id: "turn_0003",
        type: "tool.outcome",
        source: "llm",
        monotonic_offset_ms: 510,
        payload: { tool_name: "lookup_emi_record", status: "ok" },
      }),
      makeEvent({
        event_id: "sp_4",
        session_id: "sess_s1",
        sequence: 4,
        turn_id: "turn_0003",
        type: "turntaking.decision",
        source: "orchestrator",
        evidence_type: "inferred",
        monotonic_offset_ms: 520,
        payload: { decision: "commit_turn" },
      }),
      makeEvent({
        event_id: "sp_5",
        session_id: "sess_s1",
        sequence: 5,
        turn_id: "turn_0003",
        type: "interruption.takeover",
        source: "orchestrator",
        monotonic_offset_ms: 530,
        payload: { decision: "takeover_stop" },
      }),
    ];

    render(<TurnInspector liveEvents={sprintEvents} liveSessionId="sess_s1" isCallLive={true} />);
    await waitFor(() => {
      expect(screen.getByTestId("waterfall-span-lookup.started")).toBeInTheDocument();
    });
    expect(screen.getByTestId("waterfall-span-lookup.started")).toHaveTextContent(
      "Lookup started (2026-05 gen 2)",
    );
    expect(screen.getByTestId("waterfall-span-lookup.started")).toHaveTextContent("400.0 ms");
    expect(screen.getByTestId("waterfall-span-tool.outcome")).toHaveTextContent(
      "Tool: lookup_emi_record (ok)",
    );
    expect(screen.getByTestId("waterfall-span-tool.outcome")).toHaveTextContent("TOOL");
    expect(screen.getByTestId("waterfall-span-turntaking.decision")).toHaveTextContent(
      "Turn-taking: commit_turn",
    );
    expect(screen.getByTestId("waterfall-span-interruption.takeover")).toHaveTextContent(
      "Takeover interruption (playback stopped)",
    );
  });
});
