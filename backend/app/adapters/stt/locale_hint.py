"""Normalize each turn independently, including provider auto and ISO hints."""
from app.adapters.dialogue.emi_domain import detect_language


def transcript_locale(text: str, hint: str | None) -> str:
    detected = detect_language(text)
    if detected != "en-IN":
        return detected
    code = (hint or "").lower().replace("_", "-")
    if code in {"hi", "hi-in", "hin", "hindi"}:
        return "hi-IN"
    if code in {"hi-latn", "hinglish", "hx", "hx-in"}:
        return "hi-Latn"
    return "en-IN"
