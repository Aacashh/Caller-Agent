import { describe, expect, it, vi } from "vitest";
import { CallClient } from "../client/callClient.ts";
import {
  AudioDirection,
  AudioFrameFlags,
  encodeAudioFrame,
} from "../contracts/audioFrame.ts";
import type { CallEvent } from "../contracts/protocol.ts";

class FakeWebSocket {
  static OPEN = 1;
  static CONNECTING = 0;
  static CLOSED = 3;

  readyState = FakeWebSocket.OPEN;
  binaryType = "arraybuffer";
  sent: Array<string | ArrayBuffer> = [];
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string | ArrayBuffer }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((ev: { code: number; reason: string }) => void) | null = null;

  constructor(public url: string) {
    queueMicrotask(() => this.onopen?.());
  }

  send(data: string | ArrayBuffer) {
    this.sent.push(data);
  }

  close(code = 1000, reason = "") {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason });
  }

  emitJson(obj: unknown) {
    this.onmessage?.({ data: JSON.stringify(obj) });
  }

  emitBinary(buf: ArrayBuffer) {
    this.onmessage?.({ data: buf });
  }
}

describe("CallClient protocol handling", () => {
  it("starts a session, drops late audio frames after cancel, and filters stale acks", async () => {
    let wsInstance!: FakeWebSocket;
    const receivedEvents: CallEvent[] = [];
    const receivedFrames: number[] = [];

    const client = new CallClient(
      {
        onEvent: (ev) => receivedEvents.push(ev),
        onAudioFrame: (frame) => receivedFrames.push(frame.playbackGeneration),
        onRejected: vi.fn(),
        onError: vi.fn(),
        onClose: vi.fn(),
      },
      {
        wsUrl: "ws://127.0.0.1:8000/ws/call",
        wsFactory: (url) => {
          wsInstance = new FakeWebSocket(url);
          return wsInstance as unknown as WebSocket;
        },
      },
    );

    const startPromise = client.connectAndStart();
    await Promise.resolve();
    const sentStart = JSON.parse(String(wsInstance.sent[0]));
    expect(sentStart.type).toBe("session.start");
    expect(sentStart.recording_consent).toBe(false);

    wsInstance.emitJson({
      event_id: "evt_1",
      session_id: "sess_abc",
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
      payload: {},
    });
    await startPromise;

    // Generation 1 audio arrives before cancel -> accepted.
    const gen1Frame = encodeAudioFrame({
      direction: AudioDirection.OUTBOUND,
      sequence: 1,
      playbackGeneration: 1,
      sampleOffset: 0,
      flags: AudioFrameFlags.SYNTHETIC,
      payload: new Uint8Array(64),
    });
    wsInstance.emitBinary(gen1Frame);
    expect(receivedFrames).toEqual([1]);

    // Cancel gen 1 -> late gen 1 frame and ack are ignored.
    client.cancelPlayback(1, "operator_stop");
    wsInstance.emitBinary(gen1Frame);
    expect(receivedFrames).toEqual([1]);

    const sentCountBeforeStaleAck = wsInstance.sent.length;
    client.sendPlaybackAck({
      playbackGeneration: 1,
      turnId: "turn_0001",
      renderedSampleOffset: 32,
      totalRenderedSamples: 32,
      firstRendered: true,
      isComplete: false,
    });
    expect(wsInstance.sent.length).toBe(sentCountBeforeStaleAck);

    // Generation 2 frame is accepted cleanly.
    const gen2Frame = encodeAudioFrame({
      direction: AudioDirection.OUTBOUND,
      sequence: 2,
      playbackGeneration: 2,
      sampleOffset: 0,
      flags: AudioFrameFlags.SYNTHETIC,
      payload: new Uint8Array(64),
    });
    wsInstance.emitBinary(gen2Frame);
    expect(receivedFrames).toEqual([1, 2]);
    expect(receivedEvents[0]?.session_id).toBe("sess_abc");
  });

  it("surfaces session.rejected cleanly when a second session is refused", async () => {
    let wsInstance!: FakeWebSocket;
    const onRejected = vi.fn();

    const client = new CallClient(
      {
        onEvent: vi.fn(),
        onAudioFrame: vi.fn(),
        onRejected,
        onError: vi.fn(),
        onClose: vi.fn(),
      },
      {
        wsUrl: "ws://127.0.0.1:8000/ws/call",
        wsFactory: (url) => {
          wsInstance = new FakeWebSocket(url);
          return wsInstance as unknown as WebSocket;
        },
      },
    );

    const p = client.connectAndStart();
    await Promise.resolve();
    wsInstance.emitJson({
      type: "session.rejected",
      code: "session_already_active",
      message: "Another live call session is already active.",
      retryable: true,
    });
    await expect(p).rejects.toThrow(/already active/i);
    expect(onRejected).toHaveBeenCalledTimes(1);
  });
});
