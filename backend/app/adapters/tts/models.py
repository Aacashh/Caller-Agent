"""Shared models, sample catalog, and errors for Ticket #3 TTS adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TTS_MODEL_BULBUL_V4 = "bulbul:v4-flash"
TTS_MODEL_BULBUL_V4_FIXTURE = "bulbul:v4-flash (fixture)"
DEFAULT_BULBUL_VOICE = "simran_en_customer"

TTS_PROVIDER_CANNED = "canned-pcm-local"
TTS_PROVIDER_FIXTURE = "fixture-bulbul-v4"
TTS_PROVIDER_BULBUL = "bulbul-v4-flash"

SUPPORTED_BULBUL_SAMPLE_RATES_HZ: frozenset[int] = frozenset({8_000, 16_000, 22_050, 24_000})

LanguageMode = Literal["en-IN", "hi-IN", "hx-IN"]


@dataclass(frozen=True, slots=True)
class TTSSampleReply:
    id: str
    language_mode: LanguageMode
    language_label: str
    sarvam_language_code: str
    month_token: str
    amount_token: str
    text: str


TTS_SAMPLE_REPLIES: tuple[TTSSampleReply, ...] = (
    TTSSampleReply(
        id="sample-en",
        language_mode="en-IN",
        language_label="English (EN)",
        sarvam_language_code="en-IN",
        month_token="May",
        amount_token="₹4,500",
        text=(
            "This is a simulated reply. Your May EMI of ₹4,500 shows as debited, "
            "though posting is still pending."
        ),
    ),
    TTSSampleReply(
        id="sample-hi",
        language_mode="hi-IN",
        language_label="Hindi (HI)",
        sarvam_language_code="hi-IN",
        month_token="मई",
        amount_token="₹4,500",
        text=(
            "यह एक सिमुलेटेड जवाब है। आपकी मई की ₹4,500 की ईएमआई डेबिट दिख रही है, "
            "लेकिन पोस्टिंग अभी लंबित है।"
        ),
    ),
    TTSSampleReply(
        id="sample-hx",
        language_mode="hx-IN",
        language_label="Hinglish (HX)",
        sarvam_language_code="hi-IN",
        month_token="May",
        amount_token="₹4,500",
        text=(
            "Yeh simulated reply hai. Aapki May ki ₹4,500 ki EMI debit dikh rahi hai, "
            "lekin posting abhi pending hai."
        ),
    ),
)

_SAMPLE_BY_MODE: dict[str, TTSSampleReply] = {
    sample.language_mode: sample for sample in TTS_SAMPLE_REPLIES
}


def get_sample_reply(language_mode: LanguageMode = "en-IN") -> TTSSampleReply:
    return _SAMPLE_BY_MODE.get(language_mode, TTS_SAMPLE_REPLIES[0])


def normalize_sarvam_language(language: str | None) -> str:
    """Map UI/session language labels to a Sarvam Bulbul v4 Flash BCP-47 language code."""
    if not language:
        return "en-IN"
    cleaned = language.strip()
    lowered = cleaned.lower()
    if lowered in {"hx", "hx-in", "hinglish", "en-hi", "hi-en"}:
        return "hi-IN"
    if lowered in {"hi", "hi-in", "hindi"}:
        return "hi-IN"
    if lowered in {"en", "en-in", "english"}:
        return "en-IN"
    return cleaned


def validate_bulbul_v4_voice(voice_id: str) -> str:
    """Reject empty or legacy Bulbul v3 flat names (v4 Flash requires persona IDs)."""
    cleaned = voice_id.strip()
    if not cleaned:
        raise ValueError("Bulbul v4 Flash voice/speaker ID cannot be empty.")
    if "_" not in cleaned:
        raise ValueError(
            f"Voice {cleaned!r} looks like a legacy Bulbul v3 short name. "
            f"Bulbul v4 Flash requires persona IDs such as {DEFAULT_BULBUL_VOICE!r} "
            "or 'shubh_enhi_ads'."
        )
    return cleaned


def format_sample_spec(encoding: str, channels: int, sample_rate_hz: int) -> str:
    return f"{encoding} / {channels}ch / {sample_rate_hz} Hz"


class TTSSynthesizeRequest(BaseModel):
    """WebSocket control message triggering direct TTS synthesis (Ticket #3)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["tts.synthesize"]
    request_id: str | None = None
    text: str = Field(min_length=1, max_length=2000)
    language: str | None = Field(default=None, max_length=24)
    provider: str | None = Field(default=None, max_length=64)
    voice: str | None = Field(default=None, max_length=80)


class MissingTTSCredentialsError(RuntimeError):
    """Raised when live Sarvam Bulbul v4 Flash is requested without SARVAM_API_KEY."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or (
                "SARVAM_API_KEY is not configured on the backend. "
                "MISTRAL_KEY cannot authenticate Sarvam. "
                "Configure SARVAM_API_KEY in the backend environment/.env or switch "
                "to fixture-bulbul-v4."
            )
        )
        self.code = "missing_credentials"
        self.retryable = True


class TTSSynthesisError(RuntimeError):
    """Sanitized synthesis failure safe to surface to clients, logs, and event streams."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "tts_synthesis_failed",
        retryable: bool = True,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class TTSProviderDescriptor:
    provider_id: str
    model_id: str
    label: str
    default_voice: str
    available: bool
    uses_external_network: bool
    supports_streaming: bool
    blocking_reason: str | None = None

    def to_public_dict(self) -> dict[str, object]:
        return {
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "label": self.label,
            "default_voice": self.default_voice,
            "available": self.available,
            "uses_external_network": self.uses_external_network,
            "supports_streaming": self.supports_streaming,
            "blocking_reason": self.blocking_reason,
        }
