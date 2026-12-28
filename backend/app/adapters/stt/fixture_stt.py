"""Offline deterministic Saaras v4 fixture STT adapter and EN/HI/HX clips (Ticket #2)."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Any, Literal

from app.adapters.protocols import TranscriptResult
from app.adapters.stt.audio_convert import pcm_duration_ms
from app.clock import Clock, SystemClock
from app.contracts.session import AudioFormat

ScriptType = Literal["latin", "devanagari", "mixed"]


@dataclass(frozen=True, slots=True)
class FixtureClip:
    """Synthetic EN/HI/HX EMI-month utterance fixture matching ACCEPTANCE.md."""

    fixture_id: str
    code: Literal["EN", "HI", "HX"]
    label: str
    language_code: str
    script: ScriptType
    expected_meaning: str
    partial_texts: tuple[str, ...]
    final_text: str
    duration_ms: int = 480
    frequency_hz: float = 220.0
    mode: str = "codemix"

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "fixture_id": self.fixture_id,
            "code": self.code,
            "label": self.label,
            "language_code": self.language_code,
            "script": self.script,
            "expected_meaning": self.expected_meaning,
            "partial_texts": list(self.partial_texts),
            "final_text": self.final_text,
            "duration_ms": self.duration_ms,
            "frequency_hz": self.frequency_hz,
            "mode": self.mode,
            "fixture": True,
        }


SAARAS_V4_FIXTURES: dict[str, FixtureClip] = {
    "emi-en": FixtureClip(
        fixture_id="emi-en",
        code="EN",
        label="English — June → May EMI correction",
        language_code="en-IN",
        script="latin",
        expected_meaning=(
            "Caller corrects the disputed EMI month from June to May; "
            "May EMI was debited but still shows overdue."
        ),
        partial_texts=(
            "I meant...",
            "I meant May, not June",
            "I meant May, not June — my May EMI was debited",
        ),
        final_text="I meant May, not June — my May EMI was debited but still shows overdue.",
        duration_ms=480,
        frequency_hz=220.0,
        mode="codemix",
    ),
    "emi-hi": FixtureClip(
        fixture_id="emi-hi",
        code="HI",
        label="Hindi (Devanagari) — जून → मई किस्त सुधार",
        language_code="hi-IN",
        script="devanagari",
        expected_meaning=(
            "Caller corrects the disputed EMI month from June (जून) to May (मई) in Hindi."
        ),
        partial_texts=(
            "मैं जून...",
            "मैं जून की नहीं,",
            "मैं जून की नहीं, मई की किस्त",
        ),
        final_text="मैं जून की नहीं, मई की किस्त की बात कर रहा हूँ।",
        duration_ms=480,
        frequency_hz=261.63,
        mode="codemix",
    ),
    "emi-hx": FixtureClip(
        fixture_id="emi-hx",
        code="HX",
        label="Hinglish (Code-mix) — May wali EMI, June nahi",
        language_code="hi-IN",
        script="mixed",
        expected_meaning=(
            "Caller switches between English and Hindi to correct June to May EMI "
            "and reports debit completed."
        ),
        partial_texts=(
            "Nahi, May...",
            "Nahi, May wali EMI, June nahi",
            "Nahi, May wali EMI, June nahi — मेरा debit",
        ),
        final_text="Nahi, May wali EMI, June nahi — मेरा debit हो गया है।",
        duration_ms=480,
        frequency_hz=329.63,
        mode="codemix",
    ),
}

DEFAULT_FIXTURE_ID = "emi-hx"


def generate_synthetic_clip_pcm(clip: FixtureClip, sample_rate_hz: int = 16_000) -> bytes:
    """Create deterministic mono pcm_s16le synthetic audio for an offline STT fixture clip."""
    total_samples = max(1, (sample_rate_hz * clip.duration_ms) // 1000)
    buf = bytearray(total_samples * 2)
    for idx in range(total_samples):
        sample = math.sin(2.0 * math.pi * clip.frequency_hz * (idx / sample_rate_hz)) * 0.2
        struct.pack_into("<h", buf, idx * 2, int(round(sample * 32767)))
    return bytes(buf)


def list_public_fixture_metadata() -> list[dict[str, Any]]:
    return [clip.to_public_dict() for clip in SAARAS_V4_FIXTURES.values()]


class FixtureSTTStreamError(RuntimeError):
    """Sanitized simulated disconnect raised by FixtureSaarasV4STTAdapter in error drills."""

    def __init__(self, code: str, message: str, *, recoverable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recoverable = recoverable


class FixtureSaarasV4STTAdapter:
    """Offline deterministic stand-in for Saaras v4 with EN/HI/HX scripts and timing metadata.

    Zero network requests are ever made. All emitted results carry `metadata["fixture"] = True`
    so the UI and event log clearly label fixture runs separately from live S1 runs.
    """

    provider_id = "fixture-saaras-v4"
    model_id = "saaras:v4-fixture"

    def __init__(
        self,
        clip: FixtureClip | None = None,
        *,
        partials_enabled: bool = True,
        mode: str = "codemix",
        clock: Clock | None = None,
        simulate_disconnect_after_chunks: int | None = None,
    ) -> None:
        self._clip = clip or SAARAS_V4_FIXTURES[DEFAULT_FIXTURE_ID]
        self._mode = mode
        self._clock: Clock = clock or SystemClock()
        self.supports_partials = bool(partials_enabled and self._clip.partial_texts)
        self._partials_enabled = partials_enabled
        self._simulate_disconnect_after_chunks = simulate_disconnect_after_chunks

        self._audio_format: AudioFormat | None = None
        self._turn_id: str | None = None
        self._turn_start_ms = 0.0
        self._bytes_received = 0
        self._chunks_received = 0
        self._partial_index = 0
        self._first_partial_ms: float | None = None
        self._cancelled = False
        self._final_result: TranscriptResult | None = None

    @classmethod
    def from_fixture_id(
        cls,
        fixture_id: str | None,
        *,
        partials_enabled: bool = True,
        mode: str = "codemix",
        clock: Clock | None = None,
        simulate_disconnect_after_chunks: int | None = None,
    ) -> FixtureSaarasV4STTAdapter:
        key = fixture_id or DEFAULT_FIXTURE_ID
        if key not in SAARAS_V4_FIXTURES:
            raise ValueError(
                f"Unknown STT fixture_id {key!r}. Supported: {list(SAARAS_V4_FIXTURES.keys())}."
            )
        return cls(
            SAARAS_V4_FIXTURES[key],
            partials_enabled=partials_enabled,
            mode=mode,
            clock=clock,
            simulate_disconnect_after_chunks=simulate_disconnect_after_chunks,
        )

    @property
    def clip(self) -> FixtureClip:
        return self._clip

    def _elapsed_turn_ms(self) -> float:
        return round(max(0.0, self._clock.monotonic_ms() - self._turn_start_ms), 3)

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        _ = session_id
        self._audio_format = audio_format
        self._turn_id = turn_id
        self._turn_start_ms = self._clock.monotonic_ms()
        self._bytes_received = 0
        self._chunks_received = 0
        self._partial_index = 0
        self._first_partial_ms = None
        self._cancelled = False
        self._final_result = None

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        _ = sample_offset
        if self._cancelled or self._final_result is not None:
            return []
        self._bytes_received += len(pcm_bytes)
        self._chunks_received += 1

        if (
            self._simulate_disconnect_after_chunks is not None
            and self._chunks_received >= self._simulate_disconnect_after_chunks
        ):
            raise FixtureSTTStreamError(
                code="stt_disconnected",
                message="Simulated STT stream disconnect (offline fixture).",
                recoverable=True,
            )

        if not self.supports_partials or self._partial_index >= len(self._clip.partial_texts):
            return []

        partial_text = self._clip.partial_texts[self._partial_index]
        self._partial_index += 1
        elapsed = self._elapsed_turn_ms()
        if self._first_partial_ms is None:
            self._first_partial_ms = elapsed

        return [
            TranscriptResult(
                text=partial_text,
                is_final=False,
                language=self._clip.language_code,
                partials_available=True,
                provider=self.provider_id,
                metadata={
                    "fixture": True,
                    "fixture_id": self._clip.fixture_id,
                    "model": self.model_id,
                    "mode": self._mode,
                    "script": self._clip.script,
                    "first_partial_ms": self._first_partial_ms,
                    "partial_offset_ms": elapsed,
                },
            )
        ]

    async def end_turn(self) -> TranscriptResult:
        if self._final_result is not None:
            return self._final_result
        if self._cancelled:
            return TranscriptResult(
                text=None,
                is_final=True,
                language=self._clip.language_code,
                billable_audio_ms=0.0,
                partials_available=self.supports_partials,
                provider=self.provider_id,
                metadata={"fixture": True, "cancelled": True, "model": self.model_id},
            )

        duration_ms = (
            pcm_duration_ms(self._bytes_received, self._audio_format)
            if self._audio_format is not None
            else float(self._clip.duration_ms)
        )
        final_ms = self._elapsed_turn_ms()
        result = TranscriptResult(
            text=self._clip.final_text,
            is_final=True,
            language=self._clip.language_code,
            billable_audio_ms=duration_ms,
            partials_available=self.supports_partials,
            provider=self.provider_id,
            metadata={
                "fixture": True,
                "fixture_id": self._clip.fixture_id,
                "fixture_code": self._clip.code,
                "expected_meaning": self._clip.expected_meaning,
                "model": self.model_id,
                "mode": self._mode,
                "script": self._clip.script,
                "first_partial_ms": self._first_partial_ms,
                "final_ms": final_ms,
                "billable_duration_source": "local_pcm_estimate",
                "partials_status": "available" if self.supports_partials else "unavailable",
                "bytes_received": self._bytes_received,
            },
        )
        self._final_result = result
        return result

    async def cancel(self) -> None:
        self._cancelled = True
        self._bytes_received = 0
        self._partial_index = 0
