// LiveKit Agents clips (see public/livekit/NOTICE). Output only, outside the PCM capture graph.
// Normalizes the quiet office-ambience.ogg (-55.4 dBFS RMS) to realistic call-center levels,
// ducks gently during assistant speech, and plays keyboard typing during thinking/lookup waits.

export type AmbiencePreset = "off" | "office" | "call_center" | "comfort_noise";

export interface CallSoundOptions {
  preset: AmbiencePreset;
  volume: number; // 0..1
  typingEnabled: boolean;
  backchannelsEnabled: boolean;
}

export interface BackchannelClip {
  text: string;
  pcm_b64: string;
}

export interface BackchannelBank {
  sample_rate_hz: number;
  listening: BackchannelClip[];
  thinking: BackchannelClip[];
}

export const DEFAULT_CALL_SOUND_OPTIONS: CallSoundOptions = {
  preset: "office",
  volume: 0.65,
  typingEnabled: true,
  backchannelsEnabled: true,
};

const AMBIENCE_TARGET_RMS: Record<AmbiencePreset, number> = {
  off: 0,
  comfort_noise: 0,
  office: 0.032, // ~ -30 dBFS
  call_center: 0.062, // ~ -24 dBFS
};

const AMBIENCE_FALLBACK_GAIN: Record<AmbiencePreset, number> = {
  off: 0,
  comfort_noise: 0,
  office: 18,
  call_center: 25,
};

const COMFORT_NOISE_GAIN: Record<AmbiencePreset, number> = {
  off: 0,
  comfort_noise: 1.0,
  office: 0.35,
  call_center: 0.5,
};

const DUCK_MULTIPLIER = 0.62;
const TYPING_DELAY_MS = 350;
const THINKING_CUE_DELAY_MS = 220;
const THINKING_CUE_COOLDOWN_MS = 4000;
const TOOL_TYPING_FALLBACK_MS = 160;
const SPEECH_ACTIVE_RMS_THRESHOLD = 0.004;

export function pcm16Base64ToAudioBuffer(
  context: AudioContext,
  pcmB64: string,
  sampleRateHz: number,
): AudioBuffer | null {
  if (!pcmB64 || typeof context.createBuffer !== "function" || typeof atob !== "function") {
    return null;
  }
  try {
    const raw = atob(pcmB64);
    const sampleCount = Math.floor(raw.length / 2);
    if (sampleCount <= 0) return null;
    const bytes = new Uint8Array(sampleCount * 2);
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = raw.charCodeAt(i);
    }
    const int16 = new Int16Array(bytes.buffer);
    const rate = sampleRateHz > 0 ? sampleRateHz : context.sampleRate || 16000;
    const buffer = context.createBuffer(1, sampleCount, rate);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < sampleCount; i += 1) {
      channel[i] = int16[i] / 32768;
    }
    return buffer;
  } catch {
    return null;
  }
}

export function measureBufferRms(buffer: AudioBuffer | null | undefined): number | null {
  if (!buffer || typeof buffer.getChannelData !== "function" || !buffer.length) {
    return null;
  }
  const data = buffer.getChannelData(0);
  if (!data || data.length === 0) return null;
  let sumSq = 0;
  for (let i = 0; i < data.length; i += 1) {
    sumSq += data[i] * data[i];
  }
  const rms = Math.sqrt(sumSq / data.length);
  return rms > 1e-7 ? rms : null;
}

function clampVolume(v: number): number {
  if (!Number.isFinite(v)) return DEFAULT_CALL_SOUND_OPTIONS.volume;
  return Math.max(0, Math.min(1, v));
}

