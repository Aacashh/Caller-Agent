"""Backchannel vs takeover classification and rendered-audio truncation for interruptions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from app.turntaking.endpointing import DEFAULT_BACKCHANNEL_MAX_MS, DEFAULT_TAKEOVER_MIN_MS

InterruptionDecision = Literal["backchannel_continue", "takeover_stop"]
TruncationCertainty = Literal["exact", "estimated", "uncertain"]

# Pure listening acknowledgments across EN, HI (Devanagari), and Hinglish.
BACKCHANNEL_PHRASES: frozenset[str] = frozenset(
    {
        "haan",
        "han",
        "ha",
        "haa",
        "haan ji",
        "hanji",
        "haanji",
        "hmm",
        "hm",
        "hmmm",
        "mm",
        "mmm",
        "mm-hmm",
        "mmhmm",
        "mhm",
        "uh-huh",
        "uhhuh",
        "okay",
        "ok",
        "okey",
        "okay ji",
        "ok ji",
        "achha",
        "accha",
        "acha",
        "achha ji",
        "accha ji",
        "ji",
        "ji haan",
        "right",
        "yes",
        "yeah",
        "yep",
        "yup",
        "sure",
        "theek",
        "thik",
        "theek hai",
        "thik hai",
        "got it",
        "samjha",
        "samjhi",
        "samajh gaya",
        "i see",
        "हाँ",
        "हां",
        "हाँ जी",
        "जी",
        "जी हाँ",
        "अच्छा",
        "अच्छा जी",
        "हम्म",
        "ठीक",
        "ठीक है",
        "समझा",
        "समझ गया",
    }
)

BACKCHANNEL_SINGLE_TOKENS: frozenset[str] = frozenset(
    {
        "haan",
        "han",
        "ha",
        "haa",
        "hmm",
        "hm",
        "hmmm",
        "mm",
        "mmm",
        "mm-hmm",
        "mmhmm",
        "mhm",
        "uh-huh",
        "uhhuh",
        "okay",
        "ok",
        "okey",
        "achha",
        "accha",
        "acha",
        "ji",
        "right",
        "yes",
        "yeah",
        "yep",
        "yup",
        "sure",
        "theek",
        "thik",
        "हाँ",
        "हां",
        "जी",
        "अच्छा",
        "हम्म",
        "ठीक",
    }
)

# Explicit interruption, stop, correction, or handoff cues that always trigger takeover.
TAKEOVER_SINGLE_TOKENS: frozenset[str] = frozenset(
    {
        # Stop / hold / correction cues (EN + Hinglish + HI)
        "nahi",
        "nahin",
        "no",
        "not",
        "never",
        "ruko",
        "ruk",
        "rukiye",
        "wait",
        "stop",
        "cancel",
        "actually",
        "galat",
        "wrong",
        "sorry",
        "listen",
        "suno",
        "suniye",
        "meant",
        "instead",
        "correction",
        "change",
        "different",
        # EMI months commonly used in mid-answer corrections
        "may",
        "june",
        "july",
        "april",
        "march",
        "august",
        "september",
        "october",
        "november",
        "december",
        "january",
        "february",
        # Escalation / human handoff requests
        "human",
        "person",
        "agent",
        "operator",
        "manager",
        "transfer",
        "escalate",
        # Devanagari
        "नहीं",
        "रुको",
        "रुकिए",
        "गलत",
        "सुनो",
        "सुनिए",
        "मई",
        "जून",
        "जुलाई",
        "अप्रैल",
        "मार्च",
        "इंसान",
        "एजेंट",
        "मैनेजर",
        "रुको।",
    }
)

TAKEOVER_MULTIWORD_PHRASES: tuple[str, ...] = (
    "hold on",
    "hang on",
    "excuse me",
    "one second",
    "one minute",
    "ek minute",
    "ek second",
    "ek baat",
    "sunno",
    "i meant",
    "not june",
    "not may",
    "may wali",
    "june nahi",
    "may nahi",
    "एक मिनट",
    "एक सेकंड",
    "जून नहीं",
    "मई की",
    "गलत महीना",
)


def _normalize_text(text: str | None) -> str:
    if not text:
        return ""
    lowered = text.lower().strip()
    lowered = re.sub(r"[.,!?;:\"'`()\[\]{}।…]+", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


@dataclass(frozen=True, slots=True)
class InterruptionClassification:
    decision: InterruptionDecision
    reason: str
    matched_cue: str | None
    speech_duration_ms: float
    transcript: str
    playback_active: bool
    playback_generation: int | None
    applied_threshold_ms: int
    unavailable_signals: tuple[str, ...] = ()
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "matched_cue": self.matched_cue,
            "speech_duration_ms": round(self.speech_duration_ms, 2),
            "transcript": self.transcript,
            "playback_active": self.playback_active,
            "playback_generation": self.playback_generation,
            "applied_threshold_ms": self.applied_threshold_ms,
            "unavailable_signals": list(self.unavailable_signals),
            "evidence": dict(self.evidence),
        }


def classify_interruption(
    *,
    text: str | None,
    speech_duration_ms: float,
    playback_active: bool,
    playback_generation: int | None = None,
    backchannel_max_ms: int = DEFAULT_BACKCHANNEL_MAX_MS,
    takeover_min_ms: int = DEFAULT_TAKEOVER_MIN_MS,
    base_unavailable_signals: tuple[str, ...] = (),
) -> InterruptionClassification:
    """Distinguish a brief listening acknowledgment (backchannel) from a real barge-in takeover."""
    duration = max(0.0, float(speech_duration_ms))
    normalized = _normalize_text(text)
    tokens = [t for t in normalized.split(" ") if t]
    unavailable: list[str] = list(base_unavailable_signals)
    if not normalized and "transcript" not in unavailable:
        unavailable.append("transcript")

    # Rule 1: Explicit takeover/correction/stop cue ALWAYS wins (even if preceded by "haan").
    for phrase in TAKEOVER_MULTIWORD_PHRASES:
        if phrase in normalized:
            return InterruptionClassification(
                decision="takeover_stop",
                reason="takeover_phrase_cue",
                matched_cue=phrase,
                speech_duration_ms=duration,
                transcript=(text or "").strip(),
                playback_active=playback_active,
                playback_generation=playback_generation,
                applied_threshold_ms=backchannel_max_ms,
                unavailable_signals=tuple(unavailable),
                evidence={
                    "rule": "takeover_overrides_backchannel",
                    "matched_cue": phrase,
                    "speech_duration_ms": round(duration, 2),
                    "backchannel_max_ms": backchannel_max_ms,
                    "playback_active": playback_active,
                    "playback_generation": playback_generation,
                },
            )

    for tok in tokens:
        if tok in TAKEOVER_SINGLE_TOKENS:
            return InterruptionClassification(
                decision="takeover_stop",
                reason="takeover_token_cue",
                matched_cue=tok,
                speech_duration_ms=duration,
                transcript=(text or "").strip(),
                playback_active=playback_active,
                playback_generation=playback_generation,
                applied_threshold_ms=backchannel_max_ms,
                unavailable_signals=tuple(unavailable),
                evidence={
                    "rule": "takeover_overrides_backchannel",
                    "matched_cue": tok,
                    "speech_duration_ms": round(duration, 2),
                    "backchannel_max_ms": backchannel_max_ms,
                    "playback_active": playback_active,
                    "playback_generation": playback_generation,
                },
            )

    is_pure_backchannel = bool(normalized) and (
        normalized in BACKCHANNEL_PHRASES
        or all(tok in BACKCHANNEL_SINGLE_TOKENS for tok in tokens)
    )

    # Rule 2: Pure backchannel within brief duration keeps playback active.
    if is_pure_backchannel and duration <= backchannel_max_ms:
        return InterruptionClassification(
            decision="backchannel_continue",
            reason="short_backchannel_acknowledgment",
            matched_cue=normalized,
            speech_duration_ms=duration,
            transcript=(text or "").strip(),
            playback_active=playback_active,
            playback_generation=playback_generation,
            applied_threshold_ms=backchannel_max_ms,
            unavailable_signals=tuple(unavailable),
            evidence={
                "rule": "pure_backchannel_under_max_duration",
                "matched_cue": normalized,
                "speech_duration_ms": round(duration, 2),
                "backchannel_max_ms": backchannel_max_ms,
                "playback_active": playback_active,
                "playback_generation": playback_generation,
            },
        )

    # Rule 3: Sustained speech beyond takeover_min_ms stops playback even without a keyword.
    if duration > takeover_min_ms:
        return InterruptionClassification(
            decision="takeover_stop",
            reason="sustained_barge_in_duration",
            matched_cue=f"duration>{takeover_min_ms}ms",
            speech_duration_ms=duration,
            transcript=(text or "").strip(),
            playback_active=playback_active,
            playback_generation=playback_generation,
            applied_threshold_ms=takeover_min_ms,
            unavailable_signals=tuple(unavailable),
            evidence={
                "rule": "duration_exceeds_takeover_min_ms",
                "speech_duration_ms": round(duration, 2),
                "takeover_min_ms": takeover_min_ms,
                "playback_active": playback_active,
                "playback_generation": playback_generation,
            },
        )

    # Rule 4: Non-backchannel substantive words during active playback trigger takeover.
    if normalized and not is_pure_backchannel:
        return InterruptionClassification(
            decision="takeover_stop",
            reason="substantive_utterance_during_playback",
            matched_cue=normalized,
            speech_duration_ms=duration,
            transcript=(text or "").strip(),
            playback_active=playback_active,
            playback_generation=playback_generation,
            applied_threshold_ms=backchannel_max_ms,
            unavailable_signals=tuple(unavailable),
            evidence={
                "rule": "non_backchannel_content",
                "speech_duration_ms": round(duration, 2),
                "backchannel_max_ms": backchannel_max_ms,
                "playback_active": playback_active,
                "playback_generation": playback_generation,
            },
        )

    # Rule 5: Very brief non-verbal/empty sound under backchannel_max_ms → avoid false stop.
    return InterruptionClassification(
        decision="backchannel_continue",
        reason="brief_untranscribed_sound_no_stop",
        matched_cue=None,
        speech_duration_ms=duration,
        transcript=(text or "").strip(),
        playback_active=playback_active,
        playback_generation=playback_generation,
        applied_threshold_ms=backchannel_max_ms,
        unavailable_signals=tuple(unavailable),
        evidence={
            "rule": "conservative_no_false_stop_without_transcript_or_duration",
            "speech_duration_ms": round(duration, 2),
            "backchannel_max_ms": backchannel_max_ms,
            "playback_active": playback_active,
            "playback_generation": playback_generation,
        },
    )


@dataclass(frozen=True, slots=True)
class TruncationResult:
    full_text: str
    heard_text: str
    unheard_tail: str
    rendered_sample_offset: int | None
    total_samples: int | None
    rendered_ratio: float | None
    truncation_certainty: TruncationCertainty
    clarification_needed: bool
    clarification_note: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "full_text": self.full_text,
            "heard_text": self.heard_text,
            "unheard_tail": self.unheard_tail,
            "rendered_sample_offset": self.rendered_sample_offset,
            "total_samples": self.total_samples,
            "rendered_ratio": round(self.rendered_ratio, 4) if self.rendered_ratio is not None else None,
            "truncation_certainty": self.truncation_certainty,
            "clarification_needed": self.clarification_needed,
            "clarification_note": self.clarification_note,
        }


def truncate_assistant_reply_to_rendered(
    reply_text: str,
    *,
    rendered_sample_offset: int | None,
    total_samples: int | None,
    alignment_available: bool = True,
) -> TruncationResult:
    """Trim an interrupted assistant reply to only the portion rendered to the caller.

    When exact alignment or rendered offset is unavailable, marks
    ``truncation_certainty="uncertain"``, sets ``clarification_needed=True``, and drops
    the unverified tail (keeping ``heard_text=""``) so subsequent turns never rely on
    unheard details or questions.
    """
    full = (reply_text or "").strip()
    if not full:
        return TruncationResult(
            full_text="",
            heard_text="",
            unheard_tail="",
            rendered_sample_offset=rendered_sample_offset,
            total_samples=total_samples,
            rendered_ratio=None,
            truncation_certainty="exact",
            clarification_needed=False,
            clarification_note=None,
        )

    if (
        not alignment_available
        or rendered_sample_offset is None
        or total_samples is None
        or total_samples <= 0
    ):
        return TruncationResult(
            full_text=full,
            heard_text="",
            unheard_tail=full,
            rendered_sample_offset=rendered_sample_offset,
            total_samples=total_samples,
            rendered_ratio=None,
            truncation_certainty="uncertain",
            clarification_needed=True,
            clarification_note=(
                "Rendered playback offset or text-to-audio alignment was unavailable; "
                "prior assistant reply tail excluded from history so the next turn clarifies "
                "rather than relying on unheard content."
            ),
        )

    clamped_offset = max(0, min(int(rendered_sample_offset), int(total_samples)))
    ratio = clamped_offset / float(total_samples)

    if clamped_offset == 0:
        return TruncationResult(
            full_text=full,
            heard_text="",
            unheard_tail=full,
            rendered_sample_offset=0,
            total_samples=int(total_samples),
            rendered_ratio=0.0,
            truncation_certainty="exact",
            clarification_needed=True,
            clarification_note="No samples were rendered before interruption; full reply removed from history.",
        )

    if ratio >= 0.999:
        return TruncationResult(
            full_text=full,
            heard_text=full,
            unheard_tail="",
            rendered_sample_offset=clamped_offset,
            total_samples=int(total_samples),
            rendered_ratio=1.0,
            truncation_certainty="exact",
            clarification_needed=False,
            clarification_note=None,
        )

    # Word-boundary proportional alignment so mid-word slices and unheard tail leaks never happen.
    words = full.split()
    total_chars = sum(len(w) for w in words) + max(0, len(words) - 1)
    char_budget = int(round(total_chars * ratio))

    heard_words: list[str] = []
    consumed = 0
    for idx, word in enumerate(words):
        added = len(word) + (1 if idx > 0 else 0)
        if consumed + added <= char_budget:
            heard_words.append(word)
            consumed += added
        else:
            break

    heard_text = " ".join(heard_words).strip()
    unheard_tail = " ".join(words[len(heard_words) :]).strip()

    return TruncationResult(
        full_text=full,
        heard_text=heard_text,
        unheard_tail=unheard_tail,
        rendered_sample_offset=clamped_offset,
        total_samples=int(total_samples),
        rendered_ratio=ratio,
        truncation_certainty="estimated",
        clarification_needed=bool(unheard_tail),
        clarification_note=(
            "Truncated by proportional word-boundary alignment against rendered_sample_offset; "
            "unheard tail excluded from dialogue history."
            if unheard_tail
            else None
        ),
    )
