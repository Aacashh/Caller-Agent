"""Fast, turn-local language cues. Never use inferred tone to authorize an action."""
import re

_RULES = [
    ("frustrated", r"angry|furious|frustrated|frustrating|annoyed|fed up|ridiculous|unacceptable|useless|sue you|what the hell|bakwas|pareshan|gussa|बकवास|परेशान|गुस्सा|तंग आ"),
    ("worried", r"worried|scared|anxious|afraid|dar lag|chinta|चिंता|डर"),
    ("confused", r"confused|don['’]t understand|what does|what is happening|kya chal raha|samajh nahi|क्या चल रहा|समझ नहीं"),
    ("appreciative", r"thank you|thanks|shukriya|dhanyavaad|धन्यवाद|शुक्रिया"),
]
_CUES = [(label, re.compile(r"(?<!\w)(?:" + pattern + r")(?!\w)", re.I)) for label, pattern in _RULES]
APP_ACCESS = re.compile(
    r"\b(?:log[ -]?in|sign[ -]?in)\b|(?:\bapp\b|ऐप).{0,24}"
    r"(?:crash|won['’]?t open|not (?:open|work)|open nahi|nahi khul|नहीं खुल|खुल नहीं)", re.I
)
HUMAN_SUPPORT = re.compile(r"\b(?:human|supervisor|agent|representative|operator|insaan)\b|talk to a person|इंसान", re.I)
_INTENTS = [
    ("human support", HUMAN_SUPPORT.pattern),
    ("app access", APP_ACCESS.pattern),
    ("complaint", r"complain(?:t)?|grievance|shikayat|शिकायत"),
    ("loan application", r"\b(?:apply|application|eligibility|eligible|new loan)\b|नया\s*लोन|आवेदन|पात्रता"),
    ("fees", r"\b(?:fees?|charges?|kfs|penalty)\b|शुल्क|जुर्माना"),
    ("refund", r"\brefunds?\b|रिफंड"),
    ("payment dispute", r"debit(?:ed)?|payment missing|payment is missing|overdue|double payment|कट गई|कट गया|kat gayi"),
]
STYLE = {
    "frustrated": ("I’m sorry this has been frustrating.", "इस परेशानी के लिए माफ़ कीजिए।", "Acknowledge the inconvenience once, skip the greeting and give one concrete next step."),
    "worried": ("I understand your concern.", "आपकी चिंता समझ आती है।", "Acknowledge the concern and explain what can be checked without promising an outcome."),
    "confused": ("Let me explain simply.", "आसान शब्दों में समझते हैं।", "Use plain language, explain the relevant term and give just one step."),
    "appreciative": ("You’re welcome.", "आपका स्वागत है।", "Acknowledge briefly and avoid repeating the explanation."),
}


_INTENTS = [(label, re.compile(pattern, re.I)) for label, pattern in _INTENTS]


def signals(text):
    text = text or ""
    cues = re.sub(r"\b(?:not|never|isn['’]t)\s+(?:angry|worried|frustrated|confused)\b", "", text, flags=re.I)
    tone = next((label for label, pattern in _CUES if pattern.search(cues)), "neutral")
    intent = next((label for label, pattern in _INTENTS if pattern.search(text)), "other")
    return {"tone": tone, "intent": intent}


def guidance(text):
    cue = signals(text)
    style = STYLE.get(cue["tone"])
    if not style:
        return ""
    return ("\nCurrent turn only. Possible " + cue["tone"] + " wording. " + style[2]
            + " Use the caller's language. Never label their emotion or infer consent from tone.")


def adapt(text, language, reply):
    style = STYLE.get(signals(text)["tone"])
    if not style or not reply:
        return reply
    return style[int(language in {"hi-IN", "hi-Latn"})] + " " + reply
