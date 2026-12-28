/**
 * Browser WebSocket call client speaking the CA01 binary + JSON control contract.
 */

import {
  AudioDirection,
  AudioFrameFlags,
  decodeAudioFrame,
  encodeAudioFrame,
  type AudioFrame,
} from "../contracts/audioFrame.ts";
import {
  isCallEvent,
  isErrorMessage,
  isSessionRejected,
  type AudioFormatRequest,
  type CallEvent,
  type ErrorMessage,
  type HealthResponse,
  type ProviderSelection,
  type SessionRejectedMessage,
  type TtsStatusResponse, // Ticket #3
} from "../contracts/protocol.ts";

export interface CallClientHandlers {
  onEvent: (event: CallEvent) => void;
  onAudioFrame: (frame: AudioFrame) => void;
  onRejected: (msg: SessionRejectedMessage) => void;
  onError: (msg: ErrorMessage) => void;
  onClose: (code: number, reason: string) => void;
}

export const DEFAULT_AUDIO_FORMAT_REQUEST: AudioFormatRequest = {
  encoding: "pcm_s16le",
  channels: 1,
  sample_rate_hz: 16000,
  frame_ms: 20,
};

export function defaultWebSocketUrl(): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/ws/call`;
}

export async function fetchBackendHealth(): Promise<HealthResponse> {
  const res = await fetch("/api/health", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`Health check failed (${res.status})`);
  }
  return (await res.json()) as HealthResponse;
}

// Ticket #3: read safe public TTS provider readiness and EN/HI/HX synthetic samples.
export async function fetchTtsStatus(): Promise<TtsStatusResponse> {
  const res = await fetch("/api/tts/status", { cache: "no-store" });
  if (!res.ok) {
    throw new Error(`TTS status failed (${res.status})`);
  }
  return (await res.json()) as TtsStatusResponse;
}

export class CallClient {
  private ws: WebSocket | null = null;
  private inboundSeq = 0;
  private reqCounter = 0;
  private handlers: CallClientHandlers;
  private minValidGeneration = 1;
  private wsUrl: string;
  private wsFactory: (url: string) => WebSocket;
  private endWaiters: Array<() => void> = [];

  constructor(
    handlers: CallClientHandlers,
    options?: { wsUrl?: string; wsFactory?: (url: string) => WebSocket },
  ) {
    this.handlers = handlers;
    this.wsUrl = options?.wsUrl ?? defaultWebSocketUrl();
    this.wsFactory = options?.wsFactory ?? ((url) => new WebSocket(url));
  }

  get isOpen(): boolean {
    return this.ws !== null && this.ws.readyState === WebSocket.OPEN;
  }

  private nextRequestId(prefix: string): string {
    this.reqCounter += 1;
    return `${prefix}_${this.reqCounter}`;
  }

  setMinValidGeneration(gen: number): void {
    this.minValidGeneration = Math.max(this.minValidGeneration, gen);
  }

  async connectAndStart(
    audio: AudioFormatRequest = DEFAULT_AUDIO_FORMAT_REQUEST,
    mode: "live" | "fixture" = "live",
    // Ticket #2: optional provider selection and fixture ID (backward compatible).
    options?: { providers?: ProviderSelection; fixtureId?: string },
  ): Promise<void> {
    this.close();
    this.inboundSeq = 0;
    this.minValidGeneration = 1;

    await new Promise<void>((resolve, reject) => {
      const ws = this.wsFactory(this.wsUrl);
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      let settled = false;

      ws.onopen = () => {
        ws.send(
          JSON.stringify({
            type: "session.start",
            request_id: this.nextRequestId("start"),
            mode,
            recording_consent: false,
            audio,
            ...(options?.providers ? { providers: options.providers } : {}),
            ...(options?.fixtureId ? { fixture_id: options.fixtureId } : {}),
          }),
        );
      };

      ws.onmessage = (ev: MessageEvent) => {
        if (ev.data instanceof ArrayBuffer) {
          try {
            const frame = decodeAudioFrame(ev.data);
            if (frame.playbackGeneration < this.minValidGeneration) {
              return;
            }
            this.handlers.onAudioFrame(frame);
          } catch (err) {
            this.handlers.onError({
              type: "error",
              code: "invalid_server_audio_frame",
              message: err instanceof Error ? err.message : "Failed to decode audio frame.",
              fatal: false,
            });
          }
          return;
        }

        if (typeof ev.data !== "string") return;
        let parsed: unknown;
        try {
          parsed = JSON.parse(ev.data);
        } catch {
          return;
        }

        if (isSessionRejected(parsed)) {
          this.handlers.onRejected(parsed);
          if (!settled) {
            settled = true;
            reject(new Error(parsed.message));
          }
          return;
        }

        if (isErrorMessage(parsed)) {
          this.handlers.onError(parsed);
          if (parsed.fatal && !settled) {
            settled = true;
            reject(new Error(parsed.message));
          }
          return;
        }

        if (isCallEvent(parsed)) {
          if (parsed.type === "playback.cancelled") {
            const minValid = parsed.payload.min_valid_generation;
            if (typeof minValid === "number") {
              this.setMinValidGeneration(minValid);
            }
          }
          if (parsed.type === "session.started" && !settled) {
            settled = true;
            resolve();
          }
          if (parsed.type === "session.ended") {
            this.resolveEndWaiters();
          }
          this.handlers.onEvent(parsed);
        }
      };

      ws.onerror = () => {
        if (!settled) {
          settled = true;
          reject(new Error("Could not connect to the local backend WebSocket."));
        }
      };

      ws.onclose = (ev: CloseEvent) => {
        if (this.ws === ws) {
          this.ws = null;
        }
        this.resolveEndWaiters();
        if (!settled) {
          settled = true;
          reject(new Error(ev.reason || `WebSocket closed (${ev.code}).`));
        }
        this.handlers.onClose(ev.code, ev.reason);
      };
    });
  }

  sendInboundAudio(pcmBytes: Uint8Array, sampleOffset: number, synthetic = false): void {
    if (!this.isOpen || !this.ws) return;
    this.inboundSeq += 1;
    const raw = encodeAudioFrame({
      direction: AudioDirection.INBOUND,
      sequence: this.inboundSeq,
      playbackGeneration: 0,
      sampleOffset,
      flags: synthetic ? AudioFrameFlags.SYNTHETIC : AudioFrameFlags.NONE,
      payload: pcmBytes,
    });
    this.ws.send(raw);
  }

  startTurn(turnId?: string): void {
    this.sendControl({
      type: "turn.start",
      request_id: this.nextRequestId("turn_start"),
      ...(turnId ? { turn_id: turnId } : {}),
    });
  }

  endTurn(text?: string): void {
    this.sendControl({
      type: "turn.end",
      request_id: this.nextRequestId("turn_end"),
      ...(text ? { text } : {}),
    });
  }

  submitTextTurn(text: string): void {
    this.sendControl({
      type: "turn.text",
      request_id: this.nextRequestId("turn_text"),
      text,
    });
  }

  // Ticket #3: send an operator-supplied reply directly through the active TTS playback queue.
  synthesizeReply(params: {
    text: string;
    language?: string;
    provider?: string;
    voice?: string;
  }): void {
    this.sendControl({
      type: "tts.synthesize",
      request_id: this.nextRequestId("tts"),
      text: params.text,
      ...(params.language ? { language: params.language } : {}),
      ...(params.provider ? { provider: params.provider } : {}),
      ...(params.voice ? { voice: params.voice } : {}),
    });
  }

  sendPlaybackAck(payload: {
    playbackGeneration: number;
    turnId: string | null;
    renderedSampleOffset: number;
    totalRenderedSamples: number;
    firstRendered: boolean;
    isComplete: boolean;
  }): void {
    if (payload.playbackGeneration < this.minValidGeneration) {
      return;
    }
    this.sendControl({
      type: "playback.ack",
      turn_id: payload.turnId,
      playback_generation: payload.playbackGeneration,
      rendered_sample_offset: payload.renderedSampleOffset,
      total_rendered_samples: payload.totalRenderedSamples,
      first_rendered: payload.firstRendered,
      is_complete: payload.isComplete,
      client_monotonic_ms: Math.round(performance.now() * 1000) / 1000,
    });
  }

  cancelPlayback(playbackGeneration?: number, reason = "operator_cancel"): void {
    if (playbackGeneration && playbackGeneration > 0) {
      this.setMinValidGeneration(playbackGeneration + 1);
    }
    this.sendControl({
      type: "playback.cancel",
      request_id: this.nextRequestId("cancel"),
      ...(playbackGeneration ? { playback_generation: playbackGeneration } : {}),
      reason,
    });
  }

  // Ticket #7: live turn-taking threshold update during an active call.
  updateTurnTakingConfig(params: {
    completeSilenceMs?: number;
    unfinishedSilenceMs?: number;
    backchannelMaxMs?: number;
  }): void {
    this.sendControl({
      type: "turntaking.config",
      request_id: this.nextRequestId("tt_cfg"),
      ...(params.completeSilenceMs !== undefined
        ? { complete_silence_ms: params.completeSilenceMs }
        : {}),
      ...(params.unfinishedSilenceMs !== undefined
        ? { unfinished_silence_ms: params.unfinishedSilenceMs }
        : {}),
      ...(params.backchannelMaxMs !== undefined
        ? { backchannel_max_ms: params.backchannelMaxMs }
        : {}),
    });
  }

  // Ticket #8: live lookup delay & slow-update threshold update during an active call.
  updateLookupConfig(params: {
    lookupDelayMs?: number;
    slowUpdateMs?: number;
  }): void {
    this.sendControl({
      type: "lookup.config",
      request_id: this.nextRequestId("lk_cfg"),
      ...(params.lookupDelayMs !== undefined
        ? { lookup_delay_ms: params.lookupDelayMs }
        : {}),
      ...(params.slowUpdateMs !== undefined
        ? { slow_update_ms: params.slowUpdateMs }
        : {}),
    });
  }

  // Ticket #7: evaluate a caller barge-in event during active playback.
  evaluateInterruption(params: {
    text?: string;
    speechDurationMs: number;
    onsetMs?: number;
    renderedSampleOffset?: number;
    totalSamples?: number;
    alignmentAvailable?: boolean;
  }): void {
    this.sendControl({
      type: "interruption.evaluate",
      request_id: this.nextRequestId("int_eval"),
      ...(params.text !== undefined ? { text: params.text } : {}),
      speech_duration_ms: params.speechDurationMs,
      ...(params.onsetMs !== undefined ? { onset_ms: params.onsetMs } : {}),
      ...(params.renderedSampleOffset !== undefined
        ? { rendered_sample_offset: params.renderedSampleOffset }
        : {}),
      ...(params.totalSamples !== undefined ? { total_samples: params.totalSamples } : {}),
      ...(params.alignmentAvailable !== undefined
        ? { alignment_available: params.alignmentAvailable }
        : {}),
    });
  }

  callReady(): void {
    this.sendControl({ type: "call.ready" });
  }

  syncClock(): void {
    this.sendControl({
      type: "clock.sync",
      sync_id: this.nextRequestId("sync"),
      client_monotonic_ms: Math.round(performance.now() * 1000) / 1000,
    });
  }

  endSession(reason = "hangup"): void {
    this.sendControl({
      type: "session.end",
      request_id: this.nextRequestId("end"),
      reason,
    });
  }

  async endSessionAndWait(reason = "hangup", timeoutMs = 400): Promise<void> {
    if (!this.isOpen) return;
    await new Promise<void>((resolve) => {
      let finished = false;
      const done = () => {
        if (finished) return;
        finished = true;
        window.clearTimeout(timer);
        resolve();
      };
      const timer = window.setTimeout(done, timeoutMs);
      this.endWaiters.push(done);
      this.endSession(reason);
    });
  }

  private resolveEndWaiters(): void {
    const waiters = this.endWaiters;
    this.endWaiters = [];
    for (const notify of waiters) {
      notify();
    }
  }

  close(): void {
    this.resolveEndWaiters();
    if (this.ws) {
      const ws = this.ws;
      this.ws = null;
      if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
        ws.close(1000, "client_close");
      }
    }
  }

  private sendControl(payload: Record<string, unknown>): void {
    if (!this.isOpen || !this.ws) return;
    this.ws.send(JSON.stringify(payload));
  }
}

/**
 * Probes the single-session guard by opening a second WebSocket while a call is active.
 */
export async function probeSecondSessionRejection(
  wsUrl: string = defaultWebSocketUrl(),
): Promise<{ rejected: boolean; code: string; message: string }> {
  return new Promise((resolve) => {
    const probe = new WebSocket(wsUrl);
    let done = false;
    const finish = (result: { rejected: boolean; code: string; message: string }) => {
      if (done) return;
      done = true;
      if (probe.readyState === WebSocket.OPEN || probe.readyState === WebSocket.CONNECTING) {
        probe.close();
      }
      resolve(result);
    };

    probe.onopen = () => {
      probe.send(
        JSON.stringify({
          type: "session.start",
          request_id: "probe_second_session",
          mode: "live",
          recording_consent: false,
          audio: DEFAULT_AUDIO_FORMAT_REQUEST,
        }),
      );
    };
    probe.onmessage = (ev) => {
      if (typeof ev.data !== "string") return;
      try {
        const msg = JSON.parse(ev.data);
        if (isSessionRejected(msg)) {
          finish({ rejected: true, code: msg.code, message: msg.message });
        } else if (isCallEvent(msg) && msg.type === "session.started") {
          probe.send(JSON.stringify({ type: "session.end", reason: "probe_unexpected" }));
          finish({
            rejected: false,
            code: "unexpected_start",
            message: "Second session was unexpectedly accepted.",
          });
        }
      } catch {
        // Ignore malformed probe response.
      }
    };
    probe.onclose = (ev) => {
      finish({
        rejected: ev.code === 4409,
        code: `close_${ev.code}`,
        message: ev.reason || `Probe closed with code ${ev.code}`,
      });
    };
    probe.onerror = () => {
      finish({ rejected: false, code: "ws_error", message: "Probe WebSocket failed." });
    };
  });
}
