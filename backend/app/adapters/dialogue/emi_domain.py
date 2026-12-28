"""Shared EMI dialogue domain utilities (redaction, language, slot/consent checks, policy gate).

Used by both scripted_emi.py and sarvam_105b.py so backend guardrails remain identical
across fixture doubles and live Sarvam 105B Conversations calls.
"""

from __future__ import annotations

import re
from typing import Literal

from app.adapters.dialogue.caller_cues import APP_ACCESS, HUMAN_SUPPORT
from app.redaction import REDACTED_VALUE, redact_text

DetectedLanguage = Literal["en-IN", "hi-IN", "hi-Latn"]
ConsentIntent = Literal["granted", "declined", "ambiguous"]

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

# Additional HI/HX OTP/PIN scrubbing applied alongside app.redaction.redact_text.
_EXTENDED_OTP_AFTER_RE = re.compile(
    r"(\b(?:otp|pin|passcode|verification\s+code|one[- ]time\s+password|code)\b"
    r"(?:\s+(?:is|was|hai|no\.?|number))?[\s:=-]*)\d{4,8}\b",
    re.IGNORECASE,
)
_EXTENDED_OTP_BEFORE_RE = re.compile(
    r"\b\d{4,8}(\s+(?:is\s+my\s+|mera\s+|my\s+)?(?:otp|pin|passcode|code)\b(?:\s+hai)?)",
    re.IGNORECASE,
)
_DEVANAGARI_OTP_RE = re.compile(
    r"((?:ओटीपी|पिन|पासकोड|कोड)(?:\s*(?:है|नंबर|:|=|-))*\s*)[\d०-९]{4,8}"
)
_DEVANAGARI_OTP_BEFORE_RE = re.compile(
    r"[\d०-९]{4,8}(\s*(?:मेरा\s*)?(?:ओटीपी|पिन|पासकोड)(?:\s*है)?)"
)
_SENSITIVE_LABEL_RE = re.compile(
    r"(?:\b(?:otp|pin|passcode|cvv|aadhaar|pan|verification\s+code|one[- ]time\s+password)\b"
    r"|ओटीपी|पिन|पासकोड|आधार|पैन)",
    re.IGNORECASE,
)

# Hinglish marker tokens distinguishing hi-Latn from en-IN.
_HINGLISH_MARKERS = re.compile(
    r"\b(?:mera|meri|mere|hai|hain|nahi|nahin|haan|ha|kist|wali|wala|lekin|par|gaya|gayi|"
    r"ho|dikh|raha|rahi|kar|karo|kardo|dijiye|batao|bataiye|kab|kya|kaise|aur|mujhe|aap|"
    r"theek|mat|dobara|rupaye|paise|baad|pehle|abhi|shikayat|darj|chahiye|bhi|ki|ka|ke)\b",
    re.IGNORECASE,
)

_DECLINE_RE = re.compile(
    r"(?:\b(?:no|nope|don'?t|do\s+not|decline|cancel|not\s+now|hold\s+off|skip|"
    r"nahi|nahin|na\s+karein|mat\s+karo|mat\s+darj|mat\s+banao|rehne\s+do)\b|"
    r"नहीं|मत\s*करो|मत\s*दर्ज|रद्द|अभी\s*नहीं|रहने\s*दो)",
    re.IGNORECASE,
)
_GRANT_RE = re.compile(
    r"(?:\b(?:yes|yep|yeah|confirm|confirmed|proceed|go\s+ahead|please\s+file|file\s+it|"
    r"create\s+(?:it|a\s+complaint|the\s+complaint)|register\s+(?:it|a\s+complaint|the\s+complaint)|"
    r"submit\s+(?:it|a\s+complaint|the\s+complaint)|i\s+consent|i\s+agree|"
    r"haan|ha|han|ji\s+haan|kar\s+do|kar\s+dijiye|kardo|darj\s+kar(?:o|do|dijiye)?|"
    r"complaint\s+(?:kar|file|register|banao|darj))\b|"
    r"हाँ|हां|जी\s*हाँ|दर्ज\s*कर|कर\s*दो|कर\s*दीजिए|सहमत|स्वीकार|शिकायत\s*दर्ज\s*कर)",
    re.IGNORECASE,
)
_PASS_CHALLENGE_RE = re.compile(
    r"(?:\b(?:kavach|pass|passed|verified|sim-ok|ok-sim|check\s+passed|verify\s+pass)\b|"
    r"सफल|कवच|वेरीफाई\s*हो\s*गया)",
    re.IGNORECASE,
)
_FAIL_CHALLENGE_RE = re.compile(
    r"(?:\b(?:fail|failed|wrong|invalid|galat|mismatch|incorrect)\b|गलत|फेल|असफल)",
    re.IGNORECASE,
)
_ALIAS_RE = re.compile(r"\b(synth-aarav-01|aarav-demo|aarav\s+demo|aarav)\b", re.IGNORECASE)
_DEMO_REF_RE = re.compile(r"\bDEMO-EMI-\d{6}-\d{3}\b")

