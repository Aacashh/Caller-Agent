"""Voice-matched, in-memory cached conversational engagement cues (backchannels & thinking fillers).

Synthesizes short cues ("Uh-huh.", "Right.", "Hmm.", "Um, let me see.", "जी।", "हम्म।")
once per (provider, voice, sample_rate, language, phrase) using the active TTS engine and
serves them over a dedicated REST endpoint so raw PCM never enters SQLite or Phoenix traces.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

from app.adapters.tts.models import MissingTTSCredentialsError
from app.adapters.tts.pronunciation import speech_text
from app.adapters.tts.registry import build_tts_adapter
from app.config import Settings
from app.contracts.session import AudioFormat
from app.voice_catalog import MODELS

LISTENING_CUES: dict[str, tuple[str, ...]] = {
    "en-IN": ("Uh-huh.", "Right.", "Hmm."),
    "hi-IN": ("जी।", "हम्म।", "अच्छा।"),
    "hi-Latn": ("जी।", "हम्म।", "अच्छा।"),
}

THINKING_CUES: dict[str, tuple[str, ...]] = {
    "en-IN": ("Hmm, okay.", "Um, let me see.", "Right, got it."),
    "hi-IN": ("हम्म, ठीक है।", "अच्छा, देखती हूँ।", "जी, समझ गई।"),
    "hi-Latn": ("हम्म, ठीक है।", "अच्छा, देखती हूँ।", "जी, समझ गई।"),
}

_SKIP_PROVIDERS = frozenset({"canned-pcm-local", "fixture-bulbul-v4"})
_MAX_CACHE_ENTRIES = 256
_CLIP_TIMEOUT_SECONDS = 5.0

# Key: (provider_id, voice_id, sample_rate_hz, lang_key, phrase) -> mono PCM16LE bytes.
_CUE_CACHE: dict[tuple[str, str, int, str, str], bytes] = {}


def _resolve_lang_key(language: str | None) -> str:
    raw = (language or "").strip().lower().replace("_", "-")
    if raw in {"hi", "hi-in", "hindi"}:
        return "hi-IN"
    if raw in {"hi-latn", "hinglish", "hx"}:
        return "hi-Latn"
    return "en-IN"


def clear_backchannel_cache() -> None:
    """Clear the in-memory cue cache (used by tests)."""
    _CUE_CACHE.clear()


async def _synthesize_clip(
    adapter: Any,
    phrase: str,
    audio_format: AudioFormat,
    lang_key: str,
) -> bytes | None:
    cache_key = (adapter.provider_id, adapter.voice_id, audio_format.sample_rate_hz, lang_key, phrase)
    cached = _CUE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    spoken = speech_text(phrase, lang_key)
    buf = bytearray()
    try:
        async with asyncio.timeout(_CLIP_TIMEOUT_SECONDS):
            async for chunk in adapter.synthesize(spoken, audio_format, language=lang_key):
                if chunk.pcm_bytes:
                    buf.extend(chunk.pcm_bytes)
    except Exception:  # noqa: BLE001 — optional engagement cue must never break a call
        return None

    if not buf:
        return None
    pcm = bytes(buf)
    if len(_CUE_CACHE) >= _MAX_CACHE_ENTRIES:
        _CUE_CACHE.pop(next(iter(_CUE_CACHE)))
    _CUE_CACHE[cache_key] = pcm
    return pcm


async def get_backchannel_bank(
    *,
    provider_id: str,
    settings: Settings,
    sample_rate_hz: int = 16_000,
    language: str | None = None,
    voice_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return base64-encoded PCM16LE listening and thinking cues in the active TTS voice."""
    if provider_id in _SKIP_PROVIDERS or provider_id not in MODELS:
        return {"sample_rate_hz": sample_rate_hz, "listening": [], "thinking": []}

    model_info = MODELS[provider_id]
    if model_info.get("stage") != "tts" or model_info.get("provider") == "fixture":
        return {"sample_rate_hz": sample_rate_hz, "listening": [], "thinking": []}

    try:
        adapter = build_tts_adapter(
            provider_id,
            settings=settings,
            controls=voice_settings or None,
        )
    except (MissingTTSCredentialsError, ValueError):
        return {"sample_rate_hz": sample_rate_hz, "listening": [], "thinking": []}

    lang_key = _resolve_lang_key(language)
    audio_format = AudioFormat(sample_rate_hz=sample_rate_hz)
    listening_phrases = LISTENING_CUES[lang_key]
    thinking_phrases = THINKING_CUES[lang_key]

    is_local = model_info.get("provider") == "local"
    listening_items: list[dict[str, str]] = []
    thinking_items: list[dict[str, str]] = []

    if is_local:
        # Serialize local TTS calls to avoid contending on local GPU/CPU synthesis locks.
        for phrase in listening_phrases:
            pcm = await _synthesize_clip(adapter, phrase, audio_format, lang_key)
            if pcm:
                listening_items.append({"text": phrase, "pcm_b64": base64.b64encode(pcm).decode("ascii")})
        for phrase in thinking_phrases:
            pcm = await _synthesize_clip(adapter, phrase, audio_format, lang_key)
            if pcm:
                thinking_items.append({"text": phrase, "pcm_b64": base64.b64encode(pcm).decode("ascii")})
    else:
        # Cloud TTS supports concurrent synthesis; run in parallel with a small semaphore.
        sem = asyncio.Semaphore(3)

        async def _run(phrase: str) -> tuple[str, bytes | None]:
            async with sem:
                return phrase, await _synthesize_clip(adapter, phrase, audio_format, lang_key)

        l_results = await asyncio.gather(*(_run(p) for p in listening_phrases))
        t_results = await asyncio.gather(*(_run(p) for p in thinking_phrases))
        for phrase, pcm in l_results:
            if pcm:
                listening_items.append({"text": phrase, "pcm_b64": base64.b64encode(pcm).decode("ascii")})
        for phrase, pcm in t_results:
            if pcm:
                thinking_items.append({"text": phrase, "pcm_b64": base64.b64encode(pcm).decode("ascii")})

    return {
        "provider": adapter.provider_id,
        "voice": adapter.voice_id,
        "sample_rate_hz": sample_rate_hz,
        "language": lang_key,
        "listening": listening_items,
        "thinking": thinking_items,
    }
