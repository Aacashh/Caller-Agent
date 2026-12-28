import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { classifyMicrophoneError } from "../audio/audioEngine.ts";
import { App } from "../App.tsx";

const stopTrackMock = vi.fn();
const postMessageMock = vi.fn();
const disconnectMock = vi.fn();
const closeContextMock = vi.fn().mockResolvedValue(undefined);

class MockWebSocket {
  static OPEN = 1;
  static CONNECTING = 0;
  static CLOSED = 3;
  static instances: MockWebSocket[] = [];
  static sessionCount = 0;

  readyState = MockWebSocket.OPEN;
  binaryType = "arraybuffer";
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string | ArrayBuffer }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((ev: { code: number; reason: string }) => void) | null = null;
  sessionId = "";
  messages: Record<string, unknown>[] = [];

  constructor() {
    MockWebSocket.instances.push(this);
    queueMicrotask(() => this.onopen?.());
  }

  send(raw: string | ArrayBuffer) {
    if (typeof raw !== "string") return;
    const msg = JSON.parse(raw);
    this.messages.push(msg);
    if (msg.type === "session.start") {
      MockWebSocket.sessionCount += 1;
      this.sessionId = `sess_ui_${MockWebSocket.sessionCount}`;
      this.onmessage?.({
        data: JSON.stringify({
          event_id: `evt_start_${MockWebSocket.sessionCount}`,
          session_id: this.sessionId,
          sequence: 1,
          turn_id: null,
          parent_event_id: null,
          monotonic_offset_ms: 0,
          wall_time_iso: "2026-12-23T12:00:00.000Z",
          source: "orchestrator",
          type: "session.started",
          evidence_type: "observed",
          config_generation: 1,
          playback_generation: 0,
          language: null,
          trace_id: null,
          span_id: null,
          payload: {
            audio: {
              encoding: "pcm_s16le",
              channels: 1,
              sample_rate_hz: 16000,
              frame_ms: 20,
              sample_width_bytes: 2,
              samples_per_frame: 320,
              bytes_per_frame: 640,
            },
          },
        }),
      });
    } else if (msg.type === "session.end") {
      this.onmessage?.({
        data: JSON.stringify({
          event_id: `evt_end_${MockWebSocket.sessionCount}`,
          session_id: this.sessionId,
          sequence: 2,
          turn_id: null,
          parent_event_id: null,
          monotonic_offset_ms: 50,
          wall_time_iso: "2026-12-23T12:00:00.050Z",
          source: "orchestrator",
          type: "session.ended",
          evidence_type: "observed",
          config_generation: 1,
          playback_generation: 0,
          language: null,
          trace_id: null,
          span_id: null,
          payload: { audio_retained: false },
        }),
      });
    }
  }

  close(code = 1000, reason = "") {
    if (this.readyState === MockWebSocket.CLOSED) return;
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.({ code, reason });
  }
}

class MockAudioContext {
  sampleRate = 16000;
  state = "running";
  destination = {};
  audioWorklet = { addModule: vi.fn().mockResolvedValue(undefined) };
  resume = vi.fn().mockResolvedValue(undefined);
  suspend = vi.fn().mockResolvedValue(undefined);
  close = closeContextMock;
  createMediaStreamSource = vi.fn(() => ({ connect: vi.fn(), disconnect: disconnectMock }));
}

class MockAudioWorkletNode {
  port = {
    onmessage: null as ((ev: MessageEvent) => void) | null,
    postMessage: postMessageMock,
  };
  connect = vi.fn();
  disconnect = disconnectMock;
}

