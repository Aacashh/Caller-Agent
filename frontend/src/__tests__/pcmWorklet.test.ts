import { describe, expect, it } from "vitest";
import workletSource from "../../public/pcm-worklet-processor.js?raw";

interface AckMessage {
  type: "playback-ack";
  playbackGeneration: number;
  turnId: string | null;
  renderedSampleOffset: number;
  totalRenderedSamples: number;
  firstRendered: boolean;
  isComplete: boolean;
}

interface WorkletInstance {
  port: {
    onmessage: ((event: { data: Record<string, unknown> }) => void) | null;
    postMessage: (msg: Record<string, unknown>) => void;
  };
  process: (inputs: Float32Array[][], outputs: Float32Array[][]) => boolean;
}

function loadProcessor(contextSampleRate: number, targetSampleRate: number) {
  const source = workletSource;
  const posted: Array<Record<string, unknown>> = [];
  let ProcessorCtor: (new (options: Record<string, unknown>) => WorkletInstance) | null = null;

  class BaseAudioWorkletProcessor {
    port: WorkletInstance["port"] = {
      onmessage: null,
      postMessage: (msg) => posted.push(msg),
    };
  }

  const factory = new Function(
    "AudioWorkletProcessor",
    "sampleRate",
    "registerProcessor",
    source,
  );
  factory(
    BaseAudioWorkletProcessor,
    contextSampleRate,
    (_name: string, ctor: new (options: Record<string, unknown>) => WorkletInstance) => {
      ProcessorCtor = ctor;
    },
  );
  if (!ProcessorCtor) {
    throw new Error("Processor was not registered.");
  }
  const instance = new (ProcessorCtor as new (
    options: Record<string, unknown>,
  ) => WorkletInstance)({
    processorOptions: {
      targetSampleRate,
      frameSamples: Math.round((targetSampleRate * 20) / 1000),
    },
  });
  return { instance, posted };
}

describe("pcm-duplex-processor playback resampling", () => {
  const cases: Array<[number, number]> = [
    [16000, 16000],
    [48000, 16000],
    [44100, 16000],
    [44100, 24000],
    [16000, 24000],
  ];

  for (const [contextRate, targetRate] of cases) {
    it(`renders full stream and completes at context=${contextRate}Hz target=${targetRate}Hz`, () => {
      const { instance, posted } = loadProcessor(contextRate, targetRate);
      const totalSamples = 200;
      const pcm = new Int16Array(totalSamples);
      for (let i = 0; i < totalSamples; i += 1) {
        pcm[i] = Math.round(Math.sin((i / 10) * Math.PI) * 16000);
      }

      instance.port.onmessage?.({
        data: {
          type: "enqueue",
          generation: 1,
          sampleOffset: 0,
          isFinal: true,
          turnId: "turn_0001",
          pcmBuffer: pcm.buffer,
        },
      });

      const outBlock = new Float32Array(128);
      const seenValues = new Set<number>();
      let iterations = 0;
      while (iterations < 100) {
        iterations += 1;
        outBlock.fill(0);
        instance.process([[]], [[outBlock]]);
        for (const s of outBlock) {
          if (s !== 0) seenValues.add(Math.round(s * 10000));
        }
        const completed = posted.some(
          (m) => m.type === "playback-ack" && m.isComplete === true,
        );
        if (completed) break;
      }

      const acks = posted.filter((m): m is AckMessage & Record<string, unknown> => m.type === "playback-ack");
      expect(seenValues.size).toBeGreaterThan(5);
      expect(acks.filter((a) => a.firstRendered)).toHaveLength(1);
      expect(acks.filter((a) => a.isComplete)).toHaveLength(1);
      const finalAck = acks.find((a) => a.isComplete);
      expect(finalAck?.renderedSampleOffset).toBe(totalSamples);
      expect(finalAck?.turnId).toBe("turn_0001");
    });
  }

  it("linearly interpolates between adjacent samples when upsampling 24kHz to 48kHz", () => {
    const { instance } = loadProcessor(48000, 24000);
    const pcm = new Int16Array([0, 16384, 0, -16384]);
    instance.port.onmessage?.({
      data: {
        type: "enqueue",
        generation: 1,
        sampleOffset: 0,
        isFinal: true,
        turnId: "turn_interp",
        pcmBuffer: pcm.buffer,
      },
    });
    const out = new Float32Array(8);
    instance.process([[]], [[out]]);
    expect(out[0]).toBeCloseTo(0, 4);
    expect(out[1]).toBeCloseTo(0.25, 3);
    expect(out[2]).toBeCloseTo(0.5, 3);
    expect(out[3]).toBeCloseTo(0.25, 3);
  });
});
