import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CallEvent } from "../../../contracts/protocol.ts";
import { PlaybackMeter } from "../PlaybackMeter.tsx";
import {
  DEFAULT_TTS_PROVIDERS,
  DEFAULT_TTS_SAMPLES,
  INITIAL_PLAYBACK,
  reducePlaybackEvent,
} from "../playbackTiming.ts";
import { TtsSynthesisPanel } from "../TtsSynthesisPanel.tsx";

function makeEvent(
  partial: Partial<CallEvent> & Pick<CallEvent, "type" | "source" | "sequence">,
): CallEvent {
  return {
    event_id: `evt_${partial.sequence}`,
    session_id: "sess_pb_test",
    turn_id: "turn_0001",
    parent_event_id: null,
    monotonic_offset_ms: 0,
    wall_time_iso: "2026-12-23T12:00:00.000Z",
    evidence_type: "observed",
    config_generation: 1,
    playback_generation: 1,
    language: "en-IN",
    trace_id: null,
    span_id: null,
    payload: {},
    ...partial,
  };
}

describe("playbackTiming reducer & PlaybackMeter", () => {
  it("distinguishes request, first received audio, first rendered sample, and completion", () => {
    let state = INITIAL_PLAYBACK;
    state = reducePlaybackEvent(
      state,
      makeEvent({
        sequence: 1,
        source: "tts",
        type: "tts.requested",
        monotonic_offset_ms: 50,
        payload: {
          provider: "fixture-bulbul-v4",
          model: "bulbul:v4-flash (fixture)",
          voice: "simran_en_customer",
          char_count: 92,
          sample_format: "pcm_s16le / 1ch / 16000 Hz",
          request_ms: 50,
        },
      }),
    );
    expect(state.status).toBe("synthesizing");
    expect(state.firstAudioReceivedOffsetMs).toBeNull();
    expect(state.firstRenderedOffsetMs).toBeNull();

    state = reducePlaybackEvent(
      state,
      makeEvent({
        sequence: 2,
        source: "tts",
        type: "tts.first_audio_received",
        monotonic_offset_ms: 170,
        payload: {
          provider: "fixture-bulbul-v4",
          model: "bulbul:v4-flash (fixture)",
          voice: "simran_en_customer",
          char_count: 92,
          sample_format: "pcm_s16le / 1ch / 16000 Hz",
          request_ms: 50,
          first_audio_received_ms: 170,
          ttfa_ms: 120,
        },
      }),
    );
    expect(state.status).toBe("playing");
    expect(state.firstAudioReceivedOffsetMs).toBe(170);
    expect(state.firstRenderedOffsetMs).toBeNull();

    state = reducePlaybackEvent(
      state,
      makeEvent({
        sequence: 3,
        source: "playback",
        type: "playback.started",
        monotonic_offset_ms: 420,
        payload: {
          rendered_sample_offset: 320,
          total_rendered_samples: 320,
          request_ms: 50,
          first_audio_received_ms: 170,
          first_rendered_ms: 420,
          receive_to_render_ms: 250,
          request_to_render_ms: 370,
        },
      }),
    );
    state = reducePlaybackEvent(
      state,
      makeEvent({
        sequence: 4,
        source: "playback",
        type: "playback.completed",
        monotonic_offset_ms: 600,
        payload: {
          rendered_sample_offset: 1600,
          total_rendered_samples: 1600,
          final_rendered_ms: 600,
          receive_to_render_ms: 250,
          request_to_render_ms: 370,
        },
      }),
    );

    render(
      <PlaybackMeter
        audioFormat={{
          encoding: "pcm_s16le",
          channels: 1,
          sample_rate_hz: 16000,
          frame_ms: 20,
          sample_width_bytes: 2,
          samples_per_frame: 320,
          bytes_per_frame: 640,
        }}
        nativeSampleRate={48000}
        inboundFramesSent={0}
        inboundSamplesSent={0}
        playback={state}
      />,
    );

    expect(screen.getByTestId("tts-request-ms")).toHaveTextContent("50.0 ms");
    expect(screen.getByTestId("tts-first-received-ms")).toHaveTextContent("170.0 ms");
    expect(screen.getByTestId("tts-ttfa-ms")).toHaveTextContent("120.0 ms");
    expect(screen.getByTestId("playback-first-rendered-ms")).toHaveTextContent("420.0 ms");
    expect(screen.getByTestId("receive-to-render-ms")).toHaveTextContent("250.0 ms");
    expect(screen.getByTestId("final-rendered-ms")).toHaveTextContent("600.0 ms");
    expect(screen.getByTestId("request-to-render-ms")).toHaveTextContent("370.0 ms");
    expect(screen.getByTestId("tts-model")).toHaveTextContent("bulbul:v4-flash (fixture)");
    expect(screen.getByTestId("tts-voice")).toHaveTextContent("simran_en_customer");
    expect(screen.getByTestId("tts-char-count")).toHaveTextContent("92");
    expect(screen.getByTestId("tts-sample-format")).toHaveTextContent("pcm_s16le / 1ch / 16000 Hz");
  });

  it("ignores stale events belonging to a retired playback generation", () => {
    let state = reducePlaybackEvent(
      INITIAL_PLAYBACK,
      makeEvent({
        sequence: 1,
        source: "playback",
        type: "playback.cancelled",
        playback_generation: 1,
        monotonic_offset_ms: 110,
        payload: { min_valid_generation: 2, final_rendered_sample_offset: 320 },
      }),
    );
    state = reducePlaybackEvent(
      state,
      makeEvent({
        sequence: 2,
        source: "playback",
        type: "playback.completed",
        playback_generation: 1,
        monotonic_offset_ms: 500,
        payload: { rendered_sample_offset: 1600, total_rendered_samples: 1600 },
      }),
    );
    expect(state.status).toBe("cancelled");
    expect(state.renderedSampleOffset).toBe(0);

    // Generation 2 is accepted cleanly.
    state = reducePlaybackEvent(
      state,
      makeEvent({
        sequence: 3,
        source: "tts",
        type: "tts.requested",
        playback_generation: 2,
        monotonic_offset_ms: 520,
        payload: { model: "bulbul:v4-flash (fixture)", voice: "simran_en_customer", char_count: 20 },
      }),
    );
    expect(state.playbackGeneration).toBe(2);
    expect(state.status).toBe("synthesizing");
  });
});

