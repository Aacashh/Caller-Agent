"""Speech-to-text adapters (Ticket #2: Saaras v4 + offline EN/HI/HX fixtures)."""

from app.adapters.stt.audio_convert import Pcm16MonoResampler, validate_saaras_audio_format
from app.adapters.stt.fixture_stt import (
    DEFAULT_FIXTURE_ID,
    SAARAS_V4_FIXTURES,
    FixtureClip,
    FixtureSTTStreamError,
    FixtureSaarasV4STTAdapter,
    generate_synthetic_clip_pcm,
    list_public_fixture_metadata,
)
from app.adapters.stt.noop import FixtureSTTAdapter, NoopSTTAdapter
from app.adapters.stt.saaras_v4 import (
    SAARAS_V4_MODEL,
    SAARAS_V4_WS_URL,
    SUPPORTED_SAARAS_MODES,
    SUPPORTED_SAARAS_MODELS,
    STTAdapterError,
    STTConfigurationError,
    STTStreamError,
    SaarasV4STTAdapter,
    build_saaras_ws_url,
    detect_script,
)

__all__ = [
    "DEFAULT_FIXTURE_ID",
    "FixtureClip",
    "FixtureSTTAdapter",
    "FixtureSTTStreamError",
    "FixtureSaarasV4STTAdapter",
    "NoopSTTAdapter",
    "Pcm16MonoResampler",
    "SAARAS_V4_FIXTURES",
    "SAARAS_V4_MODEL",
    "SAARAS_V4_WS_URL",
    "STTAdapterError",
    "STTConfigurationError",
    "STTStreamError",
    "SUPPORTED_SAARAS_MODES",
    "SUPPORTED_SAARAS_MODELS",
    "SaarasV4STTAdapter",
    "build_saaras_ws_url",
    "detect_script",
    "generate_synthetic_clip_pcm",
    "list_public_fixture_metadata",
    "validate_saaras_audio_format",
]
