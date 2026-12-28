"""Shared local VAD, pause/endpointing, interruption classification, and speech benchmark instrumentation."""

from app.turntaking.benchmark import (
    FULL_BENCHMARK_ACKNOWLEDGMENTS_PER_DEFAULT,
    FULL_BENCHMARK_INTERRUPTIONS_PER_DEFAULT,
    FULL_BENCHMARK_TOTAL_TRIALS,
    GOAL_FALSE_STOP_RATE,
    GOAL_INTERRUPTION_P95_MS,
    InterruptionTrialRecord,
    compute_benchmark_summary,
    default_sprint_sample_trials,
    nearest_rank_percentile,
)
from app.turntaking.endpointing import (
    DEFAULT_BACKCHANNEL_MAX_MS,
    DEFAULT_COMPLETE_SILENCE_MS,
    DEFAULT_TAKEOVER_MIN_MS,
    DEFAULT_UNFINISHED_SILENCE_MS,
    CompletenessAssessment,
    SharedVADController,
    TurnTakingDecision,
    TurnTakingSettings,
    assess_transcript_completeness,
)
from app.turntaking.interruption import (
    InterruptionClassification,
    TruncationResult,
    classify_interruption,
    truncate_assistant_reply_to_rendered,
)
from app.turntaking.smart_turn import (
    LocalSmartTurnPredictor,
    SmartTurnAvailability,
    UNAVAILABLE_SMART_TURN_ONNX,
    detect_smart_turn_availability,
)
from app.turntaking.vad import (
    SIGNAL_SOURCE_FALLBACK,
    SIGNAL_SOURCE_SILERO,
    SileroOrEnergyVAD,
    UNAVAILABLE_SILERO_ONNX,
    VADFrameResult,
    detect_silero_availability,
)

__all__ = [
    "CompletenessAssessment",
    "DEFAULT_BACKCHANNEL_MAX_MS",
    "DEFAULT_COMPLETE_SILENCE_MS",
    "DEFAULT_TAKEOVER_MIN_MS",
    "DEFAULT_UNFINISHED_SILENCE_MS",
    "FULL_BENCHMARK_ACKNOWLEDGMENTS_PER_DEFAULT",
    "FULL_BENCHMARK_INTERRUPTIONS_PER_DEFAULT",
    "FULL_BENCHMARK_TOTAL_TRIALS",
    "GOAL_FALSE_STOP_RATE",
    "GOAL_INTERRUPTION_P95_MS",
    "InterruptionClassification",
    "InterruptionTrialRecord",
    "LocalSmartTurnPredictor",
    "SIGNAL_SOURCE_FALLBACK",
    "SIGNAL_SOURCE_SILERO",
    "SharedVADController",
    "SileroOrEnergyVAD",
    "SmartTurnAvailability",
    "TruncationResult",
    "TurnTakingDecision",
    "TurnTakingSettings",
    "UNAVAILABLE_SILERO_ONNX",
    "UNAVAILABLE_SMART_TURN_ONNX",
    "VADFrameResult",
    "assess_transcript_completeness",
    "classify_interruption",
    "compute_benchmark_summary",
    "default_sprint_sample_trials",
    "detect_silero_availability",
    "detect_smart_turn_availability",
    "nearest_rank_percentile",
    "truncate_assistant_reply_to_rendered",
]
