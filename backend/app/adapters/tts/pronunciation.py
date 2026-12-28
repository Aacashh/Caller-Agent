"""Convert display text to spoken words only at the final synthesis boundary."""
import re
from datetime import date

from app.adapters.dialogue.emi_domain import detect_language, sanitize_sensitive_text

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")

_EN = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()
_HI = """शून्य एक दो तीन चार पाँच छह सात आठ नौ
दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस
बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस
तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस
चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास
पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ
साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर
सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उन्नासी
अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सतासी अट्ठासी नवासी
नब्बे इक्यानवे बानवे तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे""".split()
_MONTHS = ("January February March April May June July August September October November December".split(),
           "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split())
_UNITS = [(10000000, "crore", "करोड़"), (100000, "lakh", "लाख"),
          (1000, "thousand", "हज़ार"), (100, "hundred", "सौ")]
_TOKEN = re.compile(
    r"(?P<email>[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,})"
    r"|(?P<reference>DEMO-EMI-\d{6}-\d{3})"
    r"|(?P<date>\b\d{4}-\d{2}-\d{2}\b)"
    r"|(?P<year_month>\b20\d{2}-(?:0[1-9]|1[0-2])\b)"
    r"|(?P<currency>(?:₹|\bINR\b|\bRs\.?)\s*)?(?P<number>\d+(?:,\d{2,3})*(?:\.\d+)?)(?P<percent>\s*%)?",
    re.I,
)


def _words(n, hi):
    if n < 100:
        if hi:
            return _HI[n]
        if n < 20:
            return _EN[n]
        return _TENS[n // 10] + (" " + _EN[n % 10] if n % 10 else "")
    scale, en, hindi = next(row for row in _UNITS if n >= row[0])
    whole, tail = divmod(n, scale)
    return _words(whole, hi) + " " + (hindi if hi else en) + (" " + _words(tail, hi) if tail else "")


def speech_text(text: str, language: str | None = None) -> str:
    text = sanitize_sensitive_text(text)
    has_deva = bool(_DEVANAGARI_RE.search(text))
    hi = has_deva or ((language or "").lower() in {"hi", "hi-in"} and detect_language(text) != "en-IN")
    text = text.translate(str.maketrans("०१२३४५६७८९", "0123456789"))

    def digits(s):
        return " ".join(_words(int(ch), hi) for ch in s)

    def expand(match):
        if address := match["email"]:
            parts = {"grievanceredressal": "grievance redressal", "velorafinserve": "Velora Finserve",
                     ".": "dot", "@": "at", "-": "dash", "_": "underscore", "+": "plus"}
            if hi:
                parts.update(grievanceredressal="ग्रीवेंस रिड्रेसल", velorafinserve="वेलोरा फिनसर्व",
                             com="कॉम", **{".": "डॉट", "@": "ऐट", "-": "डैश", "_": "अंडरस्कोर", "+": "प्लस"})
            tokens = re.split(r"([@._+-]|\d+)", address.lower())
            return " ".join(digits(t) if t.isdecimal() else parts.get(t, t) for t in tokens if t)
        if ref := match["reference"]:
            _, _, month, seq = ref.split("-")
            return ("डेमो ई एम आई, " if hi else "demo E M I, ") + digits(month[:4]) + ", " + digits(month[4:]) + ", " + digits(seq)
        if iso := match["date"]:
            try:
                d = date.fromisoformat(iso)
            except ValueError:
                return iso
            return f"{_words(d.day, hi)} {_MONTHS[hi][d.month-1]} {_words(d.year, hi)}"
        if ym := match["year_month"]:
            year_s, month_s = ym.split("-")
            return f"{_MONTHS[hi][int(month_s)-1]} {_words(int(year_s), hi)}"
        whole, _, fraction = match["number"].replace(",", "").partition(".")
        if len(whole) > 9:
            return "[REDACTED]"
        number = _words(int(whole), hi) if len(whole) == 1 or not whole.startswith("0") else digits(whole)
        if match["currency"] and len(fraction) <= 2:
            paise = int(fraction.ljust(2, "0"))
            number += (" रुपया" if hi else " rupee") if int(whole) == 1 else (" रुपये" if hi else " rupees")
            if paise:
                number += (" और " if hi else " and ") + _words(paise, hi)
                number += (" पैसा" if hi else " paisa") if paise == 1 else (" पैसे" if hi else " paise")
            return number
        if fraction:
            number += (" दशमलव " if hi else " point ") + digits(fraction)
        if match["percent"]:
            number += " प्रतिशत" if hi else " percent"
        return number

    result = _TOKEN.sub(expand, text).replace("[REDACTED]", "गोपनीय" if hi else "redacted")
    if hi:
        result = re.sub(r"\bEMI\b", "ई एम आई", result)
        result = re.sub(r"\bKFS\b", "के एफ एस", result)
    # Kokoro and Piper Hindi G2P strip Devanagari dandas; periods preserve falling sentence prosody.
    return re.sub(r"\s*[।॥]+", ".", result)
