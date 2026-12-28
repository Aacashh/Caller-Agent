import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CallEvent } from "../../../contracts/protocol.ts";
import { TurnTakingPanel } from "../TurnTakingPanel.tsx";
import {
  deriveTurnTakingSummary,
  type TurnTakingBenchmarkResponse,
  type TurnTakingStatusResponse,
} from "../turntakingTypes.ts";

const STATUS_FALLBACK: TurnTakingStatusResponse = {
  supported_turn_modes: ["manual_test", "shared_vad"],
  unsupported_turn_modes: ["provider_native"],
  default_complete_silence_ms: 450,
  default_unfinished_silence_ms: 1200,
  default_backchannel_max_ms: 650,
  signal_source: "local_energy_vad_fallback",
  silero_available: false,
  unavailable_signals: ["silero_vad_onnx"],
  detail: "Offline Silero VAD unavailable; using deterministic local fallback.",
};

const BENCHMARK_SAMPLE: TurnTakingBenchmarkResponse = {
  evidence_kind: "fixture_sample",
  total_trials: 6,
  sample_qualifies_full_benchmark: false,
  full_benchmark_required: {
    total_trials: 360,
    interruptions_per_default: 60,
    acknowledgments_per_default: 60,
    per_language_each: 20,
  },
  qualification_note: "Sprint sample does NOT qualify full 360-trial benchmark.",
  interruption_gate: {
    metric: "onset_to_stop_ms",
    goal_p95_ms: 300,
    count: 3,
    measured_count: 3,
    missed_stop_count: 0,
    p50_ms: 140,
    p95_ms: 150,
    max_ms: 150,
    meets_goal_on_sample: true,
    by_language: { EN: 1, HI: 1, HX: 1 },
  },
  acknowledgment_gate: {
    metric: "false_stop_rate",
    goal_max_rate: 0.05,
    count: 3,
    false_stop_count: 0,
    false_stop_rate: 0,
    meets_goal_on_sample: true,
    by_language: { EN: 1, HI: 1, HX: 1 },
  },
  ordinary_response_latency: {
    metric: "speech_end_to_first_rendered_audio_ms",
    count: 0,
    p50_ms: null,
    p95_ms: null,
    note: "Strictly separated from onset_to_stop_ms.",
  },
  examples: [],
};

function makeEvent(overrides: Partial<CallEvent>): CallEvent {
  return {
    event_id: "evt_1",
    session_id: "sess_1",
    sequence: 1,
    turn_id: "turn_0001",
    parent_event_id: null,
    monotonic_offset_ms: 100,
    wall_time_iso: "2026-12-23T12:00:00.000Z",
    source: "orchestrator",
    type: "turntaking.decision",
    evidence_type: "inferred",
    config_generation: 1,
    playback_generation: 1,
    language: "en-IN",
    trace_id: null,
    span_id: null,
    payload: {},
    ...overrides,
  };
}

