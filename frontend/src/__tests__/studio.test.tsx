import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import workletSource from "../../public/pcm-worklet-processor.js?raw";
import type { CallEvent } from "../contracts/protocol.ts";
import { LangGraphFlow } from "../features/studio/LangGraphFlow.tsx";
import { LiveCallTab } from "../features/studio/LiveCallTab.tsx";
import { SystemDesignTab } from "../features/studio/SystemDesignTab.tsx";
import { TraceHistoryTab } from "../features/studio/TraceHistoryTab.tsx";
import { CallSessionPanel } from "../features/studio/CallSessionPanel.tsx";
import { INITIAL_PLAYBACK } from "../features/playback/playbackTiming.ts";
import { INITIAL_TRANSCRIPT_STATE } from "../features/transcript/transcriptReducer.ts";
import { fetchKnowledgeCatalog } from "../features/studio/studioApi.ts";
import {
  buildLangGraphState,
  computeLiveSessionCost,
  formatDuration,
  formatInr,
} from "../features/studio/studioUtils.ts";
import { App } from "../App.tsx";

function makeEvent(overrides: Partial<CallEvent>): CallEvent {
  return {
    event_id: overrides.event_id ?? "evt_1",
    session_id: overrides.session_id ?? "sess_test",
    sequence: overrides.sequence ?? 1,
    turn_id: overrides.turn_id ?? "turn_0001",
    parent_event_id: overrides.parent_event_id ?? null,
    monotonic_offset_ms: overrides.monotonic_offset_ms ?? 100,
    wall_time_iso: overrides.wall_time_iso ?? "2026-12-26T10:00:00.000Z",
    source: overrides.source ?? "orchestrator",
    type: overrides.type ?? "turn.started",
    evidence_type: overrides.evidence_type ?? "observed",
    config_generation: 1,
    playback_generation: overrides.playback_generation ?? 0,
    language: overrides.language ?? "en-IN",
    trace_id: null,
    span_id: null,
    payload: overrides.payload ?? {},
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Studio cost & formatting utilities", () => {
  it("keeps mixed currencies separate and uses measured timings even after switching presets", () => {
    const events = [
      makeEvent({ type: "session.started", payload: { providers: {
        stt: "saaras-v4", llm: "mistral-5-0-flash", tts: "voxtral-mini-tts-3-1",
      } } }),
      makeEvent({ type: "stt.final", payload: { billable_audio_ms: 60000, finalize_ms: 72 } }),
      makeEvent({ type: "llm.reply_text", payload: {
        llm_usage: { prompt: 1000000, cached: 200000, completion: 500000 }, dialogue_ms: 415,
      } }),
      makeEvent({ type: "tts.requested", payload: { char_count: 1000 } }),
      makeEvent({ type: "tts.first_audio_received", payload: { ttfa_ms: 180 } }),
      ...[780, 820].map(ms => makeEvent({ type: "playback.started", payload: { speech_end_to_first_rendered_audio_ms: ms } })),
    ];
    const cost = computeLiveSessionCost(events, { presetId: "in-fixture-offline" });
    expect(cost.totalCostInr).toBeCloseTo(.49);
    expect(cost.totalCostUsd).toBeCloseTo(.486, 6);
    expect(cost.latency).toEqual({ stt: 72, llm: 415, tts: 180, playback: 800 });
  });

  it("computes ₹0.00 for offline fixture runs", () => {
    const events: CallEvent[] = [
      makeEvent({
        type: "stt.final",
        source: "stt",
        payload: { text: "My May EMI was debited", stt_billable_ms: 60000 },
      }),
      makeEvent({
        type: "tts.requested",
        source: "tts",
        payload: { text: "Checking your account now.", char_count: 1000, provider: "fixture-bulbul-v4" },
      }),
    ];
    const cost = computeLiveSessionCost(events, {
      presetId: "in-fixture-offline",
      stt: "fixture-saaras-v4",
      llm: "scripted-emi-local",
      tts: "fixture-bulbul-v4",
    });
    expect(cost.isFixtureZeroCost).toBe(true);
    expect(cost.totalCostInr).toBe(0);
  });

  it("computes exact INR spend using Sarvam live rate card", () => {
    const events: CallEvent[] = [
      makeEvent({
        type: "stt.final",
        source: "stt",
        payload: { text: "Meri May EMI check karo", stt_billable_ms: 60000 },
      }),
      makeEvent({
        type: "llm.reply_text",
        source: "llm",
        payload: {
          text: "Checking May EMI.",
          provider: "sarvam-105b-conversations",
          llm_usage: { prompt_tokens: 1_000_000, completion_tokens: 1_000_000 },
        },
      }),
      makeEvent({
        type: "tts.requested",
        source: "tts",
        payload: { text: "A", tts_char_count: 1000, provider: "bulbul-v4-flash" },
      }),
    ];
    const cost = computeLiveSessionCost(events, {
      presetId: "in-sarvam-live",
      stt: "saaras-v4",
      llm: "sarvam-105b-conversations",
      tts: "bulbul-v4-flash",
    });
    expect(cost.isFixtureZeroCost).toBe(false);
    expect(cost.sttCostInr).toBeCloseTo(0.49, 4);
    expect(cost.llmCostInr).toBeCloseTo(35.0, 4);
    expect(cost.ttsCostInr).toBeCloseTo(2.0, 4);
    expect(cost.totalCostInr).toBeCloseTo(37.49, 4);
    expect(formatInr(0.01234, 4)).toBe("₹0.0123");
    expect(formatDuration(125000)).toBe("02:05");
  });

  it("parses backend llm_usage { prompt, completion }, billable_audio_ms, and top-level preset_id", () => {
    const events: CallEvent[] = [
      makeEvent({
        event_id: "s1",
        type: "session.started",
        source: "orchestrator",
        payload: { preset_id: "in-sarvam-live" },
      }),
      makeEvent({
        event_id: "e_stt",
        type: "stt.final",
        source: "stt",
        payload: { text: "Hello", billable_audio_ms: 30000 },
      }),
      makeEvent({
        event_id: "e_llm",
        type: "llm.reply_text",
        source: "llm",
        payload: {
          text: "Hi there!",
          llm_usage: { prompt: 500_000, completion: 200_000, total: 700_000, usage_source: "provider_reported" },
        },
      }),
    ];
    const cost = computeLiveSessionCost(events);
    expect(cost.isFixtureZeroCost).toBe(false);
    expect(cost.sttBillableMs).toBe(30000);
    expect(cost.sttCostInr).toBeCloseTo(0.245, 4);
    expect(cost.llmPromptTokens).toBe(500_000);
    expect(cost.llmCompletionTokens).toBe(200_000);
    expect(cost.llmCostInr).toBeCloseTo(10.0, 4);
    expect(cost.totalCostInr).toBeCloseTo(10.245, 4);
  });
});

