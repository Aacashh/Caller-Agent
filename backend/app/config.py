"""Backend-only configuration loaded from environment variables.

Ticket #1 runs completely locally with zero external provider calls.
Provider credentials are surfaced strictly as boolean presence flags; secret
values are never serialized, logged, or sent to the browser.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv  # Ticket #2: backend-only .env loader

DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
)
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
# Ticket #5: Default ignored local SQLite path and loopback Arize Phoenix collector.
DEFAULT_OBSERVABILITY_DB_PATH: Path = (
    Path(__file__).resolve().parent.parent / "data" / "caller_agent.sqlite3"
)
DEFAULT_PHOENIX_COLLECTOR_URL: str = "http://127.0.0.1:6006"
DEFAULT_PHOENIX_PROJECT_NAME: str = "caller-agent-local"
# Ticket #9: Default ignored local SQLite path for text-only replay snapshots.
DEFAULT_REPLAY_DB_PATH: Path = (
    Path(__file__).resolve().parent.parent / "data" / "replay_snapshots.sqlite3"
)


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/")


def _parse_allowed_origins(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return DEFAULT_ALLOWED_ORIGINS
    items = [_normalize_origin(part) for part in raw.split(",") if part.strip()]
    return tuple(dict.fromkeys(items)) or DEFAULT_ALLOWED_ORIGINS


def is_loopback_host(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


def is_loopback_origin(origin: str) -> bool:
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"}:
        return False
    if not parsed.hostname:
        return False
    return is_loopback_host(parsed.hostname)


@dataclass(frozen=True, slots=True)
class ProviderAvailability:
    """Boolean-only readiness summary safe to expose to the local UI."""

    mistral_key_present: bool
    sarvam_key_present: bool
    external_calls_enabled: bool = False
    mistral_authorizes_sarvam: bool = False

    def to_public_dict(self) -> dict[str, bool]:
        return {
            "mistral_key_present": self.mistral_key_present,
            "sarvam_key_present": self.sarvam_key_present,
            "external_calls_enabled": self.external_calls_enabled,
            "mistral_authorizes_sarvam": self.mistral_authorizes_sarvam,
        }


@dataclass(frozen=True, slots=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8000
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS
    require_origin_header: bool = True
    handshake_timeout_seconds: float = 5.0
    max_audio_frame_bytes: int = 65_536
    default_sample_rate_hz: int = 16_000
    default_frame_ms: int = 20
    canned_reply_text: str = (
        "This is a simulated Velora Finserve test reply. Your test turn was received."
    )
    canned_reply_duration_ms: int = 900
    chunk_pacing_ms: int = 0
    # Ticket #5: Opt-in defaults keep isolated Ticket #1 unit tests side-effect free;
    # load_settings() enables local SQLite persistence, trace IDs, and Phoenix export.
    observability_db_path: str | None = None
    phoenix_collector_url: str = DEFAULT_PHOENIX_COLLECTOR_URL
    phoenix_project_name: str = DEFAULT_PHOENIX_PROJECT_NAME
    phoenix_export_enabled: bool = False
    phoenix_auto_start: bool = False
    trace_ids_enabled: bool = False
    # Ticket #4: Sarvam 105B Conversations backend settings (explicitly opt-in per session).
    sarvam_model_id: str = "sarvam-105b-conversations"
    sarvam_api_base_url: str = "https://api.sarvam.ai/v2"
    # Ticket #3: Sarvam Bulbul v4 Flash backend-only settings (no secret values stored here).
    sarvam_tts_base_url: str = "https://api.sarvam.ai"
    sarvam_tts_voice: str = "simran_en_customer"
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_tts_timeout_seconds: float = 15.0
    # Ticket #9: Optional local SQLite path for text-only replay snapshots (None -> in-memory).
    replay_db_path: str | None = None
    provider_availability: ProviderAvailability = field(
        default_factory=lambda: ProviderAvailability(
            mistral_key_present=False,
            sarvam_key_present=False,
        )
    )

    # Ticket #4: boolean-only readiness list for dialogue providers (no secret values).
    def dialogue_provider_catalog(self, installed: set[str] | None = None) -> list[dict[str, object]]:
        from app.voice_catalog import MODELS, model_ids, model_blocker
        sarvam_ready = self.provider_availability.sarvam_key_present
        return [
            {
                "id": "canned-local",
                "label": "Canned Test Reply (Ticket #1 Local)",
                "ready": True,
                "external_egress": False,
                "tool_calling": False,
                "blocker": None,
            },
            {
                "id": "scripted-emi-local",
                "label": "Scripted EMI Fixture Double (Offline)",
                "ready": True,
                "external_egress": False,
                "tool_calling": True,
                "blocker": None,
            },
            {
                "id": self.sarvam_model_id,
                "label": "Sarvam 105B Conversations (Live)",
                "ready": sarvam_ready,
                "external_egress": True,
                "tool_calling": True,
                "blocker": (
                    None
                    if sarvam_ready
                    else "SARVAM_API_KEY missing on backend (MISTRAL_KEY cannot authenticate Sarvam)."
                ),
            },
            *[
                {
                    "id": mid, "label": MODELS[mid]["label"],
                    "ready": blocker is None,
                    "external_egress": provider == "mistral", "tool_calling": True,
                    "blocker": blocker,
                } for provider in ("mistral", "local")
                for mid in model_ids("llm", provider)
                for blocker in [model_blocker(mid, self, installed)]
            ],
        ]

    def validate_loopback(self) -> None:
        if not is_loopback_host(self.host):
            raise ValueError(
                f"Refusing to bind to non-loopback host {self.host!r}. "
                "Local demo binds strictly to 127.0.0.1, localhost, or ::1."
            )
        for origin in self.allowed_origins:
            if not is_loopback_origin(origin):
                raise ValueError(
                    f"Refusing non-loopback allowed origin {origin!r}. "
                    "Only loopback http/https origins are permitted."
                )
        # Ticket #5: Keep trace export strictly on loopback.
        if not is_loopback_origin(self.phoenix_collector_url):
            raise ValueError(
                f"Refusing non-loopback Phoenix collector URL {self.phoenix_collector_url!r}. "
                "Local traces must stay on loopback."
            )

    def is_origin_allowed(self, origin: str | None) -> bool:
        if not origin:
            return not self.require_origin_header
        normalized = _normalize_origin(origin)
        return normalized in self.allowed_origins


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _load_backend_dotenv() -> None:
    """Load repo-root or backend .env strictly on the backend without overriding env."""
    # Ticket #3: allow automated tests to opt out of reading local .env files.
    if os.getenv("CALLER_AGENT_DISABLE_DOTENV", "").strip() == "1":
        return
    repo_root = Path(__file__).resolve().parents[2]
    for candidate in (repo_root / ".env", repo_root / "backend" / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)


def load_mistral_api_key() -> str | None:
    _load_backend_dotenv()
    return os.getenv("MISTRAL_KEY", "").strip() or None


def load_sarvam_api_key() -> str | None:
    """Read SARVAM_API_KEY (or SARVAM_KEY fallback) strictly on the backend. Never substitute MISTRAL_KEY."""
    _load_backend_dotenv()
    raw = os.getenv("SARVAM_API_KEY", "").strip() or os.getenv("SARVAM_KEY", "").strip()
    return raw or None


def load_settings() -> Settings:
    _load_backend_dotenv()
    host = os.getenv("CALLER_AGENT_HOST", "127.0.0.1").strip()
    port = int(os.getenv("CALLER_AGENT_PORT", "8000"))
    allowed_origins = _parse_allowed_origins(os.getenv("CALLER_AGENT_ALLOWED_ORIGINS"))
    sarvam_key_present = bool(
        os.getenv("SARVAM_API_KEY", "").strip() or os.getenv("SARVAM_KEY", "").strip()
    )
    # Ticket #5: Local SQLite + loopback Phoenix settings (never commit DB files).
    db_path = os.getenv("CALLER_AGENT_DB_PATH", str(DEFAULT_OBSERVABILITY_DB_PATH)).strip()
    phoenix_url = _normalize_origin(
        os.getenv("PHOENIX_COLLECTOR_ENDPOINT", DEFAULT_PHOENIX_COLLECTOR_URL)
    )
    phoenix_project = (
        os.getenv("PHOENIX_PROJECT_NAME", DEFAULT_PHOENIX_PROJECT_NAME).strip()
        or DEFAULT_PHOENIX_PROJECT_NAME
    )
    phoenix_export_enabled = _parse_bool_env("PHOENIX_EXPORT_ENABLED", True)
    phoenix_auto_start = _parse_bool_env("PHOENIX_AUTO_START", False)
    # Read strictly as presence booleans — never store or emit raw credential values here.
    availability = ProviderAvailability(
        mistral_key_present=bool(os.getenv("MISTRAL_KEY", "").strip()),
        sarvam_key_present=sarvam_key_present,
        external_calls_enabled=sarvam_key_present or bool(load_mistral_api_key()),
        mistral_authorizes_sarvam=False,
    )
    settings = Settings(
        host=host,
        port=port,
        allowed_origins=allowed_origins,
        observability_db_path=db_path or None,
        phoenix_collector_url=phoenix_url,
        phoenix_project_name=phoenix_project,
        phoenix_export_enabled=phoenix_export_enabled,
        phoenix_auto_start=phoenix_auto_start,
        trace_ids_enabled=True,
        sarvam_model_id=os.getenv("SARVAM_MODEL_ID", "sarvam-105b-conversations").strip()
        or "sarvam-105b-conversations",
        sarvam_api_base_url=os.getenv("SARVAM_API_BASE_URL", "https://api.sarvam.ai/v2").strip()
        or "https://api.sarvam.ai/v2",
        sarvam_tts_base_url=os.getenv("SARVAM_TTS_BASE_URL", "https://api.sarvam.ai").strip()
        or "https://api.sarvam.ai",
        sarvam_tts_voice=os.getenv("SARVAM_TTS_VOICE", "simran_en_customer").strip()
        or "simran_en_customer",
        sarvam_tts_model=os.getenv("SARVAM_TTS_MODEL", "bulbul:v4-flash").strip()
        or "bulbul:v4-flash",
        sarvam_tts_timeout_seconds=float(os.getenv("SARVAM_TTS_TIMEOUT_SECONDS", "15.0")),
        # Ticket #9: Persist snapshots in an ignored local SQLite file (never committed to Git).
        replay_db_path=os.getenv("CALLER_AGENT_REPLAY_DB_PATH", str(DEFAULT_REPLAY_DB_PATH)).strip()
        or None,
        provider_availability=availability,
    )
    settings.validate_loopback()
    return settings
