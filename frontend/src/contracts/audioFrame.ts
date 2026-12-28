/**
 * TypeScript mirror of backend/app/contracts/audio_frame.py (CA01 binary header v1).
 *
 * 24-byte little-endian header:
 *   0..4   ASCII "CA01"
 *   4      uint8 version (1)
 *   5      uint8 direction (1=inbound, 2=outbound)
 *   6..8   uint16 flags (bit0=END_OF_STREAM, bit1=SYNTHETIC)
 *   8..12  uint32 sequence
 *   12..16 uint32 playback_generation
 *   16..24 uint64 sample_offset
 */

export const AUDIO_FRAME_MAGIC = "CA01";
export const AUDIO_FRAME_VERSION = 1;
export const AUDIO_FRAME_HEADER_SIZE = 24;

export const AudioDirection = {
  INBOUND: 1,
  OUTBOUND: 2,
} as const;

export type AudioDirectionValue = (typeof AudioDirection)[keyof typeof AudioDirection];

export const AudioFrameFlags = {
  NONE: 0,
  END_OF_STREAM: 1 << 0,
  SYNTHETIC: 1 << 1,
} as const;

export interface AudioFrame {
  direction: AudioDirectionValue;
  sequence: number;
  playbackGeneration: number;
  sampleOffset: number;
  flags: number;
  payload: Uint8Array;
}

export function encodeAudioFrame(frame: AudioFrame): ArrayBuffer {
  if (frame.sequence < 1 || frame.sequence > 0xffffffff) {
    throw new RangeError(`Invalid frame sequence: ${frame.sequence}`);
  }
  if (frame.direction === AudioDirection.INBOUND && frame.playbackGeneration !== 0) {
    throw new RangeError("Inbound frames must use playbackGeneration=0.");
  }
  if (frame.direction === AudioDirection.OUTBOUND && frame.playbackGeneration < 1) {
    throw new RangeError("Outbound frames must use playbackGeneration>=1.");
  }
  if (frame.payload.byteLength % 2 !== 0) {
    throw new RangeError("PCM16LE payload byte length must be even.");
  }

  const buffer = new ArrayBuffer(AUDIO_FRAME_HEADER_SIZE + frame.payload.byteLength);
  const view = new DataView(buffer);
  const bytes = new Uint8Array(buffer);

  for (let i = 0; i < 4; i += 1) {
    bytes[i] = AUDIO_FRAME_MAGIC.charCodeAt(i);
  }
  view.setUint8(4, AUDIO_FRAME_VERSION);
  view.setUint8(5, frame.direction);
  view.setUint16(6, frame.flags, true);
  view.setUint32(8, frame.sequence, true);
  view.setUint32(12, frame.playbackGeneration, true);
  view.setBigUint64(16, BigInt(frame.sampleOffset), true);
  bytes.set(frame.payload, AUDIO_FRAME_HEADER_SIZE);

  return buffer;
}

export function decodeAudioFrame(buffer: ArrayBuffer): AudioFrame {
  if (buffer.byteLength < AUDIO_FRAME_HEADER_SIZE) {
    throw new RangeError(`Audio frame too short: ${buffer.byteLength} bytes.`);
  }
  const view = new DataView(buffer);
  const bytes = new Uint8Array(buffer);
  const magic = String.fromCharCode(bytes[0], bytes[1], bytes[2], bytes[3]);
  if (magic !== AUDIO_FRAME_MAGIC) {
    throw new Error(`Invalid audio frame magic: ${magic}`);
  }
  const version = view.getUint8(4);
  if (version !== AUDIO_FRAME_VERSION) {
    throw new Error(`Unsupported audio frame version: ${version}`);
  }
  const directionRaw = view.getUint8(5);
  if (directionRaw !== AudioDirection.INBOUND && directionRaw !== AudioDirection.OUTBOUND) {
    throw new Error(`Invalid audio frame direction: ${directionRaw}`);
  }
  const flags = view.getUint16(6, true);
  const sequence = view.getUint32(8, true);
  if (sequence < 1) {
    throw new Error(`Invalid audio frame sequence: ${sequence}`);
  }
  const playbackGeneration = view.getUint32(12, true);
  if (directionRaw === AudioDirection.INBOUND && playbackGeneration !== 0) {
    throw new Error("Inbound frame must use playbackGeneration=0.");
  }
  if (directionRaw === AudioDirection.OUTBOUND && playbackGeneration < 1) {
    throw new Error("Outbound frame must use playbackGeneration>=1.");
  }
  const sampleOffsetBig = view.getBigUint64(16, true);
  const payload = bytes.slice(AUDIO_FRAME_HEADER_SIZE);
  if (payload.byteLength % 2 !== 0) {
    throw new Error("Audio frame payload byte length is not aligned to 16-bit PCM samples.");
  }

  return {
    direction: directionRaw,
    sequence,
    playbackGeneration,
    sampleOffset: Number(sampleOffsetBig),
    flags,
    payload,
  };
}
