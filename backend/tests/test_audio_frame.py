"""Unit tests for the CA01 binary WebSocket audio frame contract and format negotiation."""

from __future__ import annotations

import struct

import pytest

from app.contracts.audio_frame import (
    AUDIO_FRAME_HEADER_SIZE,
    AUDIO_FRAME_MAGIC,
    AUDIO_FRAME_VERSION,
    AudioDirection,
    AudioFrame,
    AudioFrameError,
    AudioFrameFlags,
    decode_audio_frame,
    encode_audio_frame,
)
from app.contracts.session import (
    AudioFormatRequest,
    UnsupportedAudioFormatError,
    negotiate_audio_format,
)


def test_header_size_is_24_bytes() -> None:
    assert AUDIO_FRAME_HEADER_SIZE == 24


def test_roundtrip_inbound_and_outbound_frames() -> None:
    payload = struct.pack("<4h", 0, 1000, -1000, 32767)
    inbound = AudioFrame(
        direction=AudioDirection.INBOUND,
        sequence=1,
        playback_generation=0,
        sample_offset=0,
        payload=payload,
        flags=AudioFrameFlags.SYNTHETIC,
    )
    raw_in = encode_audio_frame(inbound)
    assert raw_in[:4] == AUDIO_FRAME_MAGIC
    assert len(raw_in) == 24 + len(payload)
    decoded_in = decode_audio_frame(raw_in)
    assert decoded_in == inbound
    assert decoded_in.sample_count == 4

    outbound = AudioFrame(
        direction=AudioDirection.OUTBOUND,
        sequence=42,
        playback_generation=3,
        sample_offset=640,
        payload=payload,
        flags=AudioFrameFlags.END_OF_STREAM | AudioFrameFlags.SYNTHETIC,
    )
    decoded_out = decode_audio_frame(encode_audio_frame(outbound))
    assert decoded_out == outbound


def test_rejects_malformed_frames() -> None:
    with pytest.raises(AudioFrameError, match="short"):
        decode_audio_frame(b"CA01" + b"\x00" * 10)

    bad_magic = b"NOPE" + struct.pack("<BBHIIQ", AUDIO_FRAME_VERSION, 1, 0, 1, 0, 0)
    with pytest.raises(AudioFrameError, match="magic"):
        decode_audio_frame(bad_magic)

    bad_inbound_gen = struct.pack(
        "<4sBBHIIQ", AUDIO_FRAME_MAGIC, AUDIO_FRAME_VERSION, 1, 0, 1, 2, 0
    )
    with pytest.raises(AudioFrameError, match="playback_generation=0"):
        decode_audio_frame(bad_inbound_gen)

    bad_outbound_gen = struct.pack(
        "<4sBBHIIQ", AUDIO_FRAME_MAGIC, AUDIO_FRAME_VERSION, 2, 0, 1, 0, 0
    )
    with pytest.raises(AudioFrameError, match="playback_generation>=1"):
        decode_audio_frame(bad_outbound_gen)

    odd_payload = struct.pack(
        "<4sBBHIIQ", AUDIO_FRAME_MAGIC, AUDIO_FRAME_VERSION, 1, 0, 1, 0, 0
    ) + b"\x01\x02\x03"
    with pytest.raises(AudioFrameError, match="aligned"):
        decode_audio_frame(odd_payload)

    unknown_flag = struct.pack(
        "<4sBBHIIQ", AUDIO_FRAME_MAGIC, AUDIO_FRAME_VERSION, 1, 0x0080, 1, 0, 0
    )
    with pytest.raises(AudioFrameError, match="flags"):
        decode_audio_frame(unknown_flag)


def test_negotiate_audio_format_valid_and_rejected() -> None:
    fmt = negotiate_audio_format(
        AudioFormatRequest(encoding="pcm_s16le", channels=1, sample_rate_hz=16_000, frame_ms=20)
    )
    assert fmt.samples_per_frame == 320
    assert fmt.bytes_per_frame == 640

    fmt_24k = negotiate_audio_format(
        AudioFormatRequest(encoding="pcm_s16le", channels=1, sample_rate_hz=24_000, frame_ms=20)
    )
    assert fmt_24k.samples_per_frame == 480

    with pytest.raises(UnsupportedAudioFormatError, match="encoding"):
        negotiate_audio_format(AudioFormatRequest(encoding="opus"))
    with pytest.raises(UnsupportedAudioFormatError, match="channel"):
        negotiate_audio_format(AudioFormatRequest(channels=2))
    with pytest.raises(UnsupportedAudioFormatError, match="sample_rate_hz"):
        negotiate_audio_format(AudioFormatRequest(sample_rate_hz=44_100))
    with pytest.raises(UnsupportedAudioFormatError, match="frame_ms"):
        negotiate_audio_format(AudioFormatRequest(frame_ms=30))
