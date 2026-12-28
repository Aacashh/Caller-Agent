"""Defense-in-depth redaction applied before SQLite persistence and OTLP export (Ticket #5).

Wraps app.redaction helpers without modifying shared Ticket #1 redaction.py, adding coverage
for hyphenated/underscored API keys, key=value secrets in error messages, and base64 audio fields.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.adapters.dialogue.emi_domain import sanitize_sensitive_text  # Ticket #4/#5
from app.redaction import REDACTED_VALUE, redact_payload
from app.voice_catalog import MODELS, PIPELINES

_EXTRA_SENSITIVE_KEY_PATTERN = re.compile(
    r"(api[_-]?key|x-api-key|secret|token|password|passwd|authorization|cookie|"
    r"otp|pin|passcode|cvv|pan|aadhaar|ssn|raw[_-]?audio|pcm|audio[_-]?bytes|"
    r"audio[_-]?base64|audio[_-]?b64|wav[_-]?bytes|credential|bearer)",
    re.IGNORECASE,
)

# Catches hyphen/underscore-delimited keys such as sk-test-1234567890abcd or srv_fake_secret_987654,
# while preserving public non-secret Sarvam model identifiers (sarvam-105b, sarvam-105b-conversations).
_EXTENDED_KEY_PATTERN = re.compile(
    r"\b(?!sarvam-105b(?:-conversations)?\b)(?:sk|pk|srv|mstr|key|sarvam|mistral)[-_][A-Za-z0-9_-]{10,}\b",
    re.IGNORECASE,
)

# Catches inline key=value or key: value credentials inside freeform text or error messages.
_INLINE_KV_SECRET_PATTERN = re.compile(
    r"(\b(?:sarvam[_-]?api[_-]?key|sarvam[_-]?key|mistral[_-]?key|x-api-key|api[_-]?key|"
    r"access[_-]?token|refresh[_-]?token|auth[_-]?token|secret|password|passwd|"
    r"authorization|otp|pin|passcode)\b"
    r"(?:\s+code)?(?:\s+is)?[\s]*[:=][\s]*)"
    r"([^\s,;\"'\]\}]+)",
    re.IGNORECASE,
)

# Catches space-separated OTP/PIN phrases like "mera otp 482910" or "fake OTP 991122".
_INLINE_OTP_WORDS_PATTERN = re.compile(
    r"(\b(?:otp|pin|passcode|verification\s+code|one[- ]time\s+password)\b"
    r"(?:\s+is|\s+was|\s+number|\s+code)?[\s:=-]+)"
    r"(\d{4,8})\b",
    re.IGNORECASE,
)

_BASIC_AUTH_PATTERN = re.compile(r"\bBasic\s+[A-Za-z0-9+/=]{8,}", re.IGNORECASE)


def sanitize_text_deep(value: str) -> str:
    """Redact credentials, Bearer/Basic auth, API keys, EN/HI/HX/Devanagari OTPs, and long digit runs."""
    result = sanitize_sensitive_text(value)
    result = _BASIC_AUTH_PATTERN.sub(f"Basic {REDACTED_VALUE}", result)
    result = _INLINE_KV_SECRET_PATTERN.sub(rf"\1{REDACTED_VALUE}", result)
    result = _INLINE_OTP_WORDS_PATTERN.sub(rf"\1{REDACTED_VALUE}", result)
    result = _EXTENDED_KEY_PATTERN.sub(
        lambda m: m[0] if m[0] in MODELS or m[0] in PIPELINES else REDACTED_VALUE, result
    )
    return result


_NON_SECRET_USAGE_COUNTER_KEYS = frozenset(
    {
        "llm_prompt_tokens",
        "llm_completion_tokens",
        "llm_total_tokens",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "cached_tokens",
        "cached_prompt_tokens",
    }
)


def sanitize_payload_deep(value: Any) -> Any:
    """Deep-copy and redact any payload/attribute structure prior to storage or export."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"[binary_omitted:{len(value)}_bytes]"
    if isinstance(value, str):
        return sanitize_text_deep(value)
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if (
                key_str.lower() in _NON_SECRET_USAGE_COUNTER_KEYS
                and isinstance(item, (int, float))
                and not isinstance(item, bool)
            ):
                sanitized[key_str] = item
            elif _EXTRA_SENSITIVE_KEY_PATTERN.search(key_str):
                sanitized[key_str] = REDACTED_VALUE
            else:
                sanitized[key_str] = sanitize_payload_deep(item)
        return sanitized
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [sanitize_payload_deep(item) for item in value]
    # Run base redaction as a final check for plain scalars.
    return redact_payload(value)


def sanitize_error_message(error: BaseException | str | None) -> str | None:
    """Return a redacted short error string safe for SQLite, APIs, and logs."""
    if error is None:
        return None
    raw = str(error) if isinstance(error, str) else f"{type(error).__name__}: {error}"
    cleaned = sanitize_text_deep(raw).strip()
    if len(cleaned) > 400:
        return cleaned[:397] + "..."
    return cleaned
