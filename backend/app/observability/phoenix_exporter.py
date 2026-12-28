"""Asynchronous OTLP/HTTP JSON exporter for local Arize Phoenix with durable retry (Ticket #5).

Uses only Python stdlib HTTP over loopback (no extra offline dependencies, zero external egress).
Reads redacted trace payloads from SQLiteEventStore.export_queue and retries failed deliveries
with stable trace_id and span_id values so Phoenix outages never stall calls or duplicate traces.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from app.config import is_loopback_origin
from app.observability.phoenix_process import is_phoenix_installed, probe_phoenix_reachable
from app.observability.redaction_guard import (
    sanitize_error_message,
    sanitize_payload_deep,
    sanitize_text_deep,
)
from app.observability.sqlite_sink import SQLiteEventStore
from app.observability.trace_ids import phoenix_project_url

logger = logging.getLogger(__name__)


def _sanitize_otlp_attributes(attrs: Any) -> Any:
    if not isinstance(attrs, list):
        return sanitize_payload_deep(attrs)
    sanitized_list: list[Any] = []
    for attr in attrs:
        if not isinstance(attr, dict):
            sanitized_list.append(sanitize_payload_deep(attr))
            continue
        key = str(attr.get("key", ""))
        val = attr.get("value")
        if isinstance(val, dict) and "stringValue" in val:
            raw_str = str(val["stringValue"])
            sanitized_val = {"stringValue": sanitize_text_deep(raw_str)}
            sanitized_list.append({**attr, "key": sanitize_text_deep(key), "value": sanitized_val})
        else:
            sanitized_list.append({**attr, "key": sanitize_text_deep(key), "value": sanitize_payload_deep(val)})
    return sanitized_list


def _sanitize_otlp_json_preserving_ids(raw_json: str) -> bytes:
    """Defense-in-depth scrub of OTLP text fields without corrupting W3C hex trace/span IDs."""
    try:
        envelope = json.loads(raw_json)
    except json.JSONDecodeError:
        return sanitize_text_deep(raw_json).encode("utf-8")

    for rs in envelope.get("resourceSpans", []):
        resource = rs.get("resource")
        if isinstance(resource, dict) and "attributes" in resource:
            resource["attributes"] = _sanitize_otlp_attributes(resource["attributes"])
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                if not isinstance(span, dict):
                    continue
                if "name" in span and isinstance(span["name"], str):
                    span["name"] = sanitize_text_deep(span["name"])
                if "attributes" in span:
                    span["attributes"] = _sanitize_otlp_attributes(span["attributes"])
                status = span.get("status")
                if isinstance(status, dict) and isinstance(status.get("message"), str):
                    status["message"] = sanitize_text_deep(status["message"])
                for link in span.get("links", []):
                    if isinstance(link, dict) and "attributes" in link:
                        link["attributes"] = _sanitize_otlp_attributes(link["attributes"])
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _post_otlp_json_sync(url: str, body: bytes, timeout_seconds: float) -> tuple[bool, int | None, str | None, bool]:
    """Post OTLP/HTTP JSON synchronously in a worker thread.

    Returns (succeeded, http_status, redacted_error, permanent_failure).
    """
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    # Never route loopback OTLP traces through system HTTP/HTTPS proxies.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout_seconds) as resp:
            status = int(resp.status)
            if 200 <= status < 300:
                return True, status, None, False
            return False, status, f"HTTP {status} from Phoenix collector", False
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        detail = sanitize_error_message(exc)
        # 4xx other than 408/429 are non-retryable schema/client errors.
        permanent = 400 <= code < 500 and code not in {408, 429}
        return False, code, detail, permanent
    except Exception as exc:  # noqa: BLE001 — outage keeps item pending without raising
        return False, None, sanitize_error_message(exc), False


class PhoenixExporter:
    """Background worker draining durable SQLite OTLP payloads to local Arize Phoenix."""

    def __init__(
        self,
        store: SQLiteEventStore,
        *,
        phoenix_base_url: str = "http://127.0.0.1:6006",
        project_name: str = "caller-agent-local",
        retry_interval_seconds: float = 2.0,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 15.0,
        request_timeout_seconds: float = 1.5,
        max_permanent_attempts: int = 5,
    ) -> None:
        normalized = phoenix_base_url.strip().rstrip("/")
        if not is_loopback_origin(normalized):
            raise ValueError(
                f"Refusing non-loopback Phoenix collector URL {normalized!r}. "
                "Local traces must stay on loopback."
            )
        self.store = store
        self.phoenix_base_url = normalized
        self.otlp_endpoint = f"{normalized}/v1/traces"
        self.project_name = project_name
        self.retry_interval_seconds = retry_interval_seconds
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.request_timeout_seconds = request_timeout_seconds
        self.max_permanent_attempts = max_permanent_attempts

        self._wakeup: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._flush_mutex = threading.Lock()
        self._stopped = False
        self._collector_reachable: bool = False
        self._last_probe_error: str | None = None
        self._last_probe_at: float = 0.0

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._loop = asyncio.get_running_loop()
        self._wakeup = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="phoenix-otlp-exporter")

    async def stop(self) -> None:
        self._stopped = True
        self.notify()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._loop = None
        self._wakeup = None

    def notify(self) -> None:
        """Schedule an immediate background drain safely across threads/loops."""
        loop = self._loop
        wakeup = self._wakeup
        if loop is None or wakeup is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(wakeup.set)
        except RuntimeError:
            pass

    async def _run_loop(self) -> None:
        wakeup = self._wakeup
        if wakeup is None:
            wakeup = asyncio.Event()
            self._wakeup = wakeup
        while not self._stopped:
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — isolate background exporter errors
                logger.warning("Phoenix export loop error: %s", sanitize_error_message(exc))
            wakeup.clear()
            try:
                await asyncio.wait_for(
                    wakeup.wait(),
                    timeout=self.retry_interval_seconds,
                )
            except TimeoutError:
                continue

    def flush_sync(
        self,
        *,
        include_unready: bool = False,
        ignore_backoff: bool = False,
        limit: int = 50,
    ) -> dict[str, int]:
        """Thread-safe synchronous drain of eligible pending traces."""
        with self._flush_mutex:
            now = time.time()
            items = self.store.fetch_pending_exports(
                now_epoch=now,
                limit=limit,
                include_unready=include_unready,
                ignore_backoff=ignore_backoff,
            )
            attempted = 0
            exported = 0
            failed = 0

            for item in items:
                attempted += 1
                # Final defense-in-depth scrub on text/attribute fields without corrupting W3C hex IDs.
                sanitized_body = _sanitize_otlp_json_preserving_ids(item["payload_json"])
                ok, _status, error_msg, permanent = _post_otlp_json_sync(
                    self.otlp_endpoint,
                    sanitized_body,
                    self.request_timeout_seconds,
                )
                if ok:
                    self._collector_reachable = True
                    self._last_probe_error = None
                    self._last_probe_at = time.time()
                    self.store.mark_export_succeeded(item["export_id"], item["payload_digest"])
                    exported += 1
                else:
                    self._collector_reachable = False
                    self._last_probe_error = error_msg
                    self._last_probe_at = time.time()
                    attempts_after = int(item["attempts"]) + 1
                    backoff = min(
                        self.max_backoff_seconds,
                        self.base_backoff_seconds * (2 ** min(attempts_after - 1, 5)),
                    )
                    is_permanent = permanent and attempts_after >= self.max_permanent_attempts
                    self.store.mark_export_failed(
                        item["export_id"],
                        error_msg or "Phoenix collector unavailable",
                        next_retry_at=time.time() + backoff,
                        permanent=is_permanent,
                    )
                    failed += 1
                    # Stop hammering an unreachable collector during this flush pass.
                    if not permanent:
                        break

            return {"attempted": attempted, "exported": exported, "failed": failed}

    async def flush(
        self,
        *,
        include_unready: bool = False,
        ignore_backoff: bool = False,
        limit: int = 50,
    ) -> dict[str, int]:
        """Attempt to export eligible pending traces once, keeping failures queued safely."""
        return await asyncio.to_thread(
            self.flush_sync,
            include_unready=include_unready,
            ignore_backoff=ignore_backoff,
            limit=limit,
        )

    async def probe(self) -> bool:
        reachable, err = await asyncio.to_thread(
            probe_phoenix_reachable,
            self.phoenix_base_url,
            timeout_seconds=min(0.75, self.request_timeout_seconds),
        )
        self._collector_reachable = reachable
        self._last_probe_error = err
        self._last_probe_at = time.time()
        return reachable

    async def get_health(self, *, probe_if_stale_seconds: float = 5.0) -> dict[str, Any]:
        if (time.time() - self._last_probe_at) >= probe_if_stale_seconds:
            await self.probe()
        summary = self.store.get_export_summary()
        pending_count = summary["pending_count"]
        failed_count = summary["failed_count"]
        if pending_count > 0:
            state = "pending"
        elif self._collector_reachable and failed_count == 0:
            state = "healthy"
        else:
            state = "unavailable"
        return {
            "status": state,
            "collector_reachable": self._collector_reachable,
            "pending_count": pending_count,
            "exported_count": summary["exported_count"],
            "failed_count": failed_count,
            "total_count": summary["total_count"],
            "last_exported_at_iso": summary["last_exported_at_iso"],
            "last_error": summary["last_error"] or self._last_probe_error,
            "phoenix_ui_url": self.phoenix_base_url,
            "phoenix_project_url": phoenix_project_url(self.phoenix_base_url, self.project_name),
            "otlp_endpoint": self.otlp_endpoint,
            "project_name": self.project_name,
            "phoenix_installed": is_phoenix_installed(),
            "db_enabled": True,
        }