describe("LiveCallTab deduplication and guardrail normalization", () => {
  it("deduplicates turn.input_text and stt.final caller bubbles for the same turn_id", () => {
    const events: CallEvent[] = [
      makeEvent({
        event_id: "in_1",
        sequence: 1,
        turn_id: "turn_0001",
        type: "turn.input_text",
        source: "client",
        payload: { text: "My June EMI was debited" },
      }),
      makeEvent({
        event_id: "stt_1",
        sequence: 2,
        turn_id: "turn_0001",
        type: "stt.final",
        source: "stt",
        payload: { text: "My June EMI was debited" },
      }),
    ];

    const call = (events: CallEvent[]) => (
      <LiveCallTab
        phase="live"
        sessionId="sess_test"
        callsCompleted={0}
        activeTurnId={null}
        events={events}
        transcript={INITIAL_TRANSCRIPT_STATE}
        playback={INITIAL_PLAYBACK}
        inputLevel={0}
        outputLevel={0}
        elapsedMs={1000}
        isProviderLive={false}
        pipelinePicker={null}
        stageControls={null}
        callMetrics={null}
        startBlocked={false}
        dialogueFixtureId="velora-emi-may-june-v1"
        turnMode="shared_vad"
        completeSilenceMs={450}
        unfinishedSilenceMs={1200}
        lookupDelayMs={0}
        micError={null}
        sessionRejectedMsg={null}
        errorBanner={null}
        onChangeDialogueFixtureId={vi.fn()}
        onChangeTurnMode={vi.fn()}
        onChangeCompleteSilenceMs={vi.fn()}
        onChangeUnfinishedSilenceMs={vi.fn()}
        onChangeLookupDelayMs={vi.fn()}
        onApplyLiveSettings={vi.fn()}
        onStartCall={vi.fn()}
        onHangUp={vi.fn()}
        onStopPlayback={vi.fn()}
        onStartTurn={vi.fn()}
        onEndTurn={vi.fn()}
        onSendTextTurn={vi.fn()}
        onSaveTrace={vi.fn()}
        onDismissMicError={vi.fn()}
      />
    );
    const { rerender } = render(call(events));

    expect(
      screen.getAllByText("My June EMI was debited", { selector: "p.bubble-text" }),
    ).toHaveLength(1);
    expect(screen.getByText("1 message")).toBeInTheDocument();

    const partial = makeEvent({ event_id: "speech", sequence: 3, turn_id: "turn_0001",
      type: "tts.requested", source: "tts", payload: { streaming_reply: true, spoken_text: "Hello there." } });
    rerender(call([...events, partial]));
    expect(screen.getByText("Hello there.")).toBeInTheDocument();
    const final = makeEvent({ event_id: "final", sequence: 4, turn_id: "turn_0001",
      type: "llm.reply_text", source: "llm", payload: { text: "Hello there. How can I help?" } });
    rerender(call([...events, partial, final]));
    expect(screen.queryByText("Hello there.")).toBeNull();
    expect(screen.getByText("Hello there. How can I help?")).toBeInTheDocument();
  });

  it("normalizes backend guardrail enforcement/module fields when mechanism/guarantee are absent", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          version: "velora-demo-v1",
          entity: { legal_name: "Velora Finserve (fictional)" },
          topics: {},
          conflicts: [],
          sources: [],
          guardrails: [
            {
              id: "G1",
              title: "Credential Isolation",
              layer: "Config",
              enforcement: "Keys stay server-side only.",
              module: "backend/app/config.py",
            },
          ],
        }),
      }),
    );

    const { catalog, live } = await fetchKnowledgeCatalog();
    expect(live).toBe(true);
    expect(catalog.guardrails[0].mechanism).toBe("Keys stay server-side only.");
    expect(catalog.guardrails[0].guarantee).toBe("Enforced in backend/app/config.py");
  });
});

