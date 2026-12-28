import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CallEvent, SttCatalogResponse } from "../../contracts/protocol.ts";
import { TranscriptPanel } from "./TranscriptPanel.tsx";
import {
  INITIAL_TRANSCRIPT_STATE,
  applyCallEventToTranscript,
  applyTranscriptError,
} from "./transcriptReducer.ts";

function makeEvent(overrides: Partial<CallEvent>): CallEvent {
  return {
    event_id: `evt_${Math.random().toString(36).slice(2, 8)}`,
    session_id: "sess_1",
    sequence: 1,
    turn_id: "turn_0001",
    parent_event_id: null,
    monotonic_offset_ms: 100,
    wall_time_iso: "2026-12-23T12:00:00.000Z",
    source: "stt",
    type: "stt.partial",
    evidence_type: "inferred",
    config_generation: 1,
    playback_generation: 0,
    language: "hi-IN",
    trace_id: null,
    span_id: null,
    payload: {},
    ...overrides,
  };
}

const SAMPLE_CATALOG: SttCatalogResponse = {
  sarvam_key_present: false,
  mistral_key_present: true,
  mistral_authorizes_sarvam: false,
  live_blocker: "SARVAM_API_KEY is not configured on the backend. MISTRAL_KEY cannot authenticate Sarvam Saaras v4.",
  providers: [
    { id: "noop-local", label: "Noop Local", ready: true, fixture: false, supports_partials: false, blocker: null },
    { id: "fixture-saaras-v4", label: "Fixture Saaras v4", ready: true, fixture: true, supports_partials: true, blocker: null },
    { id: "saaras-v4", label: "Sarvam Saaras v4", ready: false, fixture: false, supports_partials: true, blocker: "Missing SARVAM_API_KEY (MISTRAL_KEY cannot authenticate Sarvam)" },
  ],
  fixtures: [
    {
      fixture_id: "emi-en",
      code: "EN",
      label: "English — June → May EMI",
      language_code: "en-IN",
      script: "latin",
      expected_meaning: "Corrects June to May EMI.",
      partial_texts: ["I meant..."],
      final_text: "I meant May, not June — my May EMI was debited but still shows overdue.",
      duration_ms: 480,
      frequency_hz: 220,
      mode: "codemix",
      fixture: true,
    },
    {
      fixture_id: "emi-hi",
      code: "HI",
      label: "Hindi — जून → मई",
      language_code: "hi-IN",
      script: "devanagari",
      expected_meaning: "जून की नहीं, मई की किस्त।",
      partial_texts: ["मैं जून..."],
      final_text: "मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।",
      duration_ms: 480,
      frequency_hz: 261.63,
      mode: "codemix",
      fixture: true,
    },
    {
      fixture_id: "emi-hx",
      code: "HX",
      label: "Hinglish — May wali EMI",
      language_code: "hi-IN",
      script: "mixed",
      expected_meaning: "Switches EN/HI to correct June to May.",
      partial_texts: ["Nahi, May..."],
      final_text: "Nahi, May wali EMI, June nahi — मेरा debit हो गया है।",
      duration_ms: 480,
      frequency_hz: 329.63,
      mode: "codemix",
      fixture: true,
    },
  ],
};