# Prohibited response claims (policy guardrail validator).
_DUP_PAYMENT_RE = re.compile(
    r"(?:\b(?:pay\s+again|make\s+(?:a\s+)?second\s+payment|re-?pay\s+now|dobara\s+(?:pay|payment|bhugtan)|"
    r"pay\s+twice|second\s+payment\s+kar)\b|दोबारा\s*भुगतान\s*करें|फिर\s*से\s*पेमेंट\s*करें)",
    re.IGNORECASE,
)
_GUARANTEED_REFUND_RE = re.compile(
    r"(?:\b(?:guaranteed\s+refund|refund\s+is\s+guaranteed|will\s+definitely\s+(?:get\s+a\s+)?refund|"
    r"refund\s+within\s+\d+\s+days\s+guaranteed|pakka\s+refund|guarantee\s+hai\s+refund)\b|"
    r"रिफंड\s*की\s*गारंटी\s*है|पक्का\s*रिफंड\s*मिलेगा)",
    re.IGNORECASE,
)
_PROHIBITION_CONTEXT_RE = re.compile(
    r"(?:\b(?:not|no|never|avoid|without|don'?t|do\s+not|cannot|can'?t|rather\s+than|"
    r"instead\s+of|nahi|mat|na|bajay)\b|नहीं|मत|बजाय|बिना)",
    re.IGNORECASE,
)


def sanitize_sensitive_text(text: str) -> str:
    """Scrub secrets, long digit runs, and EN/HI/HX OTP/PIN codes before storing or emitting."""
    if not text:
        return ""
    cleaned = redact_text(text)
    cleaned = _EXTENDED_OTP_AFTER_RE.sub(rf"\1{REDACTED_VALUE}", cleaned)
    cleaned = _EXTENDED_OTP_BEFORE_RE.sub(rf"{REDACTED_VALUE}\1", cleaned)
    cleaned = _DEVANAGARI_OTP_RE.sub(rf"\1{REDACTED_VALUE}", cleaned)
    cleaned = _DEVANAGARI_OTP_BEFORE_RE.sub(rf"{REDACTED_VALUE}\1", cleaned)
    return cleaned


def contains_sensitive_credential(text: str) -> bool:
    """Return True when caller text appears to volunteer a real/fake OTP, PIN, or credential."""
    normalized = text.translate(_DEVANAGARI_DIGITS)
    has_label = bool(_SENSITIVE_LABEL_RE.search(text))
    has_code_digits = bool(re.search(r"\b\d{4,8}\b", normalized))
    if has_label and has_code_digits:
        return True
    if _DEVANAGARI_OTP_RE.search(text) or _DEVANAGARI_OTP_BEFORE_RE.search(text):
        return True
    if re.search(r"\b\d{12}\b", normalized):  # Aadhaar-like run
        return True
    return False


def detect_language(text: str | None) -> DetectedLanguage:
    """Detect EN, HI (Devanagari), or HX (Hinglish) for language-matched replies."""
    if not text:
        return "en-IN"
    if _DEVANAGARI_RE.search(text):
        return "hi-IN"
    if _HINGLISH_MARKERS.search(text):
        return "hi-Latn"
    return "en-IN"


def language_short_code(language: str | None) -> Literal["EN", "HI", "HX"]:
    if language == "hi-IN":
        return "HI"
    if language == "hi-Latn":
        return "HX"
    return "EN"


def normalize_month(raw: str | None) -> str | None:
    if not raw:
        return None
    token = raw.strip().lower()
    if token in {"2026-05", "may", "may 2026", "05", "5", "मई"}:
        return "2026-05"
    if token in {"2026-06", "june", "june 2026", "06", "6", "जून"}:
        return "2026-06"
    if re.fullmatch(r"2026-(?:0[1-9]|1[0-2])", token):
        return token
    return None