describe("TurnTakingPanel", () => {
  it("renders controls, fallback signal warning, non-qualifying benchmark note, and decision log", () => {
    const events: CallEvent[] = [
      makeEvent({
        event_id: "evt_s",
        sequence: 1,
        type: "session.started",
        payload: {
          turntaking: {
            turn_mode: "shared_vad",
            complete_silence_ms: 450,
            unfinished_silence_ms: 1200,
            backchannel_max_ms: 650,
            signal_source: "local_energy_vad_fallback",
            silero_available: false,
            unavailable_signals: ["silero_vad_onnx"],
          },
        },
      }),
      makeEvent({
        event_id: "evt_pb",
        sequence: 2,
        source: "playback",
        type: "playback.started",
        payload: { speech_end_to_first_rendered_audio_ms: 820 },
      }),
      makeEvent({
        event_id: "evt_bc",
        sequence: 3,
        type: "interruption.backchannel",
        payload: {
          decision: "backchannel_continue",
          reason: "short_backchannel_acknowledgment",
          onset_ms: 1200,
          applied_threshold_ms: 650,
          transcript: "haan",
          speech_duration_ms: 260,
          signal_source: "local_energy_vad_fallback",
          unavailable_signals: ["silero_vad_onnx"],
          evidence: { matched_cue: "haan" },
        },
      }),
      makeEvent({
        event_id: "evt_tk",
        sequence: 4,
        type: "interruption.takeover",
        payload: {
          decision: "takeover_stop",
          reason: "takeover_token_cue",
          onset_ms: 2000,
          playback_stop_ms: 2110,
          onset_to_stop_ms: 110,
          applied_threshold_ms: 650,
          cancelled_generation: 1,
          transcript: "Haan nahi, May wali EMI",
          speech_duration_ms: 780,
          signal_source: "local_energy_vad_fallback",
          unavailable_signals: ["silero_vad_onnx"],
          evidence: { matched_cue: "nahi" },
          truncation: {
            heard_text: "Thank you for verifying.",
            unheard_tail: "Should I file complaint REF123?",
            truncation_certainty: "estimated",
            clarification_needed: true,
            clarification_note: "Unheard tail excluded from history.",
          },
        },
      }),
    ];

    const onChangeMode = vi.fn();
    const onChangeComplete = vi.fn();
    const onChangeUnfinished = vi.fn();
    const onApply = vi.fn();

    render(
      <TurnTakingPanel
        events={events}
        turnMode="shared_vad"
        completeSilenceMs={450}
        unfinishedSilenceMs={1200}
        isCallActive={false}
        status={STATUS_FALLBACK}
        benchmark={BENCHMARK_SAMPLE}
        onChangeTurnMode={onChangeMode}
        onChangeCompleteSilenceMs={onChangeComplete}
        onChangeUnfinishedSilenceMs={onChangeUnfinished}
        onApplyLiveConfig={onApply}
      />,
    );

    expect(screen.getByTestId("vad-signal-source")).toHaveTextContent("local_energy_vad_fallback");
    expect(screen.getByTestId("vad-unavailable-banner")).toHaveTextContent("silero_vad_onnx");
    expect(screen.getByTestId("benchmark-qualification-note")).toHaveTextContent(
      "does NOT qualify the full 360-trial speech benchmark",
    );
    expect(screen.getByTestId("ordinary-latency-metric")).toHaveTextContent("820 ms");
    expect(screen.getByTestId("interruption-delay-metric")).toHaveTextContent("110 ms");
    expect(screen.getByTestId("false-stop-metric")).toHaveTextContent("0.0%");

    const log = screen.getByTestId("turntaking-decision-log");
    expect(log).toHaveTextContent("Stop (Takeover)");
    expect(log).toHaveTextContent("Continue (Backchannel)");
    expect(screen.getByTestId("truncation-detail")).toHaveTextContent("Thank you for verifying.");
    expect(screen.getByTestId("truncation-detail")).toHaveTextContent(
      "Should I file complaint REF123?",
    );

    fireEvent.change(screen.getByLabelText("Complete silence ms"), { target: { value: "900" } });
    expect(onChangeComplete).toHaveBeenCalledWith(900);
    fireEvent.change(screen.getByLabelText("Unfinished silence ms"), { target: { value: "1500" } });
    expect(onChangeUnfinished).toHaveBeenCalledWith(1500);
  });

  it("derives summary cleanly without mixing ordinary latency and interruption delay", () => {
    const summary = deriveTurnTakingSummary([
      makeEvent({
        event_id: "e1",
        sequence: 1,
        source: "playback",
        type: "playback.started",
        payload: { speech_end_to_first_rendered_audio_ms: 910 },
      }),
      makeEvent({
        event_id: "e2",
        sequence: 2,
        type: "interruption.takeover",
        payload: {
          decision: "takeover_stop",
          reason: "takeover_token_cue",
          onset_to_stop_ms: 120,
          false_stop: true,
        },
      }),
    ]);
    expect(summary.lastOrdinaryLatencyMs).toBe(910);
    expect(summary.lastInterruptionStopMs).toBe(120);
    expect(summary.takeoverCount).toBe(1);
    expect(summary.backchannelCount).toBe(0);
    expect(summary.falseStopCount).toBe(1);
  });
});