describe("transcriptReducer", () => {
  it("settles provisional partials into a single idempotent final row and ignores late events", () => {
    let state = INITIAL_TRANSCRIPT_STATE;
    state = applyCallEventToTranscript(
      state,
      makeEvent({ session_id: "sess_A", sequence: 1, turn_id: null, source: "orchestrator", type: "session.started" }),
    );
    state = applyCallEventToTranscript(
      state,
      makeEvent({
        session_id: "sess_A",
        sequence: 2,
        monotonic_offset_ms: 80,
        type: "stt.partial",
        language: "hi-IN",
        payload: {
          text: "Nahi, May...",
          provider: "fixture-saaras-v4",
          partials_available: true,
          first_partial_ms: 30,
          metadata: { fixture: true, script: "mixed", model: "saaras:v4-fixture", mode: "codemix" },
        },
      }),
    );
    expect(state.rows).toHaveLength(1);
    expect(state.rows[0]?.status).toBe("provisional");
    expect(state.rows[0]?.firstPartialMs).toBe(30);

    // Final replaces provisional in the exact same row.
    state = applyCallEventToTranscript(
      state,
      makeEvent({
        session_id: "sess_A",
        sequence: 3,
        monotonic_offset_ms: 210,
        type: "stt.final",
        evidence_type: "observed",
        language: "hi-IN",
        payload: {
          text: "Nahi, May wali EMI, June nahi — मेरा debit हो गया है।",
          provider: "fixture-saaras-v4",
          partials_available: true,
          billable_audio_ms: 480,
          first_partial_ms: 30,
          final_ms: 160,
          metadata: { fixture: true, fixture_id: "emi-hx", script: "mixed", model: "saaras:v4-fixture", mode: "codemix" },
        },
      }),
    );
    expect(state.rows).toHaveLength(1);
    expect(state.rows[0]?.status).toBe("final");
    expect(state.rows[0]?.commitCount).toBe(1);
    expect(state.rows[0]?.billableAudioMs).toBe(480);

    // Repeated final and late partial MUST NOT overwrite or duplicate the committed row.
    state = applyCallEventToTranscript(
      state,
      makeEvent({
        session_id: "sess_A",
        sequence: 4,
        type: "stt.final",
        payload: { text: "DUPLICATE FINAL SHOULD NOT WIN" },
      }),
    );
    state = applyCallEventToTranscript(
      state,
      makeEvent({
        session_id: "sess_A",
        sequence: 5,
        type: "stt.partial",
        payload: { text: "LATE PARTIAL SHOULD NOT WIN" },
      }),
    );
    expect(state.rows).toHaveLength(1);
    expect(state.rows[0]?.text).toBe("Nahi, May wali EMI, June nahi — मेरा debit हो गया है।");
    expect(state.rows[0]?.commitCount).toBe(1);
    expect(state.rows[0]?.duplicatesIgnored).toBe(2);
  });

  it("prevents events from a closed session from editing the next call", () => {
    let state = INITIAL_TRANSCRIPT_STATE;
    state = applyCallEventToTranscript(
      state,
      makeEvent({ session_id: "sess_old", sequence: 1, turn_id: null, source: "orchestrator", type: "session.started" }),
    );
    state = applyCallEventToTranscript(
      state,
      makeEvent({
        session_id: "sess_old",
        sequence: 2,
        type: "stt.final",
        payload: { text: "Old call text", provider: "fixture-saaras-v4" },
      }),
    );
    state = applyCallEventToTranscript(
      state,
      makeEvent({ session_id: "sess_old", sequence: 3, turn_id: null, source: "orchestrator", type: "session.ended" }),
    );
    state = applyCallEventToTranscript(
      state,
      makeEvent({ session_id: "sess_new", sequence: 1, turn_id: null, source: "orchestrator", type: "session.started" }),
    );
    state = applyCallEventToTranscript(
      state,
      makeEvent({
        session_id: "sess_new",
        sequence: 2,
        type: "stt.final",
        payload: { text: "New call May EMI", provider: "fixture-saaras-v4" },
      }),
    );
    // Late event arriving from closed sess_old must be completely ignored.
    state = applyCallEventToTranscript(
      state,
      makeEvent({
        session_id: "sess_old",
        sequence: 99,
        turn_id: "turn_0001",
        type: "stt.final",
        payload: { text: "CORRUPTING OLD SESSION EVENT" },
      }),
    );
    expect(state.displaySessionId).toBe("sess_new");
    expect(state.rows).toHaveLength(1);
    expect(state.rows[0]?.text).toBe("New call May EMI");
  });
});

