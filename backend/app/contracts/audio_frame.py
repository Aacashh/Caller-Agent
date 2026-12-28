"""Binary WebSocket audio frame contract (CA01 v1).

Fixed 24-byte little-endian header followed by raw PCM16LE mono samples:
  Offset  Size  Type    Field
  0       4     4s      magic = b"CA01"
  4       1     uint8   version = 1
  5       1     uint8   direction (1 = inbound caller->server, 2 = outbound server->caller)
  6       2     uint16  flags (bit 0 = END_OF_STREAM, bit 1 = SYNTHETIC)
  8       4     uint32  sequence (monotonic per direction per session, starting at 1)
  12      4     uint32  playback_generation (0 for inbound; >= 1 for outbound utterances)
  16      8     uint64  sample_offset (0-based sample index; session-monotonic inbound,
                        generation-local outbound)
  24      N     bytes   payload (pcm_s16le mono; N must be divisible by sample_width * channels)
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum, IntFlag

AUDIO_FRAME_MAGIC = b"CA01"
AUDIO_FRAME_VERSION = 1
AUDIO_FRAME_HEADER_FORMAT = "<4sBBHIIQ"
AUDIO_FRAME_HEADER_SIZE = struct.calcsize(AUDIO_FRAME_HEADER_FORMAT)  # 24 bytes
MAX_DEFAULT_FRAME_BYTES = 65_536


class AudioDirection(IntEnum):
    INBOUND = 1   # Caller microphone -> backend
    OUTBOUND = 2  # Backend TTS / canned reply -> caller speakers


class AudioFrameFlags(IntFlag):
    NONE = 0
    END_OF_STREAM = 1 << 0
    SYNTHETIC = 1 << 1


class AudioFrameError(ValueError):
    """Raised when a binary WebSocket audio frame violates the CA01 contract."""


@dataclass(frozen=True, slots=True)
class AudioFrame:
    direction: AudioDirection
    sequence: int
    playback_generation: int
    sample_offset: int
    payload: bytes
    flags: AudioFrameFlags = AudioFrameFlags.NONE
    version: int = AUDIO_FRAME_VERSION

    @property
    def sample_count(self) -> int:
        return len(self.payload) // 2  # pcm_s16le mono (2 bytes per sample)


def encode_audio_frame(frame: AudioFrame, *, sample_alignment_bytes: int = 2) -> bytes:
    """Serialize an AudioFrame into CA01 binary wire format."""
    if frame.version != AUDIO_FRAME_VERSION:
        raise AudioFrameError(f"Unsupported frame version: {frame.version}")
    if frame.sequence < 1 or frame.sequence > 0xFFFFFFFF:
        raise AudioFrameError(f"Invalid frame sequence: {frame.sequence}")
    if frame.playback_generation < 0 or frame.playback_generation > 0xFFFFFFFF:
        raise AudioFrameError(f"Invalid playback_generation: {frame.playback_generation}")
    if frame.sample_offset < 0 or frame.sample_offset > 0xFFFFFFFFFFFFFFFF:
        raise AudioFrameError(f"Invalid sample_offset: {frame.sample_offset}")
    if frame.direction == AudioDirection.INBOUND and frame.playback_generation != 0:
        raise AudioFrameError("Inbound frames must use playback_generation=0.")
    if frame.direction == AudioDirection.OUTBOUND and frame.playback_generation < 1:
        raise AudioFrameError("Outbound frames must use playback_generation>=1.")
    if sample_alignment_bytes > 0 and len(frame.payload) % sample_alignment_bytes != 0:
        raise AudioFrameError(
            f"Payload byte length {len(frame.payload)} is not aligned to "
            f"{sample_alignment_bytes} bytes."
        )

    header = struct.pack(
        AUDIO_FRAME_HEADER_FORMAT,
        AUDIO_FRAME_MAGIC,
        frame.version,
        int(frame.direction),
        int(frame.flags),
        frame.sequence,
        frame.playback_generation,
        frame.sample_offset,
    )
    return header + frame.payload


def decode_audio_frame(
    raw: bytes,
    *,
    max_frame_bytes: int = MAX_DEFAULT_FRAME_BYTES,
    sample_alignment_bytes: int = 2,
) -> AudioFrame:
    """Parse and strictly validate a CA01 binary audio frame."""
    if len(raw) < AUDIO_FRAME_HEADER_SIZE:
        raise AudioFrameError(
            f"Frame too short: expected >= {AUDIO_FRAME_HEADER_SIZE} bytes, got {len(raw)}."
        )
    if len(raw) > max_frame_bytes:
        raise AudioFrameError(
            f"Frame exceeds maximum allowed size ({len(raw)} > {max_frame_bytes} bytes)."
        )

    magic, version, direction_raw, flags_raw, sequence, playback_generation, sample_offset = (
        struct.unpack_from(AUDIO_FRAME_HEADER_FORMAT, raw, 0)
    )
    if magic != AUDIO_FRAME_MAGIC:
        raise AudioFrameError(f"Invalid frame magic: {magic!r}.")
    if version != AUDIO_FRAME_VERSION:
        raise AudioFrameError(f"Unsupported frame version: {version}.")
    try:
        direction = AudioDirection(direction_raw)
    except ValueError as exc:
        raise AudioFrameError(f"Invalid frame direction: {direction_raw}.") from exc
    if sequence < 1:
        raise AudioFrameError(f"Invalid frame sequence: {sequence} (must be >= 1).")
    if direction == AudioDirection.INBOUND and playback_generation != 0:
        raise AudioFrameError("Inbound frame must have playback_generation=0.")
    if direction == AudioDirection.OUTBOUND and playback_generation < 1:
        raise AudioFrameError("Outbound frame must have playback_generation>=1.")
    unknown_flags = flags_raw & ~int(AudioFrameFlags.END_OF_STREAM | AudioFrameFlags.SYNTHETIC)
    if unknown_flags:
        raise AudioFrameError(f"Unknown frame flags: 0x{unknown_flags:04x}.")

    payload = raw[AUDIO_FRAME_HEADER_SIZE:]
    if sample_alignment_bytes > 0 and len(payload) % sample_alignment_bytes != 0:
        raise AudioFrameError(
            f"Payload byte length {len(payload)} is not aligned to "
            f"{sample_alignment_bytes} bytes."
        )

    return AudioFrame(
        direction=direction,
        sequence=sequence,
        playback_generation=playback_generation,
        sample_offset=sample_offset,
        payload=payload,
        flags=AudioFrameFlags(flags_raw),
        version=version,
    )
