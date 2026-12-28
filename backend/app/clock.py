"""Clock abstractions supporting real-time and deterministic fixture playback."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Protocol


class Clock(Protocol):
    """Monotonic + wall-clock source shared across orchestrator, adapters, and drivers."""

    def monotonic_ms(self) -> float:
        """Return monotonic elapsed milliseconds."""
        ...

    def wall_time_iso(self) -> str:
        """Return UTC ISO-8601 timestamp string with millisecond precision."""
        ...


class SystemClock:
    """Real system clock for live local calls."""

    def monotonic_ms(self) -> float:
        return time.perf_counter() * 1000.0

    def wall_time_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ManualClock:
    """Deterministic controllable clock for automated tests and replay drivers."""

    def __init__(
        self,
        start_monotonic_ms: float = 1000.0,
        start_wall_time: datetime | None = None,
    ) -> None:
        self._monotonic_ms = float(start_monotonic_ms)
        self._start_wall_time = start_wall_time or datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
        self._start_monotonic_ms = float(start_monotonic_ms)

    def monotonic_ms(self) -> float:
        return round(self._monotonic_ms, 3)

    def wall_time_iso(self) -> str:
        elapsed_ms = self._monotonic_ms - self._start_monotonic_ms
        current = self._start_wall_time.timestamp() + (elapsed_ms / 1000.0)
        return (
            datetime.fromtimestamp(current, tz=timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )

    def advance_ms(self, delta_ms: float) -> float:
        if delta_ms < 0:
            raise ValueError("ManualClock cannot move backward.")
        self._monotonic_ms += float(delta_ms)
        return self.monotonic_ms()
