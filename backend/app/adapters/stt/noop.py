"""Default Ticket #1 STT adapter (no external recognition; fixture-injectable)."""

from __future__ import annotations

from app.adapters.protocols import TranscriptResult
from app.contracts.session import AudioFormat


class NoopSTTAdapter:
    """Tracks received PCM bytes for deterministic reporting without calling any provider."""

    provider_id = "noop-local"
    supports_partials = False

    def __init__(self) -> None:
        self._bytes_received = 0
        self._audio_format: AudioFormat | None = None

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        _ = (session_id, turn_id)
        self._bytes_received = 0
        self._audio_format = audio_format

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        _ = sample_offset
        self._bytes_received += len(pcm_bytes)
        return []

    async def end_turn(self) -> TranscriptResult:
        duration_ms = 0.0
        if self._audio_format and self._audio_format.sample_rate_hz > 0:
            samples = self._bytes_received / (
                self._audio_format.channels * self._audio_format.sample_width_bytes
            )
            duration_ms = round((samples / self._audio_format.sample_rate_hz) * 1000.0, 2)
        return TranscriptResult(
            text=None,
            is_final=True,
            partials_available=False,
            billable_audio_ms=duration_ms,
            provider=self.provider_id,
            metadata={"bytes_received": self._bytes_received, "recognition": "unavailable"},
        )

    async def cancel(self) -> None:
        self._bytes_received = 0


class FixtureSTTAdapter:
    """Offline deterministic STT double emitting optional partials and a finalized transcript."""

    provider_id = "fixture-stt-local"

    def __init__(
        self,
        finalized_text: str,
        *,
        partial_texts: tuple[str, ...] = (),
        language: str = "en-IN",
    ) -> None:
        self._finalized_text = finalized_text
        self._partial_texts = partial_texts
        self._language = language
        self.supports_partials = bool(partial_texts)
        self._partial_index = 0
        self._bytes_received = 0
        self._audio_format: AudioFormat | None = None

    async def start_turn(self, session_id: str, turn_id: str, audio_format: AudioFormat) -> None:
        _ = (session_id, turn_id)
        self._partial_index = 0
        self._bytes_received = 0
        self._audio_format = audio_format

    async def push_audio(self, pcm_bytes: bytes, sample_offset: int) -> list[TranscriptResult]:
        _ = sample_offset
        self._bytes_received += len(pcm_bytes)
        if self._partial_index < len(self._partial_texts):
            partial = self._partial_texts[self._partial_index]
            self._partial_index += 1
            return [
                TranscriptResult(
                    text=partial,
                    is_final=False,
                    language=self._language,
                    partials_available=True,
                    provider=self.provider_id,
                )
            ]
        return []

    async def end_turn(self) -> TranscriptResult:
        duration_ms = 0.0
        if self._audio_format and self._audio_format.sample_rate_hz > 0:
            samples = self._bytes_received / (
                self._audio_format.channels * self._audio_format.sample_width_bytes
            )
            duration_ms = round((samples / self._audio_format.sample_rate_hz) * 1000.0, 2)
        return TranscriptResult(
            text=self._finalized_text,
            is_final=True,
            language=self._language,
            billable_audio_ms=duration_ms,
            partials_available=self.supports_partials,
            provider=self.provider_id,
            metadata={"fixture": True},
        )

    async def cancel(self) -> None:
        self._partial_index = 0
        self._bytes_received = 0
