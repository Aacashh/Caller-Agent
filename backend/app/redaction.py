"""Payload redaction helpers keeping secrets, OTPs, and raw audio out of events/logs."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

REDACTED_VALUE = "[REDACTED]"

_SENSITIVE_KEY_PATTERN = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|authorization|cookie|"
    r"otp|pin|cvv|pan|aadhaar|ssn|raw[_-]?audio|pcm|audio[_-]?bytes)",
    re.IGNORECASE,
)

_BEARER_PATTERN = re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_KEY_LIKE_PATTERN = re.compile(r"\b(?:sk|pk|key|sarvam|mistral)[-_][A-Za-z0-9]{12,}\b", re.IGNORECASE)
_OTP_TEXT_PATTERN = re.compile(
    r"(\b(?:otp|pin|passcode|verification\s+code|one[- ]time\s+password)\b"
    r"(?:\s+is\b)?[\s:=-]*)\d{4,8}\b",
    re.IGNORECASE,
)
_LONG_DIGIT_PATTERN = re.compile(r"\b\d{10,16}\b")


def redact_text(value: str) -> str:
    """Redact credential-like tokens, fake/real OTP codes, and long account-like digit runs."""
    result = _BEARER_PATTERN.sub(f"Bearer {REDACTED_VALUE}", value)
    result = _KEY_LIKE_PATTERN.sub(REDACTED_VALUE, result)
    result = _OTP_TEXT_PATTERN.sub(rf"\1{REDACTED_VALUE}", result)
    result = _LONG_DIGIT_PATTERN.sub(REDACTED_VALUE, result)
    return result


def redact_payload(value: Any) -> Any:
    """Return a deep-copied redacted representation safe for event emission, logs, and traces."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"[binary_omitted:{len(value)}_bytes]"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _SENSITIVE_KEY_PATTERN.search(key_str):
                sanitized[key_str] = REDACTED_VALUE
            else:
                sanitized[key_str] = redact_payload(item)
        return sanitized
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [redact_payload(item) for item in value]
    return value