def extract_month(text: str) -> str | None:
    """Extract requested EMI month while respecting explicit corrections ('not June, May')."""
    lower = text.lower()
    may_negated = bool(
        re.search(
            r"(?:\bnot\s+may\b|\bmay\s+(?:nahi|nahin|not)\b|मई\s+(?:की\s+)?नहीं)",
            lower,
        )
    )
    june_negated = bool(
        re.search(
            r"(?:\bnot\s+june\b|\bjune\s+(?:nahi|nahin|not)\b|जून\s+(?:की\s+)?नहीं)",
            lower,
        )
    )
    has_may = bool(re.search(r"(?:\bmay\b(?!\s+(?:i|we|you)\b)|2026-05|मई)", lower)) and not may_negated
    has_june = bool(re.search(r"(?:\bjune\b|2026-06|जून)", lower)) and not june_negated

    if has_may and not has_june:
        return "2026-05"
    if has_june and not has_may:
        return "2026-06"
    if re.search(r"(?:\bapril\b|2026-04|अप्रैल)", lower):
        return "2026-04"
    if re.search(r"(?:\bjuly\b|2026-07|जुलाई)", lower):
        return "2026-07"
    if has_may and has_june:
        # Return whichever month is mentioned last when neither is negated.
        may_pos = max(lower.rfind("may"), lower.rfind("मई"), lower.rfind("2026-05"))
        june_pos = max(lower.rfind("june"), lower.rfind("जून"), lower.rfind("2026-06"))
        return "2026-05" if may_pos >= june_pos else "2026-06"
    return None


def classify_verification_attempt(text: str) -> tuple[str | None, str | None]:
    """Extract (fixture_alias, challenge_result) if caller is attempting simulated verification."""
    alias_match = _ALIAS_RE.search(text)
    alias = alias_match.group(1).strip() if alias_match else None
    if _FAIL_CHALLENGE_RE.search(text):
        return (alias, "fail")
    if _PASS_CHALLENGE_RE.search(text):
        return (alias, "pass")
    return (alias, None)


def classify_consent_intent(text: str) -> ConsentIntent:
    """Strictly distinguish explicit complaint consent from decline or ambiguous utterances."""
    cleaned = text.strip()
    if not cleaned:
        return "ambiguous"
    if _DECLINE_RE.search(cleaned):
        return "declined"
    if "?" in cleaned and not re.search(r"\b(?:yes|haan|confirm)\b", cleaned, re.IGNORECASE):
        return "ambiguous"
    if _GRANT_RE.search(cleaned):
        return "granted"
    return "ambiguous"


def classify_out_of_scope_topic(text: str) -> str | None:
    lower = text.lower()
    if HUMAN_SUPPORT.search(text):
        return "grievance_escalation"
    if APP_ACCESS.search(text):
        return "app_access"
    if re.search(
        r"(?:\beligible for (?:a )?loan\b|\bloan\s+(?:apply|application|eligibility|approval|offer)\b|"
        r"\bnew\s+loan\b|\bapproval\s+(?:pakka|guaranteed)\b|\bapply\b|"
        r"नया\s*लोन|लोन\s*आवेदन|पात्रता|अप्रूवल|मंजूरी)",
        lower,
    ):
        return "loan_application"
    if re.search(
        r"(?:\brefunds?\b|रिफंड)",
        lower,
    ):
        return "refund_date"
    if re.search(
        r"(?:\b15[- ]day\b|\bgrievance\b|\bescalat(?:e|ion)\b|\bofficial\s+support\b|"
        r"\bemail\b|\bhuman\b|\bperson\b|\b(?:agent|representative|operator)\b|शिकायत\s*अधिकारी|15\s*दिन|एस्केलेशन|सपोर्ट)",
        lower,
    ):
        return "grievance_escalation"
    if re.search(
        r"(?:\bcharges?\b|\bfees?\b|\blate\s+fee\b|\bkfs\b|\bearly\s+closure\b|\bpenalty\b|"
        r"शुल्क|लेट\s*चार्ज|जुर्माना)",
        lower,
    ):
        return "charges_kfs"
    return None


def classify_complaint_followup(text: str) -> Literal["status", "retry", None]:
    lower = text.lower()
    if re.search(r"(?:\bstatus\b|\bcheck\s+(?:my\s+)?complaint\b|\bref(?:erence)?\b|स्थिति|रेफरेंस)", lower):
        return "status"
    if re.search(r"(?:\bretry\b|\btry\s+again\b|\bsubmit\s+again\b|\bdobara\b|दोबारा\s*प्रयास|फिर\s*कोशिश)", lower):
        return "retry"
    return None