describe("CallSessionPanel states and controls", () => {
  const baseProps = {
    sessionId: "sess_orb_1",
    callsCompleted: 0,
    hasActiveTurn: false,
    inputLevel: 0,
    outputLevel: 0,
    turnMode: "shared_vad" as const,
    completeSilenceMs: 450,
    unfinishedSilenceMs: 1200,
    latestDecision: "commit_turn",
    elapsedMs: 12000,
    startBlocked: false,
    callMetrics: <span>Call metrics</span>,
    canSaveTrace: false,
    hasMicError: false,
    onStartCall: vi.fn(),
    onHangUp: vi.fn(),
    onStopPlayback: vi.fn(),
    onStartTurn: vi.fn(),
    onEndTurn: vi.fn(),
    onSaveTrace: vi.fn(),
  };

  it("renders idle, listening, thinking, and speaking visual states", () => {
    const { rerender } = render(
      <CallSessionPanel {...baseProps} phase="idle" playbackStatus="idle" />,
    );
    expect(screen.getByText("Ready for a test call")).toBeInTheDocument();
    expect(screen.getByText("Call metrics")).toBeInTheDocument();
    rerender(<CallSessionPanel {...baseProps} phase="idle" playbackStatus="idle" startBlocked />);
    expect(screen.getByRole("button", { name: "Start Call" })).toBeDisabled();
    rerender(<CallSessionPanel {...baseProps} phase="live" playbackStatus="idle" inputLevel={0.4} />);
    expect(screen.getByText("Caller speaking")).toBeInTheDocument();
    rerender(<CallSessionPanel {...baseProps} phase="live" playbackStatus="idle" hasActiveTurn />);
    expect(screen.getByText("Processing turn")).toBeInTheDocument();
    rerender(<CallSessionPanel {...baseProps} phase="live" playbackStatus="playing" outputLevel={0.5} />);
    expect(screen.getByText("Assistant speaking")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop AI" }));
    expect(baseProps.onStopPlayback).toHaveBeenCalledOnce();
  });
});

describe("LangGraphFlow branching and superseded lookup tracking", () => {
  it("tracks tool outcomes, superseded months, and turn detail inspection", () => {
    const events: CallEvent[] = [
      makeEvent({
        event_id: "e1",
        sequence: 1,
        turn_id: "turn_0001",
        type: "stt.final",
        source: "stt",
        payload: { text: "My June EMI was debited" },
      }),
      makeEvent({
        event_id: "e2",
        sequence: 2,
        turn_id: "turn_0001",
        type: "lookup.superseded",
        source: "orchestrator",
        payload: { superseded_month: "2026-06", new_month: "2026-05" },
      }),
      makeEvent({
        event_id: "e3",
        sequence: 3,
        turn_id: "turn_0001",
        type: "tool.outcome",
        source: "llm",
        payload: {
          tool_name: "reconcile_or_create_complaint",
          status: "complaint_confirmed",
          active_month: "2026-05",
          confirmed_demo_reference: "DEMO-EMI-202605-001",
          guardrail_blocked: false,
        },
      }),
      makeEvent({
        event_id: "e4",
        sequence: 4,
        turn_id: "turn_0001",
        type: "llm.reply_text",
        source: "llm",
        payload: {
          text: "Complaint confirmed with DEMO-EMI-202605-001.",
          active_branch: "complaint_confirmed",
          confirmed_demo_reference: "DEMO-EMI-202605-001",
        },
      }),
    ];

    const state = buildLangGraphState(events, null, false, "idle", false);
    expect(state.nodes.lookup_node.superseded).toBe(true);
    expect(state.nodes.complaint_node.status).toBe("ok");
    expect(state.confirmedReference).toBe("DEMO-EMI-202605-001");

    render(
      <LangGraphFlow
        events={events}
        activeTurnId={null}
        isCallLive={false}
        playbackStatus="idle"
        isProviderLive={false}
      />,
    );
    expect(screen.getByText("DEMO-EMI-202605-001")).toBeInTheDocument();
    expect(screen.getByText(/Superseded: 2026-06/)).toBeInTheDocument();
    expect(screen.getByTestId("lg-turn-detail")).toBeInTheDocument();
    expect(screen.getByText("reconcile_or_create_complaint")).toBeInTheDocument();

    // Clicking a node shows its detail drawer
    fireEvent.click(screen.getByTestId("lg-node-lookup_node"));
    expect(screen.getByTestId("lg-node-detail")).toBeInTheDocument();
    expect(screen.getByText(/Superseded 2026-06/)).toBeInTheDocument();
  });
});

describe("TraceHistoryTab and SystemDesignTab", () => {
  it("renders summary strip and persisted sessions in TraceHistoryTab", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation(async (url: string) => {
        if (url.includes("/api/observability/sessions?")) {
          return {
            ok: true,
            json: async () => ({
              db_enabled: true,
              trace_log_path: "backend/data/call_traces.jsonl",
              overall_summary: {
                total_calls: 2,
                live_calls: 1,
                fixture_calls: 1,
                total_turns: 6,
                total_duration_ms: 95000,
                total_stt_billable_ms: 40000,
                total_llm_tokens: 1850,
                total_tts_chars: 420,
                total_cost_inr: 1.245,
                currency: "INR",
              },
              sessions: [
                {
                  session_id: "sess_hist_1",
                  mode: "live",
                  run_kind: "live",
                  fixture_id: null,
                  started_at_iso: "2026-12-26T08:00:00Z",
                  ended_at_iso: "2026-12-26T08:01:35Z",
                  duration_ms: 95000,
                  event_count: 18,
                  turn_count: 4,
                  last_sequence: 18,
                  audio_transient: true,
                  status: "ended",
                  phoenix_session_url: "http://127.0.0.1:6006",
                  usage_summary: {
                    run_kind: "live",
                    cost_inr: { stt: 0.3, llm: 0.1, tts: 0.845, total: 1.245 },
                  },
                },
              ],
            }),
          };
        }
        return { ok: false, json: async () => ({}) };
      }),
    );

    render(<TraceHistoryTab liveEvents={[]} liveSessionId={null} />);
    await waitFor(() => {
      expect(screen.getByText("sess_hist_1")).toBeInTheDocument();
    });
    expect(screen.getAllByText("₹1.25").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole("button", { name: "Export All Traces (JSON)" })).toBeInTheDocument();
  });

  it("renders 6 layers, 7 guardrails, and live /api/knowledge data in SystemDesignTab", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          version: "velora-demo-v1",
          captured_date: "2026-12-26",
          entity: {
            legal_name: "Velora Finserve (fictional)",
            rbi_registration: "N-13.00001",
            website: "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md",
            grievance_officer: {
              email: "grievanceredressal@velorafinserve.example",
            },
            rbi_ombudsman_url: "https://cms.rbi.org.in",
          },
          topics: {
            emi_reconciliation: {
              topic: "emi_reconciliation",
              title: "EMI Reconciliation Rules",
              business_rules: ["Do not pay again while debit is under reconciliation."],
            },
          },
          conflicts: [],
          sources: [{ title: "Velora Finserve", url: "https://github.com/Aacashh/Caller-Agent/blob/main/docs/velora-finserve/business-rules.md" }],
          guardrails: [],
        }),
      }),
    );

    render(<SystemDesignTab />);
    await waitFor(() => {
      expect(screen.getByText("Backend catalog")).toBeInTheDocument();
    });
    expect(screen.getByText("Velora Finserve (fictional)")).toBeInTheDocument();
    expect(screen.getByText("Verification Gate")).toBeInTheDocument();
    expect(screen.getByText("Loopback & Transient Audio")).toBeInTheDocument();
    expect(screen.getByText("Call architecture")).toBeInTheDocument();
  });

  it("switches smoothly across all 3 studio tabs inside App", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          status: "ok",
          mode: "local",
          audio_transient: true,
          active_session: false,
          allowed_origins: ["http://127.0.0.1:5173"],
          providers: {
            mistral_key_present: false,
            sarvam_key_present: true,
            external_calls_enabled: false,
            mistral_authorizes_sarvam: false,
          },
        }),
      }),
    );

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Backend OK")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("tab", { name: "Trace History" }));
    expect(screen.getByTestId("trace-history-tab")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "System Design" }));
    expect(screen.getByTestId("system-design-tab")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Live Call" }));
    expect(screen.getByTestId("call-session-panel")).toBeInTheDocument();
  });
});

