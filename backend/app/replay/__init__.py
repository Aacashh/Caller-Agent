"""Ticket #9 text-only isolated replay and side-by-side prompt comparison package."""

from app.replay.api import create_replay_router
from app.replay.comparator import (
    EXPECTED_EXECUTION_ORDERS,
    compare_prompts_on_snapshot,
    compute_first_divergence,
    validate_snapshot_for_replay,
)
from app.replay.prompt_variants import (
    PROMPT_VARIANT_CONCISE_PARAPHRASE,
    PROMPT_VARIANT_PRODUCTION,
    PROMPT_VARIANT_WRONG_MONTH_CONTROL,
    PromptVariantSpec,
    get_prompt_variant,
    list_prompt_variants,
)
from app.replay.snapshot_store import (
    DEMO_SNAPSHOT_IDS,
    ReplaySnapshotStore,
    build_demo_snapshots,
    sanitize_snapshot_payload,
)

__all__ = [
    "DEMO_SNAPSHOT_IDS",
    "EXPECTED_EXECUTION_ORDERS",
    "PROMPT_VARIANT_CONCISE_PARAPHRASE",
    "PROMPT_VARIANT_PRODUCTION",
    "PROMPT_VARIANT_WRONG_MONTH_CONTROL",
    "PromptVariantSpec",
    "ReplaySnapshotStore",
    "build_demo_snapshots",
    "compare_prompts_on_snapshot",
    "compute_first_divergence",
    "create_replay_router",
    "get_prompt_variant",
    "list_prompt_variants",
    "sanitize_snapshot_payload",
    "validate_snapshot_for_replay",
]
