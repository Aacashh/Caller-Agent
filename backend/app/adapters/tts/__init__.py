"""Text-to-speech adapters (Ticket #3: Bulbul v4 Flash + offline fixture)."""

from app.adapters.tts.bulbul_v4 import BulbulV4TTSAdapter
from app.adapters.tts.canned import CannedTTSAdapter, generate_canned_reply_pcm
from app.adapters.tts.fixture_tts import FixtureBulbulV4TTSAdapter, synthesize_fixture_speech_pcm
from app.adapters.tts.models import (
    DEFAULT_BULBUL_VOICE,
    TTS_MODEL_BULBUL_V4,
    TTS_MODEL_BULBUL_V4_FIXTURE,
    TTS_PROVIDER_BULBUL,
    TTS_PROVIDER_CANNED,
    TTS_PROVIDER_FIXTURE,
    TTS_SAMPLE_REPLIES,
    MissingTTSCredentialsError,
    TTSSynthesisError,
    TTSSynthesizeRequest,
)
from app.adapters.tts.registry import build_tts_adapter, list_tts_providers

__all__ = [
    "BulbulV4TTSAdapter",
    "CannedTTSAdapter",
    "DEFAULT_BULBUL_VOICE",
    "FixtureBulbulV4TTSAdapter",
    "MissingTTSCredentialsError",
    "TTS_MODEL_BULBUL_V4",
    "TTS_MODEL_BULBUL_V4_FIXTURE",
    "TTS_PROVIDER_BULBUL",
    "TTS_PROVIDER_CANNED",
    "TTS_PROVIDER_FIXTURE",
    "TTS_SAMPLE_REPLIES",
    "TTSSynthesisError",
    "TTSSynthesizeRequest",
    "build_tts_adapter",
    "generate_canned_reply_pcm",
    "list_tts_providers",
    "synthesize_fixture_speech_pcm",
]