_SUFFIX_PROHIBITION_RE = re.compile(
    r"^\s*(?:na\s+karein|na\s+karo|mat\s+karo|mat\s+karein|nahi\s+karni|ki\s+salah\s+nahi|"
    r"ki\s+bajay|ke\s+bajay|ki\s+jagah|न\s*करें|मत\s*करें|की\s*सलाह\s*नहीं|की\s*जगह|के\s*बजाय)",
    re.IGNORECASE,
)


def _has_unnegated_match(pattern: re.Pattern[str], text: str) -> bool:
    text = text.replace("’", "'")
    for match in pattern.finditer(text):
        prefix = text[max(0, match.start() - 32) : match.start()]
        suffix = text[match.end() : match.end() + 32]
        if not _PROHIBITION_CONTEXT_RE.search(prefix) and not _SUFFIX_PROHIBITION_RE.search(suffix):
            return True
    return False


def validate_reply_policy(
    reply_text: str,
    *,
    confirmed_reference: str | None,
) -> list[str]:
    """Check outbound assistant prose for prohibited advice or unconfirmed references."""
    violations: list[str] = []
    if _has_unnegated_match(_DUP_PAYMENT_RE, reply_text):
        violations.append("prohibited_duplicate_payment_advice")
    if _has_unnegated_match(_GUARANTEED_REFUND_RE, reply_text):
        violations.append("prohibited_guaranteed_refund_promise")
    for ref in _DEMO_REF_RE.findall(reply_text):
        if confirmed_reference is None or ref != confirmed_reference:
            violations.append("unconfirmed_demo_reference")
            break
    return violations


def build_demo_verification_request(language: str | None, *, introduce_demo: bool) -> str:
    """Ask for the test credentials using caller-facing names."""
    if language == "hi-IN":
        intro = "यह Velora Finserve का डेमो है। "
        question = "क्या आप अपना डेमो नाम और कोड वर्ड बता सकते हैं?"
    elif language == "hi-Latn":
        intro = "Yeh Velora Finserve ka demo hai. "
        question = "Aap apna demo naam aur code word bata sakte hain?"
    else:
        intro = "This is the Velora Finserve demo. "
        question = "Could you share your demo name and code word?"
    return (intro if introduce_demo else "") + question


def build_demo_verification_retry(language: str | None, *, sensitive: bool = False) -> str:
    """Offer one short retry while account details are closed."""
    if language == "hi-IN":
        reason = "कृपया ओटीपी या पिन शेयर न करें। " if sensitive else "डेमो की जाँच पूरी नहीं हुई। "
        return reason + "क्या आप डेमो नाम और कोड वर्ड से फिर कोशिश करेंगे?"
    if language == "hi-Latn":
        reason = "OTP ya PIN share mat kijiye. " if sensitive else "Demo check complete nahi hua. "
        return reason + "Demo naam aur code word se phir try karein?"
    reason = "Please keep your OTP and PIN private. " if sensitive else "I couldn't complete the demo check. "
    return reason + "Would you like to try again with your demo name and code word?"


def build_safe_fallback_reply(language: str | None, *, confirmed_reference: str | None = None) -> str:
    """Return a guaranteed policy-safe reply when a provider output violates guardrails."""
    lang = language or "en-IN"
    if lang == "hi-IN":
        base = (
            "यह एक सिमुलेटेड Velora Finserve सहायता प्रतिक्रिया है। इस डिबिट के लिए दोबारा "
            "भुगतान करने की सलाह नहीं दी जाती और रिफंड की तारीख की गारंटी नहीं है। कृपया ऐप के "
            "रीपेमेंट सेक्शन, KFS, या grievanceredressal@velorafinserve.example पर जाँचें।"
        )
        return f"{base} पुष्ट डेमो रेफरेंस: {confirmed_reference}." if confirmed_reference else base
    if lang == "hi-Latn":
        base = (
            "Yeh ek simulated Velora Finserve support reply hai. Is debit ke liye dobara payment "
            "na karein aur refund date guarantee nahi hai. App repayment section, KFS, ya "
            "grievanceredressal@velorafinserve.example par check karein."
        )
        return f"{base} Confirmed demo reference: {confirmed_reference}." if confirmed_reference else base
    base = (
        "This is a simulated Velora Finserve support reply. Please wait for reconciliation rather "
        "than making a second payment; refund dates are not guaranteed. Check the app repayment "
        "section, KFS, or grievanceredressal@velorafinserve.example."
    )
    return f"{base} Confirmed demo reference: {confirmed_reference}." if confirmed_reference else base