describe("pcm-duplex-processor RMS audio-level metering", () => {
  it("posts audio-level messages while capturing and resets to 0 on silence", () => {
    const posted: Array<Record<string, unknown>> = [];
    let ProcessorCtor: (new (options: Record<string, unknown>) => {
      port: { onmessage: ((ev: { data: Record<string, unknown> }) => void) | null };
      process: (inputs: Float32Array[][], outputs: Float32Array[][]) => boolean;
    }) | null = null;

    class BaseAudioWorkletProcessor {
      port = {
        onmessage: null,
        postMessage: (msg: Record<string, unknown>) => posted.push(msg),
      };
    }

    const factory = new Function(
      "AudioWorkletProcessor",
      "sampleRate",
      "registerProcessor",
      workletSource,
    );
    factory(BaseAudioWorkletProcessor, 16000, (_n: string, ctor: typeof ProcessorCtor) => {
      ProcessorCtor = ctor;
    });

    const proc = new ProcessorCtor!({ processorOptions: { targetSampleRate: 16000, frameSamples: 320 } });
    proc.port.onmessage?.({ data: { type: "set-capturing", capturing: true } });

    const block = new Float32Array(128).fill(0.5);
    for (let i = 0; i < 8; i += 1) {
      proc.process([[block]], [[new Float32Array(128)]]);
    }
    const activeLevels = posted.filter((m) => m.type === "audio-level" && Number(m.inputRms) > 0.3);
    expect(activeLevels.length).toBeGreaterThanOrEqual(1);

    proc.port.onmessage?.({ data: { type: "set-capturing", capturing: false } });
    proc.process([[]], [[new Float32Array(128)]]);
    const finalZero = posted.filter((m) => m.type === "audio-level" && m.inputRms === 0 && m.outputRms === 0);
    expect(finalZero.length).toBeGreaterThanOrEqual(1);
  });
});
