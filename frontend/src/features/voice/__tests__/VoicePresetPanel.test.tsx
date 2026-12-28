import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CallEvent, VoicePresetsResponse } from "../../../contracts/protocol.ts";
import { VoicePresetPanel } from "../VoicePresetPanel.tsx";
import { FALLBACK_VOICE_PRESETS, reduceVoiceCallMetrics } from "../voicePresets.ts";

function makeEvent(
  seq: number,
  type: string,
  source: CallEvent["source"],
  payload: Record<string, unknown>,
  turnId: string | null = "turn_0001",
  sessionId = "sess_voice_1",
): CallEvent {
  return {
    event_id: `evt_${seq}`,
    session_id: sessionId,
    sequence: seq,
    turn_id: turnId,
    parent_event_id: null,
    monotonic_offset_ms: seq * 10,
    wall_time_iso: "2026-12-23T12:00:00.000Z",
    source,
    type,
    evidence_type: "observed",
    config_generation: 1,
    playback_generation: 1,
    language: "en-IN",
    trace_id: "trace_1",
    span_id: `span_${seq}`,
    payload,
  };
}

const SAMPLE_CATALOG: VoicePresetsResponse = {
  default_preset_id: "in-fixture-offline",
  live_preset_id: "in-sarvam-live",
  turn_mode: "manual_test",
  turn_mode_note: "Explicit manual end-of-turn until Ticket #7 automatic boundaries.",
  simulation_disclosure_required: true,
  simulation_disclosure_text:
    "Simulated Velora Finserve local assistant. Use synthetic test details only.",
  sarvam_key_present: false,
  mistral_key_present: true,
  mistral_authorizes_sarvam: false,
  timing_note: "ordinary_latency_descriptive_only_pending_baseline",
  presets: FALLBACK_VOICE_PRESETS,
};