describe("TtsSynthesisPanel", () => {
  it("loads EN/HI/HX presets with month and amount, speaks, and allows stop while synthesizing", () => {
    const onSynthesize = vi.fn();
    const onStopPlayback = vi.fn();

    render(
      <TtsSynthesisPanel
        isLive={true}
        playback={{ ...INITIAL_PLAYBACK, status: "synthesizing", playbackGeneration: 1 }}
        providers={DEFAULT_TTS_PROVIDERS}
        samples={DEFAULT_TTS_SAMPLES}
        onSynthesize={onSynthesize}
        onStopPlayback={onStopPlayback}
        onDismissError={vi.fn()}
      />,
    );

    // Switch to Hindi sample preset (month + amount).
    fireEvent.click(screen.getByTestId("tts-sample-hi-IN"));
    expect(screen.getByTestId("tts-text-input")).toHaveValue(DEFAULT_TTS_SAMPLES[1]!.text);
    expect(DEFAULT_TTS_SAMPLES[1]!.text).toContain("मई");
    expect(DEFAULT_TTS_SAMPLES[1]!.text).toContain("₹4,500");

    // Switch to Hinglish sample preset (month + amount).
    fireEvent.click(screen.getByTestId("tts-sample-hx-IN"));
    expect(screen.getByTestId("tts-text-input")).toHaveValue(DEFAULT_TTS_SAMPLES[2]!.text);
    expect(DEFAULT_TTS_SAMPLES[2]!.text).toContain("May");
    expect(DEFAULT_TTS_SAMPLES[2]!.text).toContain("₹4,500");

    fireEvent.click(screen.getByTestId("tts-speak-btn"));
    expect(onSynthesize).toHaveBeenCalledWith(
      expect.objectContaining({
        language: "hx-IN",
        provider: "fixture-bulbul-v4",
        voice: "simran_en_customer",
        text: DEFAULT_TTS_SAMPLES[2]!.text,
      }),
    );

    // Stop button stays enabled while synthesizing (before first audio arrives).
    const stopBtn = screen.getByTestId("tts-stop-btn");
    expect(stopBtn).toBeEnabled();
    fireEvent.click(stopBtn);
    expect(onStopPlayback).toHaveBeenCalledTimes(1);
  });

  it("shows recoverable missing SARVAM_API_KEY error and switches cleanly to offline fixture", () => {
    const onDismissError = vi.fn();

    render(
      <TtsSynthesisPanel
        isLive={true}
        playback={{
          ...INITIAL_PLAYBACK,
          status: "error",
          lastError: {
            code: "missing_credentials",
            message: "SARVAM_API_KEY is not configured on the backend.",
            provider: "bulbul-v4-flash",
            model: "bulbul:v4-flash",
            recoverable: true,
            mistralAuthorizesSarvam: false,
          },
        }}
        providers={DEFAULT_TTS_PROVIDERS}
        samples={DEFAULT_TTS_SAMPLES}
        onSynthesize={vi.fn()}
        onStopPlayback={vi.fn()}
        onDismissError={onDismissError}
      />,
    );

    fireEvent.change(screen.getByTestId("tts-provider-select"), {
      target: { value: "bulbul-v4-flash" },
    });
    expect(screen.getByTestId("tts-error-banner")).toBeInTheDocument();
    expect(screen.getByText(/MISTRAL_KEY cannot authenticate Sarvam/i)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("tts-switch-fixture-btn"));
    expect(screen.getByTestId("tts-provider-select")).toHaveValue("fixture-bulbul-v4");
    expect(onDismissError).toHaveBeenCalledTimes(1);
  });
});
