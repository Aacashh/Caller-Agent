"""Detect or optionally manage a separate local Arize Phoenix process (Ticket #5).

Does not require Docker and never forwards backend provider credentials (.env secrets) to Phoenix.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.config import is_loopback_origin
from app.observability.redaction_guard import sanitize_error_message

# Never forward provider credentials to a child observability process.
_BLOCKED_CHILD_ENV_KEYS = frozenset(
    {
        "MISTRAL_KEY",
        "SARVAM_KEY",
        "SARVAM_API_KEY",
        "OPENAI_API_KEY",
        "DEEPGRAM_API_KEY",
        "ELEVENLABS_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    }
)


def is_phoenix_installed() -> bool:
    """Return True if the `phoenix` Python package or CLI binary is available locally."""
    if importlib.util.find_spec("phoenix") is not None:
        return True
    return bool(shutil.which("phoenix") or shutil.which("arize-phoenix"))


def probe_phoenix_reachable(base_url: str, *, timeout_seconds: float = 0.75) -> tuple[bool, str | None]:
    """Probe a loopback Phoenix server (/healthz then /) without throwing."""
    normalized = base_url.strip().rstrip("/")
    if not is_loopback_origin(normalized):
        return False, f"Refusing non-loopback Phoenix URL: {normalized}"
    last_err: str | None = None
    # Never route loopback health probes through system HTTP/HTTPS proxies.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for path in ("/healthz", "/"):
        url = f"{normalized}{path}"
        req = urllib.request.Request(url, method="GET")
        try:
            with opener.open(req, timeout=timeout_seconds) as resp:
                if 200 <= resp.status < 500:
                    return True, None
                last_err = f"HTTP {resp.status} from {path}"
        except urllib.error.HTTPError as exc:
            # Any non-5xx HTTP response proves the local listener is alive.
            if 200 <= exc.code < 500:
                return True, None
            last_err = sanitize_error_message(exc)
        except Exception as exc:  # noqa: BLE001 — probe reports health state only
            last_err = sanitize_error_message(exc)
    return False, last_err


def _sanitized_child_env(*, host: str, port: int, working_dir: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() not in _BLOCKED_CHILD_ENV_KEYS
        and not k.upper().endswith(("_API_KEY", "_KEY", "_SECRET", "_TOKEN"))
    }
    env["PHOENIX_HOST"] = host
    env["PHOENIX_PORT"] = str(port)
    env["PHOENIX_WORKING_DIR"] = str(working_dir)
    env["PHOENIX_TELEMETRY_ENABLED"] = "false"
    return env


@dataclass
class PhoenixProcessManager:
    """Detects an existing local Phoenix server or spawns one on loopback when installed."""

    base_url: str = "http://127.0.0.1:6006"
    working_dir: Path | None = None
    _proc: subprocess.Popen[bytes] | None = None
    _last_message: str | None = None

    def get_status(self, *, probe: bool = True) -> dict[str, Any]:
        installed = is_phoenix_installed()
        reachable = False
        probe_error = None
        if probe:
            reachable, probe_error = probe_phoenix_reachable(self.base_url)
        managed_running = self._proc is not None and self._proc.poll() is None
        message = self._last_message
        if reachable and not message:
            message = "Local Phoenix collector is reachable."
        elif not reachable and not installed:
            message = (
                "arize-phoenix package/CLI is not installed in this environment; "
                "run Phoenix separately or keep local SQLite export queue buffering."
            )
        elif not reachable and probe_error:
            message = f"Phoenix collector unreachable: {probe_error}"
        return {
            "base_url": self.base_url.rstrip("/"),
            "installed": installed,
            "reachable": reachable,
            "managed_running": managed_running,
            "message": message,
        }

    def start_if_needed(self) -> dict[str, Any]:
        """Start a local loopback Phoenix subprocess only if unreachable and installed."""
        if not is_loopback_origin(self.base_url):
            self._last_message = f"Refusing non-loopback Phoenix URL: {self.base_url}"
            return self.get_status(probe=False)
        reachable, _ = probe_phoenix_reachable(self.base_url)
        if reachable:
            self._last_message = "Using already-running local Phoenix instance."
            return self.get_status(probe=False)
        if self._proc is not None and self._proc.poll() is None:
            self._last_message = "Managed Phoenix subprocess is starting."
            return self.get_status(probe=False)
        if not is_phoenix_installed():
            self._last_message = (
                "arize-phoenix is unavailable offline in this environment. "
                "Local calls continue cleanly with durable SQLite export buffering."
            )
            return self.get_status(probe=False)

        parsed = urlparse(self.base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 6006
        work_dir = self.working_dir or (
            Path(__file__).resolve().parent.parent.parent / "data" / "phoenix"
        )
        work_dir.mkdir(parents=True, exist_ok=True)
        env = _sanitized_child_env(host=host, port=port, working_dir=work_dir)

        if importlib.util.find_spec("phoenix") is not None:
            cmd = [sys.executable, "-m", "phoenix.server.main", "serve"]
        else:
            binary = shutil.which("phoenix") or shutil.which("arize-phoenix")
            assert binary is not None
            cmd = [binary, "serve"]

        try:
            self._proc = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._last_message = f"Started local Phoenix process (pid={self._proc.pid}) on {host}:{port}."
        except Exception as exc:  # noqa: BLE001 — never crash app if optional Phoenix fails
            self._last_message = f"Failed to launch Phoenix: {sanitize_error_message(exc)}"
        return self.get_status(probe=True)

    def stop(self) -> None:
        """Stop only the Phoenix subprocess spawned by this manager."""
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)


def _cli() -> None:
    import json

    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    url = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "http://127.0.0.1:6006")
    manager = PhoenixProcessManager(base_url=url)
    if action == "start":
        result = manager.start_if_needed()
    else:
        result = manager.get_status(probe=True)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    _cli()
