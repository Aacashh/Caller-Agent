"""TTS adapter registry and backend-only credential resolution (Ticket #3)."""

from __future__ import annotations

from app.adapters.protocols import TTSAdapter
from app.adapters.tts.bulbul_v4 import BulbulV4TTSAdapter
from app.adapters.tts.canned import CannedTTSAdapter
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter
from app.adapters.tts.models import (
    DEFAULT_BULBUL_VOICE,
    TTS_MODEL_BULBUL_V4,
    TTS_MODEL_BULBUL_V4_FIXTURE,
    TTS_PROVIDER_BULBUL,
    TTS_PROVIDER_CANNED,
    TTS_PROVIDER_FIXTURE,
    MissingTTSCredentialsError,
    TTSProviderDescriptor,
)
from app.config import Settings, load_sarvam_api_key, load_mistral_api_key
from app.voice_catalog import MODELS, local_dir, model_blocker, model_ids


def resolve_sarvam_api_key() -> str | None:
    """Read SARVAM_API_KEY (or SARVAM_KEY fallback) strictly on the backend without logging its value."""
    return load_sarvam_api_key()


def build_tts_adapter(
    provider_id: str,
    *,
    settings: Settings,
    voice: str | None = None,
    api_key_override: str | None = None,
    controls: dict | None = None,
) -> TTSAdapter:
    """Instantiate the explicitly requested TTS adapter with zero silent provider fallback."""
    from app.adapters.tts.controls import validate_controls
    options = dict(controls or {})
    validate_controls(provider_id, options)
    voice = options.pop("voice", voice)
    if provider_id in model_ids("tts", "mistral"):
        from app.adapters.tts.voxtral import VoxtralTTSAdapter
        key = load_mistral_api_key()
        if not key:
            raise ValueError("Configure MISTRAL_KEY on the backend.")
        return VoxtralTTSAdapter(api_key=key, model=provider_id, voice_id=voice or "voice_3139")
    if provider_id in model_ids("tts", "local"):
        blocker = model_blocker(provider_id, settings)
        if blocker:
            raise ValueError(blocker)
        if provider_id == "local-dhvaani":
            from app.adapters.tts.local_dhvaani import LocalDhVaaniTTSAdapter
            return LocalDhVaaniTTSAdapter(local_dir(provider_id), **options)
        if provider_id == "local-piper":
            from app.adapters.tts.local_piper import LocalPiperTTSAdapter
            return LocalPiperTTSAdapter(local_dir(provider_id), **options)
        if provider_id == "local-kokoro":
            from app.adapters.tts.local_kokoro import LocalKokoroTTSAdapter
            return LocalKokoroTTSAdapter(model_dir=local_dir(provider_id), voice=voice or "hf_alpha", **options)
        from app.adapters.tts.local_pocket import LocalPocketTTSAdapter
        return LocalPocketTTSAdapter(model_dir=local_dir(provider_id), **options)
    if provider_id == TTS_PROVIDER_CANNED:
        return CannedTTSAdapter(duration_ms=settings.canned_reply_duration_ms)

    if provider_id == TTS_PROVIDER_FIXTURE:
        return FixtureBulbulV4TTSAdapter(
            voice_id=voice or settings.sarvam_tts_voice or DEFAULT_BULBUL_VOICE,
        )

    if provider_id == TTS_PROVIDER_BULBUL:
        api_key = api_key_override if api_key_override is not None else resolve_sarvam_api_key()
        if not api_key or not api_key.strip():
            raise MissingTTSCredentialsError()
        return BulbulV4TTSAdapter(
            api_key=api_key,
            controls=options,
            voice_id=voice or settings.sarvam_tts_voice or DEFAULT_BULBUL_VOICE,
            base_url=settings.sarvam_tts_base_url,
            model_id=settings.sarvam_tts_model or TTS_MODEL_BULBUL_V4,
            timeout_seconds=settings.sarvam_tts_timeout_seconds,
        )

    raise ValueError(
        f"Unknown TTS provider {provider_id!r}. "
        "Choose an engine from /api/tts/status."
    )


def list_tts_providers(settings: Settings) -> list[TTSProviderDescriptor]:
    """Return safe public readiness descriptors (never includes secret values)."""
    sarvam_present = bool(resolve_sarvam_api_key())
    return [
        *[
            TTSProviderDescriptor(
                provider_id=mid, model_id=mid, label=MODELS[mid]["label"],
                default_voice=voice, available=blocker is None,
                uses_external_network=provider == "mistral", supports_streaming=provider in {"mistral", "local"},
                blocking_reason=blocker,
            )
            for mid, voice in (
                ("voxtral-mini-tts-3-1", "voice_3139"),
                ("local-dhvaani", "synthetic-demo"),
                ("local-piper", "lessac"),
                ("local-kokoro", "hf_alpha"),
                ("local-pocket-indian-english", "hindifullmale"),
            )
            for provider, blocker in [(MODELS[mid]["provider"], model_blocker(mid, settings))]
        ],
        TTSProviderDescriptor(
            provider_id=TTS_PROVIDER_FIXTURE,
            model_id=TTS_MODEL_BULBUL_V4_FIXTURE,
            label="Offline Fixture · Bulbul v4 Flash",
            default_voice=settings.sarvam_tts_voice or DEFAULT_BULBUL_VOICE,
            available=True,
            uses_external_network=False,
            supports_streaming=True,
            blocking_reason=None,
        ),
        TTSProviderDescriptor(
            provider_id=TTS_PROVIDER_BULBUL,
            model_id=settings.sarvam_tts_model or TTS_MODEL_BULBUL_V4,
            label="Live · Sarvam Bulbul v4 Flash",
            default_voice=settings.sarvam_tts_voice or DEFAULT_BULBUL_VOICE,
            available=sarvam_present,
            uses_external_network=True,
            supports_streaming=True,
            blocking_reason=(
                None
                if sarvam_present
                else "SARVAM_API_KEY missing on backend (MISTRAL_KEY cannot authenticate Sarvam)."
            ),
        ),
        TTSProviderDescriptor(
            provider_id=TTS_PROVIDER_CANNED,
            model_id="chime-v1",
            label="Ticket #1 Canned Chime",
            default_voice="chime-v1",
            available=True,
            uses_external_network=False,
            supports_streaming=False,
            blocking_reason=None,
        ),
    ]