beforeEach(() => {
  MockWebSocket.instances = [];
  MockWebSocket.sessionCount = 0;
  stopTrackMock.mockReset();
  postMessageMock.mockReset();
  disconnectMock.mockReset();
  closeContextMock.mockClear();

  vi.stubGlobal("WebSocket", MockWebSocket);
  vi.stubGlobal("AudioContext", MockAudioContext);
  vi.stubGlobal("AudioWorkletNode", MockAudioWorkletNode);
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
          sarvam_key_present: false,
          external_calls_enabled: false,
          mistral_authorizes_sarvam: false,
        },
      }),
    }),
  );
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      getUserMedia: vi.fn().mockResolvedValue({
        getTracks: () => [{ stop: stopTrackMock }],
      }),
    },
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("App call lifecycle and recovery", () => {
  it("classifies denied microphone errors with clear recovery steps", () => {
    const info = classifyMicrophoneError({ name: "NotAllowedError" });
    expect(info.code).toBe("permission_denied");
    expect(info.recoverySteps.length).toBeGreaterThanOrEqual(2);
  });

  it("shows actionable recovery UI when microphone permission is denied", async () => {
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi
          .fn()
          .mockRejectedValue(Object.assign(new Error("Permission denied"), { name: "NotAllowedError" })),
      },
    });

    render(<App />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Start Call" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));

    await waitFor(() => {
      expect(screen.getByTestId("mic-recovery-panel")).toBeInTheDocument();
    });
    expect(screen.getByText(/Microphone permission denied/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry Microphone" })).toBeInTheDocument();
    expect(screen.getByTestId("call-phase")).toHaveTextContent("IDLE");
    expect(screen.getByTestId("calls-completed")).toHaveTextContent("0");
  });

  it("completes two consecutive call -> hang-up cycles without reloading and releases mic/audio", async () => {
    render(<App />);

    const direction = screen.getByLabelText("Call direction");
    expect(direction).toHaveValue("inbound");
    expect(screen.queryByLabelText("Borrower scenario")).toBeNull();
    expect(screen.queryByText("My June EMI was debited")).toBeNull();
    // Call 1
    await waitFor(() => expect(screen.getByRole("button", { name: "Start Call" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));
    await waitFor(() => {
      expect(screen.getByTestId("call-phase")).toHaveTextContent("LIVE");
    });
    expect(screen.getByTestId("session-id")).toHaveTextContent("sess_ui_1");

    expect(direction).toBeDisabled();
    const first = MockWebSocket.instances[0].messages;
    expect(first[0].providers).toMatchObject({
      call_direction: "inbound",
      stt_language: "en-hi",
      complete_silence_ms: 450,
      unfinished_silence_ms: 1200,
    });
    expect(first[0].providers).not.toHaveProperty("dialogue_fixture_id");
    expect(first).toContainEqual({ type: "call.ready" });

    // Start Test Turn disables once a turn is active and re-enables when turn ends.
    const startTurnBtn = screen.getByRole("button", { name: "Start Test Turn" });
    expect(startTurnBtn).toBeEnabled();
    act(() => {
      MockWebSocket.instances[0]?.onmessage?.({
        data: JSON.stringify({
          event_id: "evt_t1_start",
          session_id: "sess_ui_1",
          sequence: 2,
          turn_id: "turn_0001",
          parent_event_id: null,
          monotonic_offset_ms: 10,
          wall_time_iso: "2026-12-23T12:00:00.010Z",
          source: "orchestrator",
          type: "turn.started",
          evidence_type: "observed",
          config_generation: 1,
          playback_generation: 0,
          language: null,
          trace_id: null,
          span_id: null,
          payload: {},
        }),
      });
    });
    expect(startTurnBtn).toBeDisabled();
    act(() => {
      MockWebSocket.instances[0]?.onmessage?.({
        data: JSON.stringify({
          event_id: "evt_t1_end",
          session_id: "sess_ui_1",
          sequence: 3,
          turn_id: "turn_0001",
          parent_event_id: "evt_t1_start",
          monotonic_offset_ms: 30,
          wall_time_iso: "2026-12-23T12:00:00.030Z",
          source: "orchestrator",
          type: "turn.ended",
          evidence_type: "observed",
          config_generation: 1,
          playback_generation: 0,
          language: null,
          trace_id: null,
          span_id: null,
          payload: {},
        }),
      });
    });
    expect(startTurnBtn).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Hang Up" }));
    await waitFor(() => {
      expect(screen.getByTestId("call-phase")).toHaveTextContent("IDLE");
    });
    expect(stopTrackMock).toHaveBeenCalledTimes(1);
    expect(closeContextMock).toHaveBeenCalledTimes(1);
    expect(postMessageMock).toHaveBeenCalledWith(expect.objectContaining({ type: "flush" }));
    expect(screen.getByTestId("calls-completed")).toHaveTextContent("1");

    fireEvent.change(direction, { target: { value: "outbound" } });
    fireEvent.change(screen.getByLabelText("Borrower scenario"), { target: { value: "velora-emi-pending-v1" } });
    expect(screen.getByText("My June EMI was debited")).toBeInTheDocument();
    // Call 2 without reload
    await waitFor(() => expect(screen.getByRole("button", { name: "Start Call" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));
    await waitFor(() => {
      expect(screen.getByTestId("call-phase")).toHaveTextContent("LIVE");
    });
    expect(screen.getByTestId("session-id")).toHaveTextContent("sess_ui_2");
    expect(MockWebSocket.instances[1].messages[0].providers).toMatchObject({
      call_direction: "outbound", dialogue_fixture_id: "velora-emi-pending-v1",
    });

    fireEvent.click(screen.getByRole("button", { name: "Hang Up" }));
    await waitFor(() => {
      expect(screen.getByTestId("call-phase")).toHaveTextContent("IDLE");
    });
    expect(stopTrackMock).toHaveBeenCalledTimes(2);
    expect(closeContextMock).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("calls-completed")).toHaveTextContent("2");
  });
});