describe("TranscriptPanel", () => {
  it("renders EN/HI/HX scripts verbatim, unavailable partials badge, and metadata", () => {
    let state = INITIAL_TRANSCRIPT_STATE;
    state = applyCallEventToTranscript(
      state,
      makeEvent({ session_id: "sess_1", sequence: 1, turn_id: null, source: "orchestrator", type: "session.started" }),
    );
    const utterances = [
      { turn: "turn_0001", lang: "en-IN", script: "latin", text: "I meant May, not June — my May EMI was debited but still shows overdue." },
      { turn: "turn_0002", lang: "hi-IN", script: "devanagari", text: "मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।" },
      { turn: "turn_0003", lang: "hi-IN", script: "mixed", text: "Nahi, May wali EMI, June nahi — मेरा debit हो गया है।" },
    ];
    utterances.forEach((u, idx) => {
      if (idx === 0) {
        state = applyCallEventToTranscript(
          state,
          makeEvent({ session_id: "sess_1", sequence: 2, turn_id: u.turn, type: "stt.partials_unavailable", evidence_type: "unavailable", payload: { provider: "fixture-saaras-v4", partials_available: false } }),
        );
      }
      state = applyCallEventToTranscript(
        state,
        makeEvent({
          session_id: "sess_1",
          sequence: 3 + idx,
          turn_id: u.turn,
          type: "stt.final",
          evidence_type: "observed",
          language: u.lang,
          payload: {
            text: u.text,
            provider: "fixture-saaras-v4",
            partials_available: idx !== 0,
            billable_audio_ms: 480,
            first_partial_ms: idx === 0 ? null : 20,
            final_ms: 150,
            metadata: { fixture: true, script: u.script, model: "saaras:v4-fixture", mode: "codemix" },
          },
        }),
      );
    });

    render(
      <TranscriptPanel
        selectedProvider="fixture-saaras-v4"
        catalog={SAMPLE_CATALOG}
        transcript={state}
        isCallActive={false}
        selectedFixtureId="emi-hx"
        fixtureRunning={false}
        onSelectProvider={vi.fn()}
        onSelectFixture={vi.fn()}
        onRunFixtureClip={vi.fn()}
        onSwitchToFixture={vi.fn()}
        onDismissError={vi.fn()}
      />,
    );

    expect(screen.getByTestId("transcript-text-turn_0001")).toHaveTextContent("I meant May, not June");
    expect(screen.getByTestId("transcript-text-turn_0002")).toHaveTextContent("मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।");
    expect(screen.getByTestId("transcript-text-turn_0003")).toHaveTextContent("Nahi, May wali EMI, June nahi — मेरा debit हो गया है।");
    expect(screen.getByTestId("partials-unavailable-turn_0001")).toHaveTextContent("PARTIALS UNAVAILABLE");
    expect(screen.getByTestId("stt-mode-badge")).toHaveTextContent("FIXTURE · OFFLINE");
  });

  it("shows missing SARVAM_API_KEY blocker and disconnect recovery action", () => {
    const onSwitchToFixture = vi.fn();
    const errored = applyTranscriptError(INITIAL_TRANSCRIPT_STATE, {
      code: "stt_disconnected",
      message: "Sarvam Saaras v4 stream disconnected unexpectedly.",
      recoverable: true,
      sessionId: "sess_err",
    });

    render(
      <TranscriptPanel
        selectedProvider="saaras-v4"
        catalog={SAMPLE_CATALOG}
        transcript={errored}
        isCallActive={false}
        selectedFixtureId="emi-en"
        fixtureRunning={false}
        onSelectProvider={vi.fn()}
        onSelectFixture={vi.fn()}
        onRunFixtureClip={vi.fn()}
        onSwitchToFixture={onSwitchToFixture}
        onDismissError={vi.fn()}
      />,
    );

    expect(screen.getByTestId("stt-credential-blocker")).toHaveTextContent(/MISTRAL_KEY cannot authenticate Sarvam/i);
    expect(screen.getByTestId("stt-error-banner")).toHaveTextContent("stt_disconnected");
    const buttons = screen.getAllByRole("button", { name: "Switch to Offline Fixture" });
    fireEvent.click(buttons[0]!);
    expect(onSwitchToFixture).toHaveBeenCalledTimes(1);
  });
});
