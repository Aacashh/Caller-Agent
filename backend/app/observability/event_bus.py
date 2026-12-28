"""Ordered in-memory event bus allowing Ticket #5 sinks to subscribe cleanly."""

from __future__ import annotations

import logging
from typing import Any

from app.adapters.protocols import EventSink
from app.contracts.events import CallEvent

logger = logging.getLogger(__name__)


class EventBus:
    """Publishes ordered CallEvents to registered EventSink subscribers.

    Errors in downstream observability sinks never break the active live call.
    """

    def __init__(self) -> None:
        self._subscribers: list[EventSink] = []
        self._history: list[CallEvent] = []

    def subscribe(self, sink: EventSink) -> None:
        if sink not in self._subscribers:
            self._subscribers.append(sink)

    def unsubscribe(self, sink: EventSink) -> None:
        if sink in self._subscribers:
            self._subscribers.remove(sink)

    @property
    def history(self) -> tuple[CallEvent, ...]:
        return tuple(self._history)

    def clear_history(self) -> None:
        self._history.clear()

    async def publish(self, event: CallEvent) -> None:
        self._history.append(event)
        for sink in tuple(self._subscribers):
            try:
                await sink.handle_event(event)
            except Exception as exc:  # noqa: BLE001 — isolate observer failures from call flow
                logger.warning(
                    "EventSink %s failed for event %s (%s): %s",
                    type(sink).__name__,
                    event.event_id,
                    event.type,
                    type(exc).__name__,
                )

    def snapshot_dicts(self) -> list[dict[str, Any]]:
        return [event.model_dump() for event in self._history]
