"""Speech benchmark instrumentation separating interruption delay from ordinary latency.

Tracks the ACCEPTANCE.md goals:
  - Interruption gate: p95 onset_to_stop_ms <= 300 ms (nearest rank, 57th of 60 per default)
  - Acknowledgment gate: false_stop_rate <= 5% (at most 3 of 60 per default)
  - Full benchmark: 360 trials across IN / LOC / LIVE (60 interruptions + 60 acks per default)

A small sprint sample ALWAYS reports ``sample_qualifies_full_benchmark: false``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from app.turntaking.vad import SIGNAL_SOURCE_FALLBACK, UNAVAILABLE_SILERO_ONNX

TrialLabel = Literal["interruption", "acknowledgment"]
TrialLanguage = Literal["EN", "HI", "HX"]

GOAL_INTERRUPTION_P95_MS = 300.0
GOAL_FALSE_STOP_RATE = 0.05
FULL_BENCHMARK_TOTAL_TRIALS = 360
FULL_BENCHMARK_INTERRUPTIONS_PER_DEFAULT = 60
FULL_BENCHMARK_ACKNOWLEDGMENTS_PER_DEFAULT = 60


def nearest_rank_percentile(values: list[float], percentile: float) -> float | None:
    """Compute nearest-rank percentile (matches ACCEPTANCE.md: 57th of 60 for p95)."""
    if not values:
        return None
    sorted_vals = sorted(float(v) for v in values)
    rank = max(1, min(len(sorted_vals), math.ceil((percentile / 100.0) * len(sorted_vals))))
    return round(sorted_vals[rank - 1], 3)


@dataclass(frozen=True, slots=True)
class InterruptionTrialRecord:
    trial_id: str
    label: TrialLabel
    language: TrialLanguage
    transcript: str
    speech_duration_ms: float
    onset_ms: float
    playback_stop_ms: float | None
    onset_to_stop_ms: float | None
    decision: Literal["backchannel_continue", "takeover_stop"]
    false_stop: bool
    missed_stop: bool
    signal_source: str = SIGNAL_SOURCE_FALLBACK
    unavailable_signals: tuple[str, ...] = (UNAVAILABLE_SILERO_ONNX,)
    is_fixture_sample: bool = True
    notes: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trial_id": self.trial_id,
            "label": self.label,
            "language": self.language,
            "transcript": self.transcript,
            "speech_duration_ms": round(self.speech_duration_ms, 2),
            "onset_ms": round(self.onset_ms, 3),
            "playback_stop_ms": (
                round(self.playback_stop_ms, 3) if self.playback_stop_ms is not None else None
            ),
            "onset_to_stop_ms": (
                round(self.onset_to_stop_ms, 3) if self.onset_to_stop_ms is not None else None
            ),
            "decision": self.decision,
            "false_stop": self.false_stop,
            "missed_stop": self.missed_stop,
            "signal_source": self.signal_source,
            "unavailable_signals": list(self.unavailable_signals),
            "is_fixture_sample": self.is_fixture_sample,
            "notes": self.notes,
        }


def compute_benchmark_summary(
    trials: list[InterruptionTrialRecord],
    *,
    ordinary_response_latencies_ms: list[float] | None = None,
    evidence_kind: str = "fixture_sample",
) -> dict[str, Any]:
    """Summarize interruption delay, false-stop rate, and ordinary latency separately."""
    interruptions = [t for t in trials if t.label == "interruption"]
    acknowledgments = [t for t in trials if t.label == "acknowledgment"]

    stop_delays = [
        t.onset_to_stop_ms
        for t in interruptions
        if not t.missed_stop and t.onset_to_stop_ms is not None
    ]
    missed_stops = sum(1 for t in interruptions if t.missed_stop)
    false_stops = sum(1 for t in acknowledgments if t.false_stop)

    p50_stop = nearest_rank_percentile(stop_delays, 50)
    p95_stop = nearest_rank_percentile(stop_delays, 95)
    max_stop = round(max(stop_delays), 3) if stop_delays else None

    false_stop_rate = (
        round(false_stops / len(acknowledgments), 4) if acknowledgments else None
    )

    # Full per-default qualification requires >= 60 interruptions (20 EN/HI/HX) & >= 60 acks.
    lang_int_counts = {
        lang: sum(1 for t in interruptions if t.language == lang) for lang in ("EN", "HI", "HX")
    }
    lang_ack_counts = {
        lang: sum(1 for t in acknowledgments if t.language == lang) for lang in ("EN", "HI", "HX")
    }
    sample_qualifies = (
        len(interruptions) >= FULL_BENCHMARK_INTERRUPTIONS_PER_DEFAULT
        and len(acknowledgments) >= FULL_BENCHMARK_ACKNOWLEDGMENTS_PER_DEFAULT
        and all(c >= 20 for c in lang_int_counts.values())
        and all(c >= 20 for c in lang_ack_counts.values())
    )

    ordinary_vals = [float(v) for v in (ordinary_response_latencies_ms or [])]

    return {
        "evidence_kind": evidence_kind,
        "total_trials": len(trials),
        "sample_qualifies_full_benchmark": sample_qualifies,
        "full_benchmark_required": {
            "total_trials": FULL_BENCHMARK_TOTAL_TRIALS,
            "interruptions_per_default": FULL_BENCHMARK_INTERRUPTIONS_PER_DEFAULT,
            "acknowledgments_per_default": FULL_BENCHMARK_ACKNOWLEDGMENTS_PER_DEFAULT,
            "per_language_each": 20,
        },
        "qualification_note": (
            "Full 360-trial speech benchmark requirement met for this sample."
            if sample_qualifies
            else (
                f"Sprint sample ({len(interruptions)} interruptions, {len(acknowledgments)} acks) "
                "does NOT qualify the full 360-trial speech benchmark."
            )
        ),
        "interruption_gate": {
            "metric": "onset_to_stop_ms",
            "goal_p95_ms": GOAL_INTERRUPTION_P95_MS,
            "count": len(interruptions),
            "measured_count": len(stop_delays),
            "missed_stop_count": missed_stops,
            "p50_ms": p50_stop,
            "p95_ms": p95_stop,
            "max_ms": max_stop,
            "meets_goal_on_sample": (
                (p95_stop <= GOAL_INTERRUPTION_P95_MS and missed_stops == 0)
                if p95_stop is not None
                else None
            ),
            "by_language": lang_int_counts,
        },
        "acknowledgment_gate": {
            "metric": "false_stop_rate",
            "goal_max_rate": GOAL_FALSE_STOP_RATE,
            "count": len(acknowledgments),
            "false_stop_count": false_stops,
            "false_stop_rate": false_stop_rate,
            "meets_goal_on_sample": (
                (false_stop_rate <= GOAL_FALSE_STOP_RATE) if false_stop_rate is not None else None
            ),
            "by_language": lang_ack_counts,
        },
        # Strictly separated from interruption delay (onset_to_stop_ms).
        "ordinary_response_latency": {
            "metric": "speech_end_to_first_rendered_audio_ms",
            "count": len(ordinary_vals),
            "p50_ms": nearest_rank_percentile(ordinary_vals, 50),
            "p95_ms": nearest_rank_percentile(ordinary_vals, 95),
            "note": (
                "Baseline-only descriptive metric; strictly separated from "
                "interruption onset_to_stop_ms."
            ),
        },
        "examples": [t.to_dict() for t in trials],
    }


def default_sprint_sample_trials() -> list[InterruptionTrialRecord]:
    """Return a small labeled EN/HI/HX synthetic fixture sample (explicitly non-qualifying)."""
    return [
        InterruptionTrialRecord(
            trial_id="t7_en_int_01",
            label="interruption",
            language="EN",
            transcript="Wait, I meant May not June.",
            speech_duration_ms=820.0,
            onset_ms=1200.0,
            playback_stop_ms=1320.0,
            onset_to_stop_ms=120.0,
            decision="takeover_stop",
            false_stop=False,
            missed_stop=False,
            notes="Fixture ManualClock example; takeover cue 'wait'/'meant'/'may'.",
        ),
        InterruptionTrialRecord(
            trial_id="t7_hi_int_01",
            label="interruption",
            language="HI",
            transcript="रुको, मैं मई की किस्त की बात कर रहा हूँ।",
            speech_duration_ms=910.0,
            onset_ms=2100.0,
            playback_stop_ms=2240.0,
            onset_to_stop_ms=140.0,
            decision="takeover_stop",
            false_stop=False,
            missed_stop=False,
            notes="Fixture ManualClock example; Hindi takeover cue 'रुको'/'मई'.",
        ),
        InterruptionTrialRecord(
            trial_id="t7_hx_int_01",
            label="interruption",
            language="HX",
            transcript="Haan nahi, May wali EMI, June nahi.",
            speech_duration_ms=880.0,
            onset_ms=3050.0,
            playback_stop_ms=3200.0,
            onset_to_stop_ms=150.0,
            decision="takeover_stop",
            false_stop=False,
            missed_stop=False,
            notes="Fixture ManualClock example; takeover overrides embedded 'haan'.",
        ),
        InterruptionTrialRecord(
            trial_id="t7_en_ack_01",
            label="acknowledgment",
            language="EN",
            transcript="Okay, right.",
            speech_duration_ms=310.0,
            onset_ms=4100.0,
            playback_stop_ms=None,
            onset_to_stop_ms=None,
            decision="backchannel_continue",
            false_stop=False,
            missed_stop=False,
            notes="Fixture ManualClock example; brief acknowledgment keeps playback active.",
        ),
        InterruptionTrialRecord(
            trial_id="t7_hi_ack_01",
            label="acknowledgment",
            language="HI",
            transcript="हाँ जी",
            speech_duration_ms=280.0,
            onset_ms=4900.0,
            playback_stop_ms=None,
            onset_to_stop_ms=None,
            decision="backchannel_continue",
            false_stop=False,
            missed_stop=False,
            notes="Fixture ManualClock example; Hindi backchannel keeps playback active.",
        ),
        InterruptionTrialRecord(
            trial_id="t7_hx_ack_01",
            label="acknowledgment",
            language="HX",
            transcript="Haan",
            speech_duration_ms=260.0,
            onset_ms=5600.0,
            playback_stop_ms=None,
            onset_to_stop_ms=None,
            decision="backchannel_continue",
            false_stop=False,
            missed_stop=False,
            notes="Fixture ManualClock example; short Hinglish 'haan' keeps playback active.",
        ),
    ]