describe("VoicePresetPanel (Ticket #6)", () => {
  it("shows S1/L1/T1 stage readiness and visibly blocks live IN without SARVAM_API_KEY", () => {
    const onSelectPreset = vi.fn();
    render(
      <VoicePresetPanel
        catalog={SAMPLE_CATALOG}
        selectedPresetId="in-sarvam-live"
        simulationAcknowledged={false}
        phase="idle"
        activeSessionId={null}
        events={[]}
        onSelectPreset={onSelectPreset}
        onToggleDisclosureAck={vi.fn()}
        onHangUp={vi.fn()}
      />,
    );

    expect(screen.getByTestId("voice-run-kind-badge")).toHaveTextContent("BLOCKED");
    expect(screen.getByTestId("voice-turn-mode")).toHaveTextContent("MANUAL END-OF-TURN");
    expect(screen.getByTestId("voice-stage-S1")).toHaveTextContent("blocked");
    expect(screen.getByTestId("voice-stage-L1")).toHaveTextContent("blocked");
    expect(screen.getByTestId("voice-stage-T1")).toHaveTextContent("blocked");
    expect(screen.getByTestId("voice-preset-blocker")).toHaveTextContent(
      "MISTRAL_KEY cannot authenticate Sarvam",
    );
    expect(screen.getByTestId("disclosure-required-hint")).toBeInTheDocument();
  });

  it("requires pre-input simulation disclosure toggle and switches to offline fixture", () => {
    const onToggle = vi.fn();
    const onSelectPreset = vi.fn();
    render(
      <VoicePresetPanel
        catalog={SAMPLE_CATALOG}
        selectedPresetId="in-fixture-offline"
        simulationAcknowledged={false}
        phase="idle"
        activeSessionId={null}
        events={[]}
        onSelectPreset={onSelectPreset}
        onToggleDisclosureAck={onToggle}
        onHangUp={vi.fn()}
      />,
    );

    expect(screen.getByTestId("voice-run-kind-badge")).toHaveTextContent("FIXTURE");
    expect(screen.getByTestId("voice-allowlist")).toHaveTextContent(
      "fixture-saaras-v4, scripted-emi-local, fixture-bulbul-v4",
    );
    fireEvent.click(screen.getByTestId("simulation-disclosure-checkbox"));
    expect(onToggle).toHaveBeenCalledWith(true);

    fireEvent.click(screen.getByTestId("voice-preset-in-sarvam-live"));
    expect(onSelectPreset).toHaveBeenCalledWith("in-sarvam-live");
  });

  it("reduces correlated voice timeline metrics, warm/cold state, usage, and DEMO ref", () => {
    const events: CallEvent[] = [
      makeEvent(
        1,
        "session.started",
        "orchestrator",
        {
          preset_id: "in-fixture-offline",
          run_kind: "fixture",
          run_warmth: "cold",
          simulation_acknowledged: true,
          approved_providers: ["fixture-saaras-v4", "scripted-emi-local", "fixture-bulbul-v4"],
        },
        null,
      ),
      makeEvent(2, "stt.final", "stt", {
        text: "Nahi May EMI",
        stt_billable_ms: 240,
        run_warmth: "cold",
      }),
      makeEvent(3, "llm.reply_text", "llm", {
        text: "May debit reported",
        active_month: "2026-05",
        run_warmth: "cold",
        tts_sanitized: true,
        llm_usage: { prompt: 100, completion: 20, total: 120, usage_source: "provider_reported" },
      }),
      makeEvent(4, "tts.requested", "tts", {
        spoken_text: "Your May ref is DEMO-EMI-202605-001.",
        tts_char_count: 35,
      }),
      makeEvent(5, "playback.started", "playback", {
        speech_end_to_first_rendered_audio_ms: 42.5,
      }),
      makeEvent(6, "tool.outcome", "llm", {
        tool_name: "reconcile_or_create_complaint",
        status: "confirmed",
        active_month: "2026-05",
        confirmed_demo_reference: "DEMO-EMI-202605-001",
      }),
      makeEvent(
        7,
        "stt.final",
        "stt",
        { text: "Yes please", stt_billable_ms: 200, run_warmth: "warm" },
        "turn_0002",
      ),
      makeEvent(
        8,
        "llm.reply_text",
        "llm",
        { text: "Confirmed", active_month: "2026-05", run_warmth: "warm" },
        "turn_0002",
      ),
      makeEvent(
        9,
        "session.ended",
        "orchestrator",
        {
          turns_consumed: 2,
          duplicate_turns_ignored: 1,
          active_month: "2026-05",
          stage_usage: {
            stt_billable_ms: 440,
            tts_char_count: 35,
            llm_usage: { total: 120, usage_source: "provider_reported" },
          },
        },
        null,
      ),
    ];

    const reduced = reduceVoiceCallMetrics(events, "sess_voice_1");
    expect(reduced.runKind).toBe("fixture");
    expect(reduced.sessionWarmth).toBe("cold");
    expect(reduced.latestTurnWarmth).toBe("warm");
    expect(reduced.activeMonth).toBe("2026-05");
    expect(reduced.confirmedReference).toBe("DEMO-EMI-202605-001");
    expect(reduced.turnsConsumed).toBe(2);
    expect(reduced.duplicateTurnsIgnored).toBe(1);
    expect(reduced.sttBillableMs).toBe(440);
    expect(reduced.llmUsageTotal).toBe(120);
    expect(reduced.ttsCharCount).toBe(35);
    expect(reduced.latestSpeechEndToFirstRenderedMs).toBe(42.5);
    expect(reduced.ttsSanitizedCount).toBe(1);

    render(
      <VoicePresetPanel
        catalog={SAMPLE_CATALOG}
        selectedPresetId="in-fixture-offline"
        simulationAcknowledged={true}
        phase="idle"
        activeSessionId="sess_voice_1"
        events={events}
        onSelectPreset={vi.fn()}
        onToggleDisclosureAck={vi.fn()}
        onHangUp={vi.fn()}
      />,
    );

    expect(screen.getByTestId("voice-confirmed-ref")).toHaveTextContent("DEMO-EMI-202605-001");
    expect(screen.getByTestId("voice-active-month")).toHaveTextContent("2026-05");
    expect(screen.getByTestId("voice-warmth-badge")).toHaveTextContent("COLD");
    expect(screen.getByTestId("voice-latest-turn-warmth")).toHaveTextContent("warm");
    expect(screen.getByTestId("voice-speech-to-render-ms")).toHaveTextContent("42.5 ms");
    expect(screen.getByTestId("voice-turns-consumed")).toHaveTextContent("2 (1)");
    expect(screen.getByTestId("voice-llm-usage")).toHaveTextContent("120 tok");
    expect(screen.getByTestId("voice-tts-chars")).toHaveTextContent("35");
  });

  it("displays recoverable stage error with zero fabricated reply notice and clean hang-up", () => {
    const onHangUp = vi.fn();
    const events: CallEvent[] = [
      makeEvent(1, "session.started", "orchestrator", { run_kind: "fixture" }, null),
      makeEvent(2, "error", "tts", {
        stage: "tts",
        code: "tts_synthesis_failed",
        message: "Simulated T1 outage.",
        recoverable: true,
        fabricated_reply: false,
      }),
    ];

    render(
      <VoicePresetPanel
        catalog={SAMPLE_CATALOG}
        selectedPresetId="in-fixture-offline"
        simulationAcknowledged={true}
        phase="live"
        activeSessionId="sess_voice_1"
        events={events}
        onSelectPreset={vi.fn()}
        onToggleDisclosureAck={vi.fn()}
        onHangUp={onHangUp}
      />,
    );

    expect(screen.getByTestId("voice-stage-error")).toHaveTextContent("tts_synthesis_failed");
    expect(screen.getByTestId("voice-stage-error")).toHaveTextContent(
      "No spoken reply was fabricated",
    );
    fireEvent.click(screen.getByTestId("voice-error-hangup-btn"));
    expect(onHangUp).toHaveBeenCalledTimes(1);
  });
});
