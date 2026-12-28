"""Audio format validation and single-pass PCM resampling for STT adapters (Ticket #2)."""

from __future__ import annotations

import struct

from app.contracts.session import AudioFormat

SUPPORTED_SAARAS_WIRE_RATES_HZ: tuple[int, ...] = (8_000, 16_000)
SUPPORTED_SAARAS_INPUT_RATES_HZ: tuple[int, ...] = (8_000, 16_000, 24_000)


class STTFormatError(ValueError):
    """Raised when an audio format cannot be streamed to Saaras v4."""


def validate_saaras_audio_format(audio_format: AudioFormat) -> tuple[int, bool]:
    """Validate input AudioFormat and return (wire_sample_rate_hz, conversion_required).

    Sarvam Saaras v4 realtime streaming accepts mono linear16 PCM at 8 kHz or 16 kHz.
    Caller-Agent may negotiate 24 kHz mono pcm_s16le, which is converted once to 16 kHz
    at the adapter boundary without silent format substitution elsewhere.
    """
    if audio_format.encoding != "pcm_s16le":
        raise STTFormatError(
            f"Unsupported STT encoding {audio_format.encoding!r}; expected 'pcm_s16le'."
        )
    if audio_format.channels != 1:
        raise STTFormatError(
            f"Unsupported STT channel count {audio_format.channels}; expected mono (1)."
        )
    if audio_format.sample_width_bytes != 2:
        raise STTFormatError(
            f"Unsupported STT sample width {audio_format.sample_width_bytes} bytes; expected 2."
        )
    rate = audio_format.sample_rate_hz
    if rate not in SUPPORTED_SAARAS_INPUT_RATES_HZ:
        raise STTFormatError(
            f"Unsupported STT sample_rate_hz {rate}; supported: {list(SUPPORTED_SAARAS_INPUT_RATES_HZ)}."
        )
    if rate in SUPPORTED_SAARAS_WIRE_RATES_HZ:
        return rate, False
    # 24 kHz -> 16 kHz once per stream.
    return 16_000, True


class Pcm16MonoResampler:
    """Stateful pure-Python linear resampler for mono signed 16-bit little-endian PCM.

    Preserves fractional sampling phase and the trailing sample across chunks so a
    stream is converted cleanly once without boundary clicks or numpy dependencies.
    """

    def __init__(self, source_rate_hz: int, target_rate_hz: int) -> None:
        if source_rate_hz <= 0 or target_rate_hz <= 0:
            raise STTFormatError("Sample rates must be positive integers.")
        self.source_rate_hz = source_rate_hz
        self.target_rate_hz = target_rate_hz
        self._step = source_rate_hz / target_rate_hz
        self._phase = 0.0
        self._prev_sample: int | None = None
        self.conversion_count = 0
        self.input_samples = 0
        self.output_samples = 0

    @property
    def is_passthrough(self) -> bool:
        return self.source_rate_hz == self.target_rate_hz

    def reset(self) -> None:
        self._phase = 0.0
        self._prev_sample = None
        self.conversion_count = 0
        self.input_samples = 0
        self.output_samples = 0

    def convert(self, pcm_bytes: bytes) -> bytes:
        """Convert one mono pcm_s16le chunk from source_rate_hz to target_rate_hz."""
        if len(pcm_bytes) % 2 != 0:
            raise STTFormatError("PCM s16le chunk length must be a multiple of 2 bytes.")
        if not pcm_bytes:
            return b""
        sample_count = len(pcm_bytes) // 2
        self.input_samples += sample_count
        if self.is_passthrough:
            self.output_samples += sample_count
            return pcm_bytes

        self.conversion_count += 1
        samples = struct.unpack(f"<{sample_count}h", pcm_bytes)
        if self._prev_sample is None:
            buf: tuple[int, ...] | list[int] = samples
            pos = self._phase
        else:
            buf = [self._prev_sample, *samples]
            pos = self._phase

        out: list[int] = []
        max_idx = len(buf) - 1
        while pos < max_idx:
            i0 = int(pos)
            frac = pos - i0
            s0 = buf[i0]
            s1 = buf[i0 + 1]
            val = int(round(s0 + (s1 - s0) * frac))
            if val < -32768:
                val = -32768
            elif val > 32767:
                val = 32767
            out.append(val)
            pos += self._step

        self._phase = pos - max_idx
        self._prev_sample = buf[max_idx]
        self.output_samples += len(out)
        if not out:
            return b""
        return struct.pack(f"<{len(out)}h", *out)


def pcm_duration_ms(byte_count: int, audio_format: AudioFormat) -> float:
    """Compute exact PCM duration in milliseconds from byte count and AudioFormat."""
    bytes_per_sample = audio_format.channels * audio_format.sample_width_bytes
    if byte_count <= 0 or bytes_per_sample <= 0 or audio_format.sample_rate_hz <= 0:
        return 0.0
    samples = byte_count / bytes_per_sample
    return round((samples / audio_format.sample_rate_hz) * 1000.0, 2)
