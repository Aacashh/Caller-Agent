import { afterEach, expect, it, vi } from "vitest";
import { measureBufferRms, startCallSounds } from "../audio/callSounds.ts";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("normalizes quiet office ambience, ducks during speech, types on waits, and updates live", async () => {
  vi.useFakeTimers();
  const gains: { value: number; setTargetAtTime: ReturnType<typeof vi.fn> }[] = [];
  // Simulate the real -55.4 dBFS office-ambience.ogg (RMS ~0.00171).
  const quietOfficeSamples = new Float32Array(256).fill(0.00171);
  const quietOfficeBuffer = {
    length: quietOfficeSamples.length,
    getChannelData: () => quietOfficeSamples,
  } as unknown as AudioBuffer;
  expect(measureBufferRms(quietOfficeBuffer)).toBeCloseTo(0.00171, 5);

  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(1) })));
  let decodeCall = 0;
  const sounds = startCallSounds(
    {
      sampleRate: 16000,
      currentTime: 1,
      destination: {},
      createBuffer: () => ({ getChannelData: () => new Float32Array(10) }),
      createBufferSource: () => ({ connect: (node: unknown) => node, start: vi.fn() }),
      createGain: () => {
        const gain = { value: 0, setTargetAtTime: vi.fn() };
        gains.push(gain);
        return { gain, connect: vi.fn() };
      },
      decodeAudioData: async () => {
        decodeCall += 1;
        return decodeCall === 1 ? quietOfficeBuffer : ({} as AudioBuffer);
      },
    } as unknown as AudioContext,
    { preset: "office", volume: 0.65, typingEnabled: true },
  );

  // Flush clip loading promises (without advancing fake timers past 350ms).
  await vi.advanceTimersByTimeAsync(10);
  // gains[0] = comfort noise, gains[1] = normalized office-ambience.ogg, gains[2] = keyboard-typing.ogg
  expect(gains).toHaveLength(3);
  expect(gains[1].value).toBeGreaterThan(10); // ~18.7 * 0.65 ≈ 12.16 (clearly audible!)
  expect(gains[2].value).toBe(0);

  // Speech starts -> office ambience ducks cleanly.
  sounds.event("tts.audio_started");
  const duckedCall = gains[1].setTargetAtTime.mock.calls.at(-1);
  expect(duckedCall?.[0]).toBeLessThan(gains[1].value);

  // Playback completes -> ambience restores.
  sounds.event("playback.completed");
  const restoredCall = gains[1].setTargetAtTime.mock.calls.at(-1);
  expect(restoredCall?.[0]).toBeCloseTo(gains[1].value, 3);

  // Waiting after turn.ended starts keyboard typing after 350 ms.
  const typing = gains[2].setTargetAtTime;
  typing.mockClear();
  sounds.event("turn.ended");
  await vi.advanceTimersByTimeAsync(300);
  expect(typing).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(60);
  expect(typing).toHaveBeenLastCalledWith(expect.any(Number), 1, 0.04);
  expect(typing.mock.calls.at(-1)?.[0]).toBeGreaterThan(0.15);

  // First audio stops typing immediately.
  sounds.event("tts.first_audio_received");
  expect(typing).toHaveBeenLastCalledWith(0, 1, 0.012);

  // Live update to "call_center" increases ambience gain; "off" mutes to 0.
  sounds.update({ preset: "call_center", volume: 0.8 });
  const callCenterGain = gains[1].setTargetAtTime.mock.calls.at(-1)?.[0] as number;
  expect(callCenterGain).toBeGreaterThan(gains[1].value);

  sounds.update({ preset: "off" });
  expect(gains[1].setTargetAtTime.mock.calls.at(-1)?.[0]).toBe(0);
  expect(gains[0].setTargetAtTime.mock.calls.at(-1)?.[0]).toBe(0);

  sounds.event("lookup.started");
  sounds.dispose();
  expect(vi.getTimerCount()).toBe(0);
});

it("plays keyboard typing right after tool status speech ends and plays backchannel cues", async () => {
  vi.useFakeTimers();
  const gains: { value: number; setTargetAtTime: ReturnType<typeof vi.fn> }[] = [];
  const startedSources: { start: ReturnType<typeof vi.fn>; stop: ReturnType<typeof vi.fn>; loop?: boolean }[] = [];

  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(1) })));
  const sounds = startCallSounds(
    {
      sampleRate: 16000,
      currentTime: 2,
      destination: {},
      createBuffer: (_ch: number, len: number, sr: number) => {
        const arr = new Float32Array(len);
        return { length: len, sampleRate: sr, duration: len / sr, getChannelData: () => arr };
      },
      createBufferSource: () => {
        const src = {
          loop: false,
          start: vi.fn(),
          stop: vi.fn(),
          connect: (node: unknown) => node,
        };
        startedSources.push(src);
        return src;
      },
      createGain: () => {
        const gain = { value: 0, setTargetAtTime: vi.fn() };
        gains.push(gain);
        return { gain, connect: vi.fn() };
      },
      decodeAudioData: async () => ({ length: 16, getChannelData: () => new Float32Array(16) } as unknown as AudioBuffer),
    } as unknown as AudioContext,
    { preset: "office", volume: 0.65, typingEnabled: true, backchannelsEnabled: true },
  );

  await vi.advanceTimersByTimeAsync(10);
  const typing = gains[2].setTargetAtTime;

  // Tool status spoken -> tool.typing arrives -> typing waits until output level drops to 0!
  sounds.event("tool.status", { tool_name: "lookup_emi_record" });
  typing.mockClear();
  sounds.onOutputLevel(0.08);
  sounds.event("tool.typing", { waiting_for_reply: true });
  expect(typing).not.toHaveBeenCalled();

  // Status sentence finishes playing (output level drops) -> typing starts immediately!
  sounds.onOutputLevel(0);
  expect(typing).toHaveBeenLastCalledWith(expect.any(Number), 2, 0.04);
  expect(typing.mock.calls.at(-1)?.[0]).toBeGreaterThan(0.15);

  // Next answer PCM frame arrives -> typing stops immediately!
  sounds.onAudioEnqueued();
  expect(typing).toHaveBeenLastCalledWith(0, 2, 0.012);

  // Load PCM16LE base64 backchannel cues and trigger active-listening + thinking cues.
  const pcmBytes = new Uint8Array(640); // 20ms @ 16kHz
  const b64 = btoa(String.fromCharCode(...pcmBytes));
  sounds.loadBackchannels({
    sample_rate_hz: 16000,
    listening: [{ text: "Uh-huh.", pcm_b64: b64 }],
    thinking: [{ text: "Hmm, okay.", pcm_b64: b64 }],
  });

  const beforeListen = startedSources.length;
  sounds.event("agent.backchannel", { kind: "listening" });
  expect(startedSources.length).toBe(beforeListen + 1);
  expect(startedSources.at(-1)?.start).toHaveBeenCalledTimes(1);

  // Simulate previous cue finishing, then turn.ended triggers thinking cue after 220ms.
  sounds.stopCue();
  const beforeThink = startedSources.length;
  sounds.event("turn.ended", { inbound_duration_ms: 1500 });
  await vi.advanceTimersByTimeAsync(230);
  expect(startedSources.length).toBe(beforeThink + 1);

  // Real TTS arriving stops active cue cleanly.
  const cueSrc = startedSources.at(-1)!;
  sounds.event("tts.first_audio_received");
  expect(cueSrc.stop).toHaveBeenCalledTimes(1);

  sounds.dispose();
  expect(vi.getTimerCount()).toBe(0);
});
