/**
 * Browser AudioWorklet + microphone lifecycle manager.
 *
 * Guarantees:
 * - Audio remains strictly transient in memory.
 * - Denied/missing microphones yield structured, actionable recovery steps.
 * - Hang-up stops every MediaStreamTrack, disconnects nodes, and clears queued playback audio.
 * - Supports starting a second call cleanly without reloading the page.
 */

import type { AudioFormat } from "../contracts/protocol.ts";
import { startCallSounds, type BackchannelBank, type CallSoundOptions } from "./callSounds.ts";

export type MicErrorCode =
  | "permission_denied"
  | "device_not_found"
  | "device_busy"
  | "unsupported_browser"
  | "unknown_mic_error";

export interface MicErrorInfo {
  code: MicErrorCode;
  title: string;
  message: string;
  recoverySteps: string[];
}

export interface PlaybackAckPayload {
  playbackGeneration: number;
  turnId: string | null;
  renderedSampleOffset: number;
  totalRenderedSamples: number;
  firstRendered: boolean;
  isComplete: boolean;
}

export interface AudioLevelPayload {
  inputLevel: number;
  outputLevel: number;
}

export interface AudioEngineCallbacks {
  onCaptureFrame: (pcmBytes: Uint8Array, sampleOffset: number) => void;
  onPlaybackAck: (ack: PlaybackAckPayload) => void;
  onFlushed?: (minValidGeneration: number, totalRenderedSamples: number) => void;
  onAudioLevel?: (levels: AudioLevelPayload) => void;
}

export function classifyMicrophoneError(err: unknown): MicErrorInfo {
  const domErr = err as { name?: string; message?: string } | null;
  const name = domErr?.name ?? "";

  if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
    return {
      code: "permission_denied",
      title: "Microphone permission denied",
      message: "The browser blocked microphone access, so live capture could not start.",
      recoverySteps: [
        "Click the lock/microphone icon in your browser address bar and set Microphone to Allow.",
        "On Windows, confirm Settings -> Privacy & security -> Microphone allows desktop apps and your browser.",
        "Click Retry Microphone to start the call again without reloading this page.",
      ],
    };
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return {
      code: "device_not_found",
      title: "No microphone found",
      message: "No audio input device was detected by the browser.",
      recoverySteps: [
        "Connect or enable a microphone in Windows Sound settings.",
        "Confirm it is selected as the default recording device.",
        "Click Retry Microphone once connected.",
      ],
    };
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return {
      code: "device_busy",
      title: "Microphone is busy",
      message: "Another app or browser tab may be holding the microphone exclusively.",
      recoverySteps: [
        "Close other conferencing or recording apps using the microphone.",
        "Click Retry Microphone to acquire the device again.",
      ],
    };
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
    return {
      code: "unsupported_browser",
      title: "Microphone API unavailable",
      message: "This browser context cannot access getUserMedia (use http://localhost:5173 or http://127.0.0.1:5173).",
      recoverySteps: [
        "Open the app via http://127.0.0.1:5173 or http://localhost:5173 in a modern Chromium/Edge/Firefox browser.",
      ],
    };
  }
  return {
    code: "unknown_mic_error",
    title: "Could not start microphone",
    message: domErr?.message || "Unexpected microphone initialization error.",
    recoverySteps: ["Check browser and Windows microphone permissions, then click Retry Microphone."],
  };
}

export class AudioEngine {
  private sounds?: ReturnType<typeof startCallSounds>;
  private context: AudioContext | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private mediaStream: MediaStream | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private workletLoaded = false;
  private callbacks: AudioEngineCallbacks;
  public nativeSampleRate = 0;

  constructor(callbacks: AudioEngineCallbacks) {
    this.callbacks = callbacks;
  }

  async acquireAndStart(format: AudioFormat, soundOptions?: Partial<CallSoundOptions>): Promise<number> {
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      throw Object.assign(new Error("getUserMedia unavailable"), { name: "UnsupportedBrowser" });
    }

