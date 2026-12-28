"""Configurable pause/endpointing controller and transcript completeness assessment."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.adapters.stt.audio_convert import Pcm16MonoResampler
from app.turntaking.smart_turn import LocalSmartTurnPredictor
from app.turntaking.vad import SileroOrEnergyVAD, VADFrameResult

TurnMode = Literal["manual_test", "shared_vad", "provider_native"]
CompletenessStatus = Literal["complete", "incomplete", "empty"]
EndpointDecision = Literal["wait", "commit_turn", "idle"]

DEFAULT_COMPLETE_SILENCE_MS = 450
DEFAULT_UNFINISHED_SILENCE_MS = 1200
DEFAULT_BACKCHANNEL_MAX_MS = 650
DEFAULT_TAKEOVER_MIN_MS = 650

# Trailing conjunctions, prepositions, auxiliaries, fillers, and postpositions indicating an unfinished thought.
_TRAILING_INCOMPLETE_TOKENS: frozenset[str] = frozenset(
    {
        # English
        "and",
        "but",
        "or",
        "so",
        "because",
        "since",
        "though",
        "although",
        "unless",
        "until",
        "actually",
        "well",
        "uh",
        "um",
        "umm",
        "uhh",
        "er",
        "erm",
        "ah",
        "ahh",
        "a",
        "an",
        "my",
        "your",
        "our",
        "their",
        "this",
        "these",
        "those",
        "the",
        "i",
        "we",
        "you",
        "they",
        "he",
        "she",
        "it",
        "for",
        "of",
        "to",
        "in",
        "on",
        "into",
        "onto",
        "over",
        "under",
        "through",
        "between",
        "after",
        "before",
        "during",
        "without",
        "about",
        "with",
        "from",
        "that",
        "which",
        "who",
        "whose",
        "where",
        "if",
        "when",
        "while",
        "then",
        "than",
        "like",
        "maybe",
        "just",
        "still",
        "also",
        "meant",
        "not",
        "is",
        "was",
        "are",
        "were",
        "have",
        "has",
        "had",
        "will",
        "would",
        "can",
        "could",
        "should",
        "do",
        "does",
        "did",
        "be",
        "been",
        "being",
        "let",
        "going",
        "trying",
        "saying",
        "asking",
        "checking",
        "looking",
        "talking",
        "calling",
        "telling",
        # Hinglish (Latin)
        "aur",
        "lekin",
        "magar",
        "par",
        "ya",
        "kyunki",
        "toh",
        "matlab",
        "mera",
        "meri",
        "mere",
        "ka",
        "ki",
        "ke",
        "ko",
        "se",
        "mein",
        "me",
        "nahi",
        "nahin",
        "wala",
        "wali",
        "wo",
        "woh",
        "yeh",
        "ye",
        "kuch",
        "abhi",
        "jo",
        "jab",
        "agar",
        "phir",
        "fir",
        "bas",
        "sirf",
        "jaise",
        "dekho",
        "suno",
        # Hindi (Devanagari)
        "और",
        "लेकिन",
        "मगर",
        "पर",
        "या",
        "क्योंकि",
        "तो",
        "मतलब",
        "मेरा",
        "मेरी",
        "मेरे",
        "का",
        "की",
        "के",
        "को",
        "से",
        "में",
        "नहीं",
        "वाला",
        "वाली",
        "अभी",
        "कुछ",
        "कि",
        "जो",
        "जब",
        "अगर",
        "फिर",
        "जैसे",
    }
)

# Leading subordinating / setup openers that typically require a resolving main clause.
_LEADING_SUBORDINATE_OPENER_RE = re.compile(
    r"^(?:"
    r"while|when|if|because|since|although|though|before|after|unless|until|"
    r"first\s+of\s+all|the\s+thing\s+is|what\s+happened\s+(?:is|was)|so\s+basically|"
    r"jab|agar|kyunki|baat\s+yeh\s+hai|जब|अगर|क्योंकि"
    r")\b",
    re.IGNORECASE,
)

_CLAUSE_RESOLUTION_CONJ_RE = re.compile(
    r"\b(?:but|so|then|still|however|toh|lekin|par|phir|fir)\b",
    re.IGNORECASE,
)

# Short incomplete noun phrases with no predicate, verb, question, or completion marker.
_INCOMPLETE_PHRASE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:mera|meri|mere|my)\s+(?:emi|payment|installment|instalment|may|june|july|april|account|loan)$", re.IGNORECASE),
    re.compile(r"^(?:मेरा|मेरी|मेरे)\s+(?:ईएमआई|किस्त|पेमेंट|मई|जून|अकाउंट|लोन)$"),
    re.compile(r"^(?:may|june|july|april|मई|जून)\s+(?:ka|ki|ke|का|की|के)$", re.IGNORECASE),
    re.compile(r"^(?:about|regarding|for)\s+(?:my|mera|meri|may|june|emi)$", re.IGNORECASE),
    re.compile(r"^(?:i|main|मैं)\s+(?:want|wanted|need|am|was|chahta|chahti|ne)\b.{0,12}$", re.IGNORECASE),
)

_COMPLETE_SHORT_UTTERANCES: frozenset[str] = frozenset(
    {
        "yes",
        "no",
        "yeah",
        "yep",
        "yup",
        "nope",
        "ok",
        "okay",
        "sure",
        "haan",
        "han",
        "ha",
        "nahi",
        "nahin",
        "theek",
        "thik",
        "achha",
        "accha",
        "ji",
        "stop",
        "wait",
        "ruko",
        "thanks",
        "thank you",
        "bye",
        "hello",
        "hi",
        "हाँ",
        "हां",
        "नहीं",
        "जी",
        "ठीक",
        "अच्छा",
        "रुको",
        "नमस्ते",
    }
)

_PREDICATE_HINT_TOKENS: frozenset[str] = frozenset(
    {
        # English verbs / completion cues
        "is",
        "was",
        "are",
        "were",
        "has",
        "have",
        "had",
        "debited",
        "deducted",
        "posted",
        "paid",
        "overdue",
        "pending",
        "failed",
        "missing",
        "check",
        "verify",
        "help",
        "please",
        "status",
        "balance",
        "statement",
        "complaint",
        "dispute",
        "transfer",
        "human",
        "person",
        "agent",
        "operator",
        "apply",
        "charges",
        "what",
        "where",
        "when",
        "why",
        "how",
        "can",
        "could",
        "would",
        "done",
        "cut",
        "charged",
        "confirmed",
        "reflected",
        "updated",
        "shown",
        "showing",
        "meant",
        "need",
        "want",
        "tell",
        "show",
        # Hinglish / Hindi verbs & sentence endings
        "hai",
        "hain",
        "tha",
        "thi",
        "the",
        "hua",
        "hui",
        "huya",
        "gaya",
        "gayi",
        "karo",
        "kijiye",
        "batao",
        "bataiye",
        "chahiye",
        "dikha",
        "kat",
        "kata",
        "kati",
        "bhejo",
        "kya",
        "kaise",
        "kahan",
        "kab",
        "kitna",
        "kyun",
        "है",
        "हैं",
        "था",
        "थी",
        "थे",
        "हुआ",
        "हुई",
        "गया",
        "गई",
        "करो",
        "कीजिए",
        "बताओ",
        "बताइए",
        "चाहिए",
        "कट",
        "क्या",
        "कैसे",
        "कहाँ",
        "कब",
        "कितना",
    }
)


class TurnTakingSettings(BaseModel):
    """Configurable turn-taking and endpointing thresholds persisted with each session run."""

    model_config = ConfigDict(frozen=True)

    turn_mode: TurnMode = "manual_test"
    complete_silence_ms: int = Field(default=DEFAULT_COMPLETE_SILENCE_MS, ge=100, le=5000)
    unfinished_silence_ms: int = Field(default=DEFAULT_UNFINISHED_SILENCE_MS, ge=100, le=8000)
    backchannel_max_ms: int = Field(default=DEFAULT_BACKCHANNEL_MAX_MS, ge=100, le=2500)
    takeover_min_ms: int = Field(default=DEFAULT_TAKEOVER_MIN_MS, ge=100, le=2500)

    def to_payload(self, *, vad: SileroOrEnergyVAD | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "turn_mode": self.turn_mode,
            "complete_silence_ms": self.complete_silence_ms,
            "unfinished_silence_ms": self.unfinished_silence_ms,
            "backchannel_max_ms": self.backchannel_max_ms,
            "takeover_min_ms": self.takeover_min_ms,
        }
        if vad is not None:
            payload["signal_source"] = vad.signal_source
            payload["silero_available"] = vad.silero_available
            payload["unavailable_signals"] = list(vad.unavailable_signals)
            payload["vad_detail"] = vad.detail
        return payload


@dataclass(frozen=True, slots=True)
class CompletenessAssessment:
    status: CompletenessStatus
    is_complete: bool
    reason: str
    matched_cue: str | None
    applied_threshold_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "is_complete": self.is_complete,
            "reason": self.reason,
            "matched_cue": self.matched_cue,
            "applied_threshold_ms": self.applied_threshold_ms,
        }


def _strip_terminal_punct(token: str) -> str:
    return token.strip(" \t\r\n.,!?;:\"'`()[]{}।…-")


def assess_transcript_completeness(
    text: str | None,
    *,
    complete_silence_ms: int = DEFAULT_COMPLETE_SILENCE_MS,
    unfinished_silence_ms: int = DEFAULT_UNFINISHED_SILENCE_MS,
) -> CompletenessAssessment:
    """Heuristically classify EN/HI/HX utterances as complete or unfinished for pause endpointing."""
    cleaned = (text or "").strip()
    if not cleaned:
        return CompletenessAssessment(
            status="empty",
            is_complete=False,
            reason="no_transcript_available",
            matched_cue=None,
            applied_threshold_ms=unfinished_silence_ms,
        )

    # Explicit trailing ellipsis / pause marker always denotes an unfinished thought.
    if cleaned.endswith("...") or cleaned.endswith("…") or cleaned.endswith(".."):
        return CompletenessAssessment(
            status="incomplete",
            is_complete=False,
            reason="trailing_ellipsis",
            matched_cue="...",
            applied_threshold_ms=unfinished_silence_ms,
        )

    if cleaned.endswith((",", "-", "—", "–", ":", ";")):
        return CompletenessAssessment(
            status="incomplete",
            is_complete=False,
            reason="trailing_continuation_punctuation",
            matched_cue=cleaned[-1],
            applied_threshold_ms=unfinished_silence_ms,
        )

    lowered = cleaned.lower()
    normalized_phrase = _strip_terminal_punct(lowered)

    if normalized_phrase in _COMPLETE_SHORT_UTTERANCES:
        return CompletenessAssessment(
            status="complete",
            is_complete=True,
            reason="complete_short_utterance",
            matched_cue=normalized_phrase,
            applied_threshold_ms=complete_silence_ms,
        )

    # Short incomplete noun phrases like "Mera EMI", "मेरा ईएमआई", "My May"
    for pattern in _INCOMPLETE_PHRASE_PATTERNS:
        if pattern.match(normalized_phrase):
            return CompletenessAssessment(
                status="incomplete",
                is_complete=False,
                reason="incomplete_noun_phrase",
                matched_cue=normalized_phrase,
                applied_threshold_ms=unfinished_silence_ms,
            )

    raw_tokens = [t for t in re.split(r"\s+", cleaned) if t]
    tokens = [_strip_terminal_punct(t).lower() for t in raw_tokens if _strip_terminal_punct(t)]
    if not tokens:
        return CompletenessAssessment(
            status="empty",
            is_complete=False,
            reason="punctuation_only",
            matched_cue=cleaned,
            applied_threshold_ms=unfinished_silence_ms,
        )

    last_tok = tokens[-1]
    if last_tok in _TRAILING_INCOMPLETE_TOKENS:
        return CompletenessAssessment(
            status="incomplete",
            is_complete=False,
            reason="trailing_incomplete_token",
            matched_cue=last_tok,
            applied_threshold_ms=unfinished_silence_ms,
        )

    if cleaned.endswith(("?", "!", "।")):
        return CompletenessAssessment(
            status="complete",
            is_complete=True,
            reason="terminal_sentence_punctuation",
            matched_cue=cleaned[-1],
            applied_threshold_ms=complete_silence_ms,
        )

    # Leading subordinate/setup clause ("While I'm finishing my sentence", "Because my money was deducted",
    # "Jab maine app check kiya", "First of all my EMI") stays open unless a resolving main clause follows.
    opener_match = _LEADING_SUBORDINATE_OPENER_RE.match(cleaned)
    if opener_match is not None:
        has_resolved_clause = False
        if len(tokens) >= 12:
            has_resolved_clause = True
        elif "," in cleaned:
            after_comma = cleaned.split(",", 1)[1].strip()
            after_tokens = [_strip_terminal_punct(t) for t in re.split(r"\s+", after_comma) if _strip_terminal_punct(t)]
            if len(after_tokens) >= 4:
                has_resolved_clause = True
        else:
            conj_match = _CLAUSE_RESOLUTION_CONJ_RE.search(cleaned[opener_match.end() :])
            if conj_match is not None:
                tail = cleaned[opener_match.end() + conj_match.end() :].strip()
                tail_tokens = [_strip_terminal_punct(t) for t in re.split(r"\s+", tail) if _strip_terminal_punct(t)]
                if len(tail_tokens) >= 3:
                    has_resolved_clause = True
        if not has_resolved_clause:
            return CompletenessAssessment(
                status="incomplete",
                is_complete=False,
                reason="open_subordinate_clause",
                matched_cue=opener_match.group(0).lower(),
                applied_threshold_ms=unfinished_silence_ms,
            )

    if any(tok in _PREDICATE_HINT_TOKENS for tok in tokens):
        return CompletenessAssessment(
            status="complete",
            is_complete=True,
            reason="predicate_or_question_present",
            matched_cue=next(tok for tok in tokens if tok in _PREDICATE_HINT_TOKENS),
            applied_threshold_ms=complete_silence_ms,
        )

    # Whisper frequently adds a trailing period to short mid-sentence partials;
    # require >= 5 tokens without a predicate hint before treating a bare period as complete.
    if cleaned.endswith(".") and len(tokens) >= 5:
        return CompletenessAssessment(
            status="complete",
            is_complete=True,
            reason="terminal_period",
            matched_cue=".",
            applied_threshold_ms=complete_silence_ms,
        )

    # Short fragments (<= 4 words) without predicate/yes-no/terminal punctuation stay open.
    if len(tokens) <= 4:
        return CompletenessAssessment(
            status="incomplete",
            is_complete=False,
            reason="short_fragment_without_predicate" if len(tokens) <= 2 else "short_clause_without_predicate",
            matched_cue=" ".join(tokens),
            applied_threshold_ms=unfinished_silence_ms,
        )

    return CompletenessAssessment(
        status="complete",
        is_complete=True,
        reason="multi_word_clause_complete",
        matched_cue=last_tok,
        applied_threshold_ms=complete_silence_ms,
    )


@dataclass(frozen=True, slots=True)
class TurnTakingDecision:
    decision: EndpointDecision
    reason: str
    onset_ms: float | None
    evaluated_at_ms: float
    silence_elapsed_ms: float
    speech_duration_ms: float
    applied_threshold_ms: int
    pause_resets: int
    transcript: str
    completeness: CompletenessAssessment
    signal_source: str
    unavailable_signals: tuple[str, ...]
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_payload(self, *, playback_stop_ms: float | None = None) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "reason": self.reason,
            "onset_ms": self.onset_ms,
            "evaluated_at_ms": round(self.evaluated_at_ms, 3),
            "silence_elapsed_ms": round(self.silence_elapsed_ms, 3),
            "speech_duration_ms": round(self.speech_duration_ms, 3),
            "applied_threshold_ms": self.applied_threshold_ms,
            "pause_resets": self.pause_resets,
            "transcript": self.transcript,
            "completeness": self.completeness.to_dict(),
            "playback_stop_ms": playback_stop_ms,
            "signal_source": self.signal_source,
            "unavailable_signals": list(self.unavailable_signals),
            "evidence": dict(self.evidence),
        }


class SharedVADController:
    """Tracks utterance speech/silence boundaries using ManualClock or SystemClock timestamps."""

    def __init__(
        self,
        *,
        settings: TurnTakingSettings | None = None,
        vad: SileroOrEnergyVAD | None = None,
        smart_turn: LocalSmartTurnPredictor | None = None,
        partials_expected: bool = True,
    ) -> None:
        self._settings = settings or TurnTakingSettings(turn_mode="shared_vad")
        self._vad = vad or SileroOrEnergyVAD()
        self._smart_turn = smart_turn
        self._partials_expected = bool(partials_expected)
        self._smart_turn_resampler: Pcm16MonoResampler | None = None
        self._smart_turn_resampler_rate: int | None = None
        self._effective_config_updated_ms: float = 0.0
        self.reset_utterance()

    @property
    def settings(self) -> TurnTakingSettings:
        return self._settings

    @property
    def vad(self) -> SileroOrEnergyVAD:
        return self._vad

    @property
    def active_utterance(self) -> bool:
        return self._utterance_active

    @property
    def pause_resets(self) -> int:
        return self._pause_resets

    @property
    def accumulated_transcript(self) -> str:
        return self._accumulated_transcript

    def update_settings(
        self,
        *,
        complete_silence_ms: int | None = None,
        unfinished_silence_ms: int | None = None,
        backchannel_max_ms: int | None = None,
        takeover_min_ms: int | None = None,
        effective_ms: float = 0.0,
    ) -> TurnTakingSettings:
        self._settings = TurnTakingSettings(
            turn_mode=self._settings.turn_mode,
            complete_silence_ms=(
                self._settings.complete_silence_ms
                if complete_silence_ms is None
                else complete_silence_ms
            ),
            unfinished_silence_ms=(
                self._settings.unfinished_silence_ms
                if unfinished_silence_ms is None
                else unfinished_silence_ms
            ),
            backchannel_max_ms=(
                self._settings.backchannel_max_ms
                if backchannel_max_ms is None
                else backchannel_max_ms
            ),
            takeover_min_ms=(
                self._settings.takeover_min_ms if takeover_min_ms is None else takeover_min_ms
            ),
        )
        self._effective_config_updated_ms = round(float(effective_ms), 3)
        return self._settings

    def reset_utterance(self) -> None:
        self._utterance_active = False
        self._in_speech = False
        self._onset_ms: float | None = None
        self._last_speech_ms: float | None = None
        self._silence_started_ms: float | None = None
        self._speech_duration_ms: float = 0.0
        self._pause_resets: int = 0
        self._accumulated_transcript: str = ""
        self._committed = False
        self._turn_pcm_16k = bytearray()
        self._smart_turn_checked = False
        self._smart_turn_prob: float | None = None
        self._vad.reset()

    def _merge_transcript(self, transcript: str | None) -> None:
        if transcript is None:
            return
        incoming = transcript.strip()
        if not incoming:
            return
        if not self._accumulated_transcript:
            self._accumulated_transcript = incoming
            return
        prev = self._accumulated_transcript
        # Replace if incoming is a fuller prefix refinement (streaming partial update).
        prev_stripped = prev.rstrip(".… ")
        if incoming.lower().startswith(prev_stripped.lower()) and len(incoming) >= len(prev_stripped):
            self._accumulated_transcript = incoming
            return
        # If exact duplicate, ignore.
        if incoming.lower() == prev.lower():
            return
        # Otherwise stitch continuation cleanly, stripping trailing ellipsis from the paused prefix.
        base = prev.rstrip(".… ").strip()
        self._accumulated_transcript = f"{base} {incoming}".strip()

    def _append_smart_turn_pcm(self, pcm_s16le: bytes, sample_rate_hz: int | None) -> None:
        if self._smart_turn is None or not self._smart_turn.available or not pcm_s16le:
            return
        sr = sample_rate_hz or self._vad.sample_rate_hz or 16_000
        raw = pcm_s16le
        if sr != 16_000 and sr > 0:
            if self._smart_turn_resampler is None or self._smart_turn_resampler_rate != sr:
                self._smart_turn_resampler = Pcm16MonoResampler(sr, 16_000)
                self._smart_turn_resampler_rate = sr
            raw = self._smart_turn_resampler.convert(pcm_s16le)
        self._turn_pcm_16k.extend(raw)
        max_bytes = 8 * 16_000 * 2  # Cap rolling buffer to 8 seconds @ 16 kHz PCM16.
        if len(self._turn_pcm_16k) > max_bytes:
            del self._turn_pcm_16k[:-max_bytes]

    def evaluate(
        self,
        *,
        now_ms: float,
        pcm_s16le: bytes | None = None,
        vad_result: VADFrameResult | None = None,
        replace_transcript: bool = False,
        is_speech: bool | None = None,
        transcript: str | None = None,
        frame_duration_ms: float = 0.0,
        sample_rate_hz: int | None = None,
    ) -> TurnTakingDecision:
        """Advance the pause/endpointing state machine for one frame or explicit speech marker."""
        if vad_result is not None:
            effective_speech = vad_result.is_speech if is_speech is None else is_speech
            effective_frame_ms = frame_duration_ms or vad_result.duration_ms
            signal_source = vad_result.signal_source
            unavailable = list(vad_result.unavailable_signals)
            if pcm_s16le is not None:
                self._append_smart_turn_pcm(pcm_s16le, sample_rate_hz)
        elif pcm_s16le is not None:
            vad_result = self._vad.process_frame(pcm_s16le, sample_rate_hz=sample_rate_hz)
            effective_speech = vad_result.is_speech if is_speech is None else is_speech
            effective_frame_ms = frame_duration_ms or vad_result.duration_ms
            signal_source = vad_result.signal_source
            unavailable = list(vad_result.unavailable_signals)
            self._append_smart_turn_pcm(pcm_s16le, sample_rate_hz)
        else:
            effective_speech = bool(is_speech)
            effective_frame_ms = max(0.0, float(frame_duration_ms))
            signal_source = self._vad.signal_source
            unavailable = list(self._vad.unavailable_signals)
            if transcript is None and not self._accumulated_transcript:
                if "transcript" not in unavailable:
                    unavailable.append("transcript")

        if transcript is not None:
            if replace_transcript:
                self._accumulated_transcript = ""
            self._merge_transcript(transcript)

        completeness = assess_transcript_completeness(
            self._accumulated_transcript,
            complete_silence_ms=self._settings.complete_silence_ms,
            unfinished_silence_ms=self._settings.unfinished_silence_ms,
        )
        applied_threshold = completeness.applied_threshold_ms
        if completeness.status == "empty":
            if not self._partials_expected:
                applied_threshold = self._settings.complete_silence_ms
            elif self._speech_duration_ms >= 250.0:
                applied_threshold = min(
                    self._settings.unfinished_silence_ms,
                    self._settings.complete_silence_ms + 300,
                )

        if effective_speech:
            timer_reset = False
            if self._committed:
                # Start a fresh utterance once the previous turn was already committed.
                self.reset_utterance()
                if transcript is not None:
                    self._merge_transcript(transcript)
                    completeness = assess_transcript_completeness(
                        self._accumulated_transcript,
                        complete_silence_ms=self._settings.complete_silence_ms,
                        unfinished_silence_ms=self._settings.unfinished_silence_ms,
                    )
                    applied_threshold = completeness.applied_threshold_ms
            if not self._utterance_active:
                self._utterance_active = True
                self._onset_ms = round(now_ms, 3)
            elif self._silence_started_ms is not None:
                # Speech resumed before threshold elapsed — reset silence timer cleanly.
                self._silence_started_ms = None
                self._pause_resets += 1
                self._smart_turn_checked = False
                self._smart_turn_prob = None
                timer_reset = True

            self._in_speech = True
            self._last_speech_ms = round(now_ms, 3)
            self._speech_duration_ms += effective_frame_ms

            evidence = {
                "vad_is_speech": True,
                "vad": vad_result.to_evidence() if vad_result else None,
                "timer_reset": timer_reset,
                "transcript_completeness": completeness.status,
                "matched_cue": completeness.matched_cue,
                "config_effective_ms": self._effective_config_updated_ms,
            }
            return TurnTakingDecision(
                decision="wait",
                reason="speech_resumed_timer_reset" if timer_reset else "speech_active",
                onset_ms=self._onset_ms,
                evaluated_at_ms=now_ms,
                silence_elapsed_ms=0.0,
                speech_duration_ms=self._speech_duration_ms,
                applied_threshold_ms=applied_threshold,
                pause_resets=self._pause_resets,
                transcript=self._accumulated_transcript,
                completeness=completeness,
                signal_source=signal_source,
                unavailable_signals=tuple(unavailable),
                evidence=evidence,
            )

        # Silence frame.
        if not self._utterance_active or self._committed:
            return TurnTakingDecision(
                decision="idle",
                reason="already_committed" if self._committed else "no_active_speech",
                onset_ms=self._onset_ms,
                evaluated_at_ms=now_ms,
                silence_elapsed_ms=0.0,
                speech_duration_ms=self._speech_duration_ms,
                applied_threshold_ms=applied_threshold,
                pause_resets=self._pause_resets,
                transcript=self._accumulated_transcript,
                completeness=completeness,
                signal_source=signal_source,
                unavailable_signals=tuple(unavailable),
                evidence={
                    "vad_is_speech": False,
                    "vad": vad_result.to_evidence() if vad_result else None,
                    "transcript_completeness": completeness.status,
                },
            )

        if self._silence_started_ms is None:
            self._silence_started_ms = round(now_ms, 3)
        self._in_speech = False
        silence_elapsed_ms = max(0.0, round(now_ms - self._silence_started_ms, 3))

        # Optional local Smart Turn v3 audio-native EOT gate when staged on disk.
        smart_turn_incomplete = False
        if (
            self._smart_turn is not None
            and self._smart_turn.available
            and completeness.is_complete
            and silence_elapsed_ms >= self._settings.complete_silence_ms
            and silence_elapsed_ms < self._settings.unfinished_silence_ms
        ):
            if not self._smart_turn_checked:
                self._smart_turn_checked = True
                self._smart_turn_prob = self._smart_turn.predict_complete_probability(
                    bytes(self._turn_pcm_16k)
                )
            if self._smart_turn_prob is not None and self._smart_turn_prob < 0.5:
                applied_threshold = self._settings.unfinished_silence_ms
                smart_turn_incomplete = True

        if silence_elapsed_ms >= applied_threshold:
            self._committed = True
            return TurnTakingDecision(
                decision="commit_turn",
                reason="silence_threshold_reached",
                onset_ms=self._onset_ms,
                evaluated_at_ms=now_ms,
                silence_elapsed_ms=silence_elapsed_ms,
                speech_duration_ms=self._speech_duration_ms,
                applied_threshold_ms=applied_threshold,
                pause_resets=self._pause_resets,
                transcript=self._accumulated_transcript,
                completeness=completeness,
                signal_source=signal_source,
                unavailable_signals=tuple(unavailable),
                evidence={
                    "vad_is_speech": False,
                    "vad": vad_result.to_evidence() if vad_result else None,
                    "transcript_completeness": completeness.status,
                    "matched_cue": completeness.matched_cue,
                    "smart_turn_probability": self._smart_turn_prob,
                    "rule": f"silence_elapsed_ms({silence_elapsed_ms}) >= threshold_ms({applied_threshold})",
                    "config_effective_ms": self._effective_config_updated_ms,
                },
            )

        return TurnTakingDecision(
            decision="wait",
            reason=(
                "smart_turn_incomplete"
                if smart_turn_incomplete
                else (
                    "awaiting_unfinished_phrase_completion"
                    if not completeness.is_complete
                    else "awaiting_complete_silence_threshold"
                )
            ),
            onset_ms=self._onset_ms,
            evaluated_at_ms=now_ms,
            silence_elapsed_ms=silence_elapsed_ms,
            speech_duration_ms=self._speech_duration_ms,
            applied_threshold_ms=applied_threshold,
            pause_resets=self._pause_resets,
            transcript=self._accumulated_transcript,
            completeness=completeness,
            signal_source=signal_source,
            unavailable_signals=tuple(unavailable),
            evidence={
                "vad_is_speech": False,
                "vad": vad_result.to_evidence() if vad_result else None,
                "transcript_completeness": completeness.status,
                "matched_cue": completeness.matched_cue,
                "smart_turn_probability": self._smart_turn_prob,
                "rule": f"silence_elapsed_ms({silence_elapsed_ms}) < threshold_ms({applied_threshold})",
                "config_effective_ms": self._effective_config_updated_ms,
            },
        )
