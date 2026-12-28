import pytest
from app.adapters.tts.pronunciation import speech_text


@pytest.mark.parametrize(("display", "spoken"), [
    ("Email grievanceredressal@velorafinserve.example.", "Email grievance redressal at Velora Finserve dot example."),
    ("support.team+02@example.co.in", "support dot team plus zero two at example dot co dot in"),
    ("₹4,500.50", "four thousand five hundred rupees and fifty paise"),
    ("INR 1,25,000", "one lakh twenty five thousand rupees"),
    ("Rs. 1.01", "one rupee and one paisa"),
    ("15 days at 12.5%", "fifteen days at twelve point five percent"),
    ("2026-05-18", "eighteen May two thousand twenty six"),
    ("DEMO-EMI-202605-001", "demo E M I, two zero two six, zero five, zero zero one"),
    ("₹४,५०० और 15 दिन", "चार हज़ार पाँच सौ रुपये और पंद्रह दिन"),
    ("OTP 456789", "OTP redacted"),
    ("1234567890", "redacted"),
    ("नमस्ते। आपकी 2026-05 की EMI और KFS देखिए।", "नमस्ते. आपकी मई दो हज़ार छब्बीस की ई एम आई और के एफ एस देखिए."),
    ("Your 2026-05 EMI is pending.", "Your May two thousand twenty six EMI is pending."),
])
def test_speech_text(display, spoken):
    assert speech_text(display) == spoken


def test_speech_text_english_reply_ignores_stale_hindi_hint():
    assert speech_text("Your debit of ₹4,500 on 2026-05-18 is pending.", "hi-IN") == (
        "Your debit of four thousand five hundred rupees on eighteen May two thousand twenty six is pending."
    )
