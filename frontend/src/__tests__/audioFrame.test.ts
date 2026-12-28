import { describe, expect, it } from "vitest";
import {
  AUDIO_FRAME_HEADER_SIZE,
  AudioDirection,
  AudioFrameFlags,
  decodeAudioFrame,
  encodeAudioFrame,
} from "../contracts/audioFrame.ts";

describe("CA01 audio frame wire format", () => {
  it("encodes and decodes inbound and outbound frames with a 24-byte header", () => {
    const samples = new Int16Array([0, 1200, -1200, 32767]);
    const payload = new Uint8Array(samples.buffer);

    const encodedInbound = encodeAudioFrame({
      direction: AudioDirection.INBOUND,
      sequence: 1,
      playbackGeneration: 0,
      sampleOffset: 0,
      flags: AudioFrameFlags.SYNTHETIC,
      payload,
    });
    expect(encodedInbound.byteLength).toBe(AUDIO_FRAME_HEADER_SIZE + payload.byteLength);

    const decodedInbound = decodeAudioFrame(encodedInbound);
    expect(decodedInbound.direction).toBe(AudioDirection.INBOUND);
    expect(decodedInbound.sequence).toBe(1);
    expect(decodedInbound.playbackGeneration).toBe(0);
    expect(decodedInbound.sampleOffset).toBe(0);
    expect(decodedInbound.flags).toBe(AudioFrameFlags.SYNTHETIC);
    expect(Array.from(decodedInbound.payload)).toEqual(Array.from(payload));

    const encodedOutbound = encodeAudioFrame({
      direction: AudioDirection.OUTBOUND,
      sequence: 7,
      playbackGeneration: 2,
      sampleOffset: 640,
      flags: AudioFrameFlags.END_OF_STREAM | AudioFrameFlags.SYNTHETIC,
      payload,
    });
    const decodedOutbound = decodeAudioFrame(encodedOutbound);
    expect(decodedOutbound.direction).toBe(AudioDirection.OUTBOUND);
    expect(decodedOutbound.sequence).toBe(7);
    expect(decodedOutbound.playbackGeneration).toBe(2);
    expect(decodedOutbound.sampleOffset).toBe(640);
    expect(decodedOutbound.flags).toBe(AudioFrameFlags.END_OF_STREAM | AudioFrameFlags.SYNTHETIC);
  });

  it("rejects mismatched magic, invalid generations, and unaligned PCM payload", () => {
    const bad = new ArrayBuffer(24);
    new Uint8Array(bad).set([66, 65, 68, 33]);
    expect(() => decodeAudioFrame(bad)).toThrow(/magic/i);

    expect(() =>
      encodeAudioFrame({
        direction: AudioDirection.INBOUND,
        sequence: 1,
        playbackGeneration: 1,
        sampleOffset: 0,
        flags: 0,
        payload: new Uint8Array([0, 0]),
      }),
    ).toThrow(/playbackGeneration=0/);

    expect(() =>
      encodeAudioFrame({
        direction: AudioDirection.OUTBOUND,
        sequence: 1,
        playbackGeneration: 0,
        sampleOffset: 0,
        flags: 0,
        payload: new Uint8Array([0, 0]),
      }),
    ).toThrow(/playbackGeneration>=1/);

    expect(() =>
      encodeAudioFrame({
        direction: AudioDirection.INBOUND,
        sequence: 1,
        playbackGeneration: 0,
        sampleOffset: 0,
        flags: 0,
        payload: new Uint8Array([1, 2, 3]),
      }),
    ).toThrow(/even/i);
  });
});