    // Request microphone permission first so denied mic fails fast before starting worklet graph.
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
      video: false,
    });
    this.mediaStream = stream;

    try {
      if (!this.context || this.context.state === "closed") {
        this.context = new AudioContext({ sampleRate: format.sample_rate_hz });
        this.workletLoaded = false;
      }
      if (this.context.state === "suspended") {
        await this.context.resume();
      }
      this.nativeSampleRate = this.context.sampleRate;

      if (!this.workletLoaded) {
        await this.context.audioWorklet.addModule("/pcm-worklet-processor.js");
        this.workletLoaded = true;
      }

      this.workletNode = new AudioWorkletNode(this.context, "pcm-duplex-processor", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [1],
        processorOptions: {
          targetSampleRate: format.sample_rate_hz,
          frameSamples: format.samples_per_frame,
        },
      });

      this.workletNode.port.onmessage = (event: MessageEvent) => {
        const msg = event.data;
        if (!msg || typeof msg !== "object") return;
        if (msg.type === "capture-frame") {
          this.callbacks.onCaptureFrame(new Uint8Array(msg.pcmBuffer), msg.sampleOffset);
        } else if (msg.type === "playback-ack") {
          this.callbacks.onPlaybackAck({
            playbackGeneration: msg.playbackGeneration,
            turnId: msg.turnId ?? null,
            renderedSampleOffset: msg.renderedSampleOffset,
            totalRenderedSamples: msg.totalRenderedSamples,
            firstRendered: Boolean(msg.firstRendered),
            isComplete: Boolean(msg.isComplete),
          });
        } else if (msg.type === "flushed") {
          this.callbacks.onFlushed?.(msg.minValidGeneration, msg.totalRenderedSamples);
        } else if (msg.type === "audio-level") {
          const outLvl = typeof msg.outputRms === "number" ? msg.outputRms : 0;
          this.sounds?.onOutputLevel(outLvl);
          this.callbacks.onAudioLevel?.({
            inputLevel: typeof msg.inputRms === "number" ? msg.inputRms : 0,
            outputLevel: outLvl,
          });
        }
      };

      this.sourceNode = this.context.createMediaStreamSource(stream);
      this.sourceNode.connect(this.workletNode);
      this.workletNode.connect(this.context.destination);
      if (typeof this.context.createBuffer === "function") {
        this.sounds = startCallSounds(this.context, soundOptions);
      }

      this.workletNode.port.postMessage({ type: "reset-session" });
      this.workletNode.port.postMessage({
        type: "configure",
        targetSampleRate: format.sample_rate_hz,
        frameSamples: format.samples_per_frame,
      });
      this.workletNode.port.postMessage({ type: "set-capturing", capturing: true });
      return this.nativeSampleRate;
    } catch (err) {
      await this.stopAndRelease();
      throw err;
    }
  }

  onCallEvent(type: string, payload?: Record<string, unknown>): void {
    this.sounds?.event(type, payload);
  }

  loadBackchannels(bank: BackchannelBank): void {
    this.sounds?.loadBackchannels(bank);
  }

  updateCallSounds(next: Partial<CallSoundOptions>): void {
    this.sounds?.update(next);
  }

  enqueuePlayback(
    pcmBytes: Uint8Array,
    generation: number,
    sampleOffset: number,
    isFinal: boolean,
    turnId: string | null,
  ): void {
    if (!this.workletNode) return;
    this.sounds?.onAudioEnqueued();
    // Copy into a tightly bounded ArrayBuffer so byteOffset is always 0 and transferable.
    const owned = new Uint8Array(pcmBytes.byteLength);
    owned.set(pcmBytes);
    this.workletNode.port.postMessage(
      {
        type: "enqueue",
        generation,
        sampleOffset,
        isFinal,
        turnId,
        pcmBuffer: owned.buffer,
      },
      [owned.buffer],
    );
  }

  flushPlayback(minValidGeneration?: number): void {
    this.sounds?.stopTyping();
    this.workletNode?.port.postMessage({
      type: "flush",
      minValidGeneration,
    });
  }

  setCapturing(capturing: boolean): void {
    this.workletNode?.port.postMessage({ type: "set-capturing", capturing });
  }

  async stopAndRelease(): Promise<void> {
    this.sounds?.dispose();
    this.sounds = undefined;
    if (this.workletNode) {
      this.workletNode.port.postMessage({ type: "set-capturing", capturing: false });
      this.workletNode.port.postMessage({ type: "flush" });
      this.workletNode.port.postMessage({ type: "reset-session" });
      this.workletNode.port.onmessage = null;
      try {
        this.workletNode.disconnect();
      } catch {
        // Already disconnected.
      }
      this.workletNode = null;
    }
    if (this.sourceNode) {
      try {
        this.sourceNode.disconnect();
      } catch {
        // Already disconnected.
      }
      this.sourceNode = null;
    }
    if (this.mediaStream) {
      for (const track of this.mediaStream.getTracks()) {
        track.stop();
      }
      this.mediaStream = null;
    }
    // Close the AudioContext on hang-up so consecutive calls never leak hardware contexts
    // and can negotiate a different sample rate cleanly on the next session.
    if (this.context) {
      const ctx = this.context;
      this.context = null;
      this.workletLoaded = false;
      this.nativeSampleRate = 0;
      if (ctx.state !== "closed" && typeof ctx.close === "function") {
        try {
          await ctx.close();
        } catch {
          // Ignore close errors on teardown.
        }
      }
    }
  }
}