export function startCallSounds(
  context: AudioContext,
  initialOptions?: Partial<CallSoundOptions>,
) {
  let opts: CallSoundOptions = {
    preset: initialOptions?.preset ?? DEFAULT_CALL_SOUND_OPTIONS.preset,
    volume: clampVolume(initialOptions?.volume ?? DEFAULT_CALL_SOUND_OPTIONS.volume),
    typingEnabled: initialOptions?.typingEnabled ?? DEFAULT_CALL_SOUND_OPTIONS.typingEnabled,
    backchannelsEnabled:
      initialOptions?.backchannelsEnabled ?? DEFAULT_CALL_SOUND_OPTIONS.backchannelsEnabled,
  };

  // Optional soft compressor on the ambience bus so normalized clips never clip.
  const busOut: AudioNode =
    typeof context.createDynamicsCompressor === "function"
      ? (() => {
          const comp = context.createDynamicsCompressor();
          comp.threshold.value = -12;
          comp.knee.value = 12;
          comp.ratio.value = 4;
          comp.connect(context.destination);
          return comp;
        })()
      : context.destination;

  // Warm 1-pole low-pass comfort noise buffer (~ -36 dBFS RMS at gain=1.0).
  const noise = context.createBuffer(1, context.sampleRate * 2, context.sampleRate);
  const samples = noise.getChannelData(0);
  let lp = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const white = Math.random() * 2 - 1;
    lp = lp * 0.88 + white * 0.12;
    samples[i] = lp * 0.085;
  }

  function loop(buffer: AudioBuffer, initialGain: number): AudioParam {
    const source = context.createBufferSource();
    const gain = context.createGain();
    gain.gain.value = initialGain;
    source.buffer = buffer;
    source.loop = true;
    source.connect(gain).connect(busOut);
    source.start();
    return gain.gain;
  }

  let ducked = false;
  let officeRms: number | null = null;
  let officeGain: AudioParam | undefined;
  let officeFailed = false;
  let typingGain: AudioParam | undefined;
  let timer: number | undefined;
  let waiting = false;

  // Tool-status -> post-speech typing state machine
  let toolPhase: "idle" | "speaking_status" | "waiting_after_status" = "idle";
  let speechAudioObserved = false;

  // Voice-matched engagement cues (listening & thinking)
  let listeningBuffers: AudioBuffer[] = [];
  let thinkingBuffers: AudioBuffer[] = [];
  let listeningIndex = 0;
  let thinkingIndex = 0;
  let lastThinkingCueAt = -THINKING_CUE_COOLDOWN_MS;
  let cueTimer: number | undefined;
  let activeCueSource: AudioBufferSourceNode | null = null;
  let activeCueGain: AudioParam | null = null;

  function computeNoiseGain(): number {
    if (opts.preset === "off" || opts.volume <= 0) return 0;
    const base = officeFailed && (opts.preset === "office" || opts.preset === "call_center")
      ? 1.0
      : COMFORT_NOISE_GAIN[opts.preset];
    return base * opts.volume * (ducked ? DUCK_MULTIPLIER : 1);
  }

  function computeOfficeGain(): number {
    const targetRms = AMBIENCE_TARGET_RMS[opts.preset];
    if (targetRms <= 0 || opts.volume <= 0) return 0;
    const normalized =
      officeRms !== null
        ? Math.min(25, Math.max(0.5, targetRms / officeRms))
        : AMBIENCE_FALLBACK_GAIN[opts.preset];
    return normalized * opts.volume * (ducked ? DUCK_MULTIPLIER : 1);
  }

  function computeTypingGain(): number {
    if (!opts.typingEnabled || !waiting) return 0;
    return 0.35 * Math.max(0.25, opts.volume);
  }

  function applyAmbienceGains(rampSeconds = 0.08): void {
    const now = context.currentTime;
    const nextNoise = computeNoiseGain();
    if (typeof noiseGain.setTargetAtTime === "function") {
      noiseGain.setTargetAtTime(nextNoise, now, rampSeconds);
    } else {
      noiseGain.value = nextNoise;
    }
    if (officeGain) {
      const nextOffice = computeOfficeGain();
      if (typeof officeGain.setTargetAtTime === "function") {
        officeGain.setTargetAtTime(nextOffice, now, rampSeconds);
      } else {
        officeGain.value = nextOffice;
      }
    }
    if (typingGain) {
      const nextTyping = computeTypingGain();
      if (typeof typingGain.setTargetAtTime === "function") {
        typingGain.setTargetAtTime(nextTyping, now, 0.04);
      } else {
        typingGain.value = nextTyping;
      }
    }
  }

  const noiseGain = loop(noise, computeNoiseGain());

  const controller = new AbortController();
  async function clip(name: string) {
    const response = await fetch(`/livekit/${name}.ogg`, { signal: controller.signal });
    if (!response.ok) throw new Error(`Missing call sound (${name}: ${response.status})`);
    return context.decodeAudioData(await response.arrayBuffer());
  }

  // Loading or decoding an optional effect must never delay or interrupt a call.
  void clip("office-ambience")
    .then((buffer) => {
      if (controller.signal.aborted) return;
      officeRms = measureBufferRms(buffer);
      officeGain = loop(buffer, computeOfficeGain());
    })
    .catch((err) => {
      if (controller.signal.aborted) return;
      officeFailed = true;
      console.warn("Could not load office-ambience.ogg; falling back to warm comfort noise.", err);
      applyAmbienceGains(0.1);
    });

  void clip("keyboard-typing")
    .then((buffer) => {
      if (controller.signal.aborted) return;
      typingGain = loop(buffer, computeTypingGain());
    })
    .catch((err) => {
      if (!controller.signal.aborted) {
        console.warn("Could not load keyboard-typing.ogg.", err);
      }
    });

  function startTypingNow() {
    if (!opts.typingEnabled) return;
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timer = undefined;
    }
    waiting = true;
    typingGain?.setTargetAtTime(computeTypingGain(), context.currentTime, 0.04);
  }

  function scheduleTyping(delayMs: number) {
    if (!opts.typingEnabled) return;
    if (timer !== undefined) {
      window.clearTimeout(timer);
    }
    timer = window.setTimeout(() => {
      timer = undefined;
      waiting = true;
      typingGain?.setTargetAtTime(computeTypingGain(), context.currentTime, 0.04);
    }, delayMs);
  }

  function stopTyping() {
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timer = undefined;
    }
    waiting = false;
    typingGain?.setTargetAtTime(0, context.currentTime, 0.012);
  }

  function stopCue() {
    if (cueTimer !== undefined) {
      window.clearTimeout(cueTimer);
      cueTimer = undefined;
    }
    if (activeCueGain) {
      if (typeof activeCueGain.setTargetAtTime === "function") {
        activeCueGain.setTargetAtTime(0, context.currentTime, 0.015);
      } else {
        activeCueGain.value = 0;
      }
      activeCueGain = null;
    }
    if (activeCueSource) {
      const src = activeCueSource;
      activeCueSource = null;
      try {
        src.stop?.();
      } catch {
        // Already stopped.
      }
    }
  }

  function playCueBuffer(buffer: AudioBuffer, gainValue: number): number {
    stopCue();
    const source = context.createBufferSource();
    const gain = context.createGain();
    gain.gain.value = gainValue;
    source.buffer = buffer;
    source.loop = false;
    source.connect(gain).connect(busOut);
    activeCueSource = source;
    activeCueGain = gain.gain;
    source.onended = () => {
      if (activeCueSource === source) {
        activeCueSource = null;
        activeCueGain = null;
      }
    };
    source.start();
    const durationSec = typeof buffer.duration === "number" && Number.isFinite(buffer.duration)
      ? buffer.duration
      : buffer.length / (buffer.sampleRate || context.sampleRate || 16000);
    return Math.max(0, Math.round(durationSec * 1000));
  }

  return {
    loadBackchannels(bank: BackchannelBank) {
      if (!bank) return;
      const rate = bank.sample_rate_hz || context.sampleRate || 16000;
      listeningBuffers = (bank.listening ?? [])
        .map((c) => pcm16Base64ToAudioBuffer(context, c.pcm_b64, rate))
        .filter((b): b is AudioBuffer => b !== null);
      thinkingBuffers = (bank.thinking ?? [])
        .map((c) => pcm16Base64ToAudioBuffer(context, c.pcm_b64, rate))
        .filter((b): b is AudioBuffer => b !== null);
      listeningIndex = 0;
      thinkingIndex = 0;
    },
    onOutputLevel(rms: number) {
      if (rms >= SPEECH_ACTIVE_RMS_THRESHOLD) {
        speechAudioObserved = true;
        return;
      }
      if (toolPhase === "waiting_after_status" && speechAudioObserved && !waiting) {
        startTypingNow();
      }
    },
    onAudioEnqueued() {
      stopCue();
      if (toolPhase === "waiting_after_status") {
        toolPhase = "idle";
        speechAudioObserved = false;
      }
      stopTyping();
    },
    event(type: string, payload?: Record<string, unknown>) {
      if (type === "tts.audio_started" || type === "playback.started") {
        if (!ducked) {
          ducked = true;
          applyAmbienceGains(0.08);
        }
      } else if (
        type === "playback.completed" ||
        type === "playback.cancelled" ||
        type === "turn.ended"
      ) {
        if (ducked) {
          ducked = false;
          applyAmbienceGains(0.15);
        }
      }

      if (type === "agent.backchannel") {
        if (opts.backchannelsEnabled && listeningBuffers.length > 0 && !activeCueSource) {
          const buf = listeningBuffers[listeningIndex % listeningBuffers.length];
          listeningIndex += 1;
          playCueBuffer(buf, 0.55);
        }
        return;
      }

      if (type === "tool.status") {
        stopCue();
        stopTyping();
        toolPhase = "speaking_status";
        speechAudioObserved = false;
        return;
      }

      if (type === "tool.typing") {
        toolPhase = "waiting_after_status";
        if (!speechAudioObserved) {
          scheduleTyping(TOOL_TYPING_FALLBACK_MS);
        }
        return;
      }

      if (type === "turn.ended") {
        toolPhase = "idle";
        speechAudioObserved = false;
        const inboundMs =
          typeof payload?.inbound_duration_ms === "number" ? payload.inbound_duration_ms : null;
        const nowMs = Date.now();
        const canThinkCue =
          opts.backchannelsEnabled &&
          thinkingBuffers.length > 0 &&
          (inboundMs === null || inboundMs >= 800) &&
          nowMs - lastThinkingCueAt >= THINKING_CUE_COOLDOWN_MS;
        if (canThinkCue) {
          stopCue();
          cueTimer = window.setTimeout(() => {
            cueTimer = undefined;
            if (toolPhase !== "idle" || thinkingBuffers.length === 0) return;
            const buf = thinkingBuffers[thinkingIndex % thinkingBuffers.length];
            thinkingIndex += 1;
            lastThinkingCueAt = Date.now();
            const durMs = playCueBuffer(buf, 0.78);
            if (opts.typingEnabled) {
              scheduleTyping(durMs + 80);
            }
          }, THINKING_CUE_DELAY_MS);
        } else if (opts.typingEnabled && timer === undefined) {
          scheduleTyping(TYPING_DELAY_MS);
        }
        return;
      }

      if (type === "lookup.started") {
        if (!opts.typingEnabled || timer !== undefined) return;
        scheduleTyping(TYPING_DELAY_MS);
        return;
      }

      if (type === "tts.first_audio_received" || type === "tts.audio_started") {
        stopCue();
        if (toolPhase === "waiting_after_status") {
          toolPhase = "idle";
          speechAudioObserved = false;
        }
        stopTyping();
        return;
      }

      if (
        [
          "turn.started",
          "lookup.completed",
          "llm.reply_text",
          "playback.cancelled",
          "lookup.superseded",
          "session.ended",
          "error",
        ].includes(type)
      ) {
        toolPhase = "idle";
        speechAudioObserved = false;
        stopCue();
        stopTyping();
      }
    },
    update(next: Partial<CallSoundOptions>) {
      opts = {
        preset: next.preset ?? opts.preset,
        volume: next.volume !== undefined ? clampVolume(next.volume) : opts.volume,
        typingEnabled: next.typingEnabled ?? opts.typingEnabled,
        backchannelsEnabled: next.backchannelsEnabled ?? opts.backchannelsEnabled,
      };
      if (!opts.typingEnabled) {
        stopTyping();
      }
      if (!opts.backchannelsEnabled) {
        stopCue();
      }
      applyAmbienceGains(0.06);
    },
    stopTyping,
    stopCue,
    dispose() {
      controller.abort();
      stopCue();
      stopTyping();
      // AudioEngine closes the dedicated call context, stopping all looping sources.
    },
  };
}
