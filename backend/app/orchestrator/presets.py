"""India voice presets, stage readiness, warmth tracking, and speakable text sanitization (Ticket #6).

Explicit presets keep provider selection transparent with zero silent cloud fallback:
- `in-sarvam-live`:     S1 saaras-v4 + L1 sarvam-105b-conversations + T1 bulbul-v4-flash
- `in-fixture-offline`: S1 fixture-saaras-v4 + L1 scripted-emi-local + T1 fixture-bulbul-v4

MISTRAL_KEY never authorizes Sarvam. Ordinary latency metrics remain descriptive pending baseline.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from typing import Any, Literal

from app.adapters.dialogue.emi_domain import sanitize_sensitive_text
from app.adapters.dialogue.sarvam_105b import SARVAM_PROVIDER_ID
from app.adapters.stt.saaras_v4 import SAARAS_V4_MODEL
from app.adapters.tts.models import (
    TTS_MODEL_BULBUL_V4,
    TTS_MODEL_BULBUL_V4_FIXTURE,
    TTS_PROVIDER_BULBUL,
    TTS_PROVIDER_FIXTURE,
)
from app.config import Settings
from app.voice_catalog import MODELS, PIPELINES, model_blocker

PRESET_IN_SARVAM_LIVE = "in-sarvam-live"
PRESET_IN_FIXTURE_OFFLINE = "in-fixture-offline"

SIMULATION_DISCLOSURE_TEXT = (
    "Simulated Velora Finserve local assistant. Use synthetic test details only."
)
TIMING_NOTE_DESCRIPTIVE = "ordinary_latency_descriptive_only_pending_baseline"

VoiceRunKind = Literal["live", "fixture", "local", "blocked"]

SARVAM_KEY_MISSING_BLOCKER = (
    "SARVAM_API_KEY is not configured on the backend. "
    "MISTRAL_KEY cannot authenticate Sarvam."
)


@dataclass(frozen=True, slots=True)
class VoiceStageSpec:
    stage: Literal["S1", "L1", "T1"]
    role: Literal["stt", "llm", "tts"]
    label: str
    provider_id: str
    model_id: str
    external_egress: bool
    requires_sarvam_key: bool


@dataclass(frozen=True, slots=True)
class VoicePreset:
    preset_id: str
    label: str
    region: str
    description: str
    mode: Literal["live", "fixture"]
    turn_mode: Literal["manual_test"]
    external_egress: bool
    stages: tuple[VoiceStageSpec, VoiceStageSpec, VoiceStageSpec]

    @property
    def stt_provider_id(self) -> str:
        return self.stages[0].provider_id

    @property
    def llm_provider_id(self) -> str:
        return self.stages[1].provider_id

    @property
    def tts_provider_id(self) -> str:
        return self.stages[2].provider_id

    @property
    def approved_providers(self) -> tuple[str, str, str]:
        return (self.stt_provider_id, self.llm_provider_id, self.tts_provider_id)

    def to_public_dict(self, *, sarvam_key_present: bool, settings: Settings | None = None, installed: set[str] | None = None) -> dict[str, Any]:
        stage_dicts: list[dict[str, Any]] = []
        blocked_reasons: list[str] = []

        for stage in self.stages:
            ready = True
            blocker: str | None = None
            stage_kind: VoiceRunKind = "live" if stage.external_egress else "fixture"
            if settings is not None and not stage.requires_sarvam_key:
                blocker = model_blocker(stage.provider_id, settings, installed)
                if MODELS[stage.provider_id]["provider"] == "local":
                    stage_kind = "local"
            if stage.requires_sarvam_key and not sarvam_key_present:
                blocker = SARVAM_KEY_MISSING_BLOCKER
            if blocker:
                ready = False
                stage_kind = "blocked"
                blocked_reasons.append(f"{stage.stage} ({stage.provider_id}): {blocker}")
            stage_dicts.append(
                {
                    "stage": stage.stage,
                    "role": stage.role,
                    "label": stage.label,
                    "provider_id": stage.provider_id,
                    "model_id": stage.model_id,
                    "ready": ready,
                    "run_kind": stage_kind,
                    "external_egress": stage.external_egress,
                    "blocker": blocker,
                }
            )

        all_ready = all(item["ready"] for item in stage_dicts)
        run_kind: VoiceRunKind
        if not all_ready:
            run_kind = "blocked"
        elif self.external_egress:
            run_kind = "live"
        elif all(MODELS[mid]["provider"] == "local" for mid in self.approved_providers):
            run_kind = "local"
        else:
            run_kind = "fixture"

        return {
            "preset_id": self.preset_id,
            "label": self.label,
            "region": self.region,
            "description": self.description,
            "mode": self.mode,
            "turn_mode": self.turn_mode,
            "run_kind": run_kind,
            "ready": all_ready,
            "external_egress": self.external_egress,
            "approved_providers": list(self.approved_providers),
            "cloud_egress_policy": (
                "restricted_to_selected_providers_only"
                if self.external_egress
                else "offline_zero_cloud_traffic"
            ),
            "mistral_authorizes_sarvam": False,
            "blocking_reason": blocked_reasons[0] if blocked_reasons else None,
            "stages": stage_dicts,
        }


def _build_presets(settings: Settings | None = None) -> dict[str, VoicePreset]:
    llm_model = settings.sarvam_model_id if settings is not None else SARVAM_PROVIDER_ID
    tts_model = settings.sarvam_tts_model if settings is not None else TTS_MODEL_BULBUL_V4
    return {
        **{
            pid: VoicePreset(
                preset_id=pid, label=label, region="IN",
                description=" → ".join(MODELS[mid]["label"] for mid in ids),
                external_egress=any(MODELS[mid]["provider"] in ("sarvam", "mistral") for mid in ids),
                mode="fixture" if pid == "local-scripted" else "live", turn_mode="manual_test",
                stages=tuple(
                    VoiceStageSpec(
                        stage=stage, role=MODELS[mid]["stage"], label=MODELS[mid]["label"],
                        provider_id=mid, model_id=mid,
                        external_egress=MODELS[mid]["provider"] in ("sarvam", "mistral"),
                        requires_sarvam_key=MODELS[mid]["provider"] == "sarvam",
                    )
                    for stage, mid in zip(("S1", "L1", "T1"), ids, strict=True)
                ),
            )
            for pid, (label, *ids) in PIPELINES.items()
            if pid not in (PRESET_IN_FIXTURE_OFFLINE, PRESET_IN_SARVAM_LIVE)
        },
        PRESET_IN_FIXTURE_OFFLINE: VoicePreset(
            preset_id=PRESET_IN_FIXTURE_OFFLINE,
            label="IN · Offline Fixture (S1 + L1 + T1 doubles)",
            region="IN",
            description=(
                "Deterministic offline India voice pipeline exercising verified May EMI "
                "dispute and confirmation with zero cloud traffic."
            ),
            mode="fixture",
            turn_mode="manual_test",
            external_egress=False,
            stages=(
                VoiceStageSpec(
                    stage="S1",
                    role="stt",
                    label="Fixture Saaras v4",
                    provider_id="fixture-saaras-v4",
                    model_id="saaras:v4-fixture",
                    external_egress=False,
                    requires_sarvam_key=False,
                ),
                VoiceStageSpec(
                    stage="L1",
                    role="llm",
                    label="Scripted EMI Local",
                    provider_id="scripted-emi-local",
                    model_id="scripted-emi-local",
                    external_egress=False,
                    requires_sarvam_key=False,
                ),
                VoiceStageSpec(
                    stage="T1",
                    role="tts",
                    label="Fixture Bulbul v4 Flash",
                    provider_id=TTS_PROVIDER_FIXTURE,
                    model_id=TTS_MODEL_BULBUL_V4_FIXTURE,
                    external_egress=False,
                    requires_sarvam_key=False,
                ),
            ),
        ),
        PRESET_IN_SARVAM_LIVE: VoicePreset(
            preset_id=PRESET_IN_SARVAM_LIVE,
            label="IN · Sarvam Live (S1 + L1 + T1)",
            region="IN",
            description=(
                "Live India cloud voice pipeline: Saaras v4 STT → Sarvam 105B Conversations "
                "→ Bulbul v4 Flash TTS. Requires SARVAM_API_KEY on backend."
            ),
            mode="live",
            turn_mode="manual_test",
            external_egress=True,
            stages=(
                VoiceStageSpec(
                    stage="S1",
                    role="stt",
                    label="Sarvam Saaras v4",
                    provider_id="saaras-v4",
                    model_id=SAARAS_V4_MODEL,
                    external_egress=True,
                    requires_sarvam_key=True,
                ),
                VoiceStageSpec(
                    stage="L1",
                    role="llm",
                    label="Sarvam 105B Conversations",
                    provider_id=SARVAM_PROVIDER_ID,
                    model_id=llm_model,
                    external_egress=True,
                    requires_sarvam_key=True,
                ),
                VoiceStageSpec(
                    stage="T1",
                    role="tts",
                    label="Sarvam Bulbul v4 Flash",
                    provider_id=TTS_PROVIDER_BULBUL,
                    model_id=tts_model,
                    external_egress=True,
                    requires_sarvam_key=True,
                ),
            ),
        ),
    }


VOICE_PRESET_IDS: tuple[str, ...] = tuple(PIPELINES)


def resolve_preset(preset_id: str, settings: Settings | None = None) -> VoicePreset:
    """Resolve an explicit India voice preset ID or raise KeyError."""
    presets = _build_presets(settings)
    if preset_id not in presets:
        raise KeyError(
            f"Unknown voice preset {preset_id!r}. Supported: {list(VOICE_PRESET_IDS)}."
        )
    return presets[preset_id]


def list_voice_presets(settings: Settings, installed: set[str] | None = None) -> dict[str, Any]:
    """Return non-secret per-preset and per-stage (S1/L1/T1) readiness summary."""
    sarvam_ready = bool(settings.provider_availability.sarvam_key_present)
    presets = _build_presets(settings)
    return {
        "default_preset_id": PRESET_IN_FIXTURE_OFFLINE,
        "live_preset_id": PRESET_IN_SARVAM_LIVE,
        "turn_mode": "manual_test",
        "turn_mode_note": "Explicit manual end-of-turn until Ticket #7 automatic boundaries.",
        "simulation_disclosure_required": True,
        "simulation_disclosure_text": SIMULATION_DISCLOSURE_TEXT,
        "sarvam_key_present": sarvam_ready,
        "mistral_key_present": bool(settings.provider_availability.mistral_key_present),
        "mistral_authorizes_sarvam": False,
        "timing_note": TIMING_NOTE_DESCRIPTIVE,
        "presets": [
            presets[pid].to_public_dict(sarvam_key_present=sarvam_ready, settings=settings, installed=installed)
            for pid in VOICE_PRESET_IDS
        ],
    }


class WarmthTracker:
    """Thread-safe tracker distinguishing cold vs warm pipeline runs per provider route."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen_routes: set[str] = set()

    def claim_run_warmth(self, route_key: str) -> Literal["cold", "warm"]:
        with self._lock:
            if route_key in self._seen_routes:
                return "warm"
            self._seen_routes.add(route_key)
            return "cold"

    def reset(self) -> None:
        with self._lock:
            self._seen_routes.clear()


_FENCED_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_INTERNAL_XML_BLOCK_RE = re.compile(
    r"<(think|thinking|reasoning|internal|tool_call|tool_result|metadata|debug)\b[^>]*>[\s\S]*?</\1>",
    re.IGNORECASE,
)
_BRACKET_ANNOTATION_RE = re.compile(
    r"\[\[(?:[\s\S]*?)\]\]|\[(?:TOOL|INTERNAL|STATE|DEBUG|META|REASONING|SYSTEM)\s*:[^\]]*\]",
    re.IGNORECASE,
)
_INTERNAL_TOOL_NAMES_RE = re.compile(
    r"\b(?:verify_simulated_account|lookup_emi_record|reconcile_or_create_complaint|"
    r"check_complaint_status|lookup_policy_guidance)\b",
    re.IGNORECASE,
)
_STATE_KV_RE = re.compile(
    r"\b(?:active_month|verification_status|consent_status|active_branch|prompt_version|"
    r"tool_name|guardrail_blocked|action_id)\s*=\s*[^\s,;)]+",
    re.IGNORECASE,
)
_MARKDOWN_DECOR_RE = re.compile(r"(?:^|\n)\s*#{1,6}\s+|`+|\*{1,3}|_{2,}")
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9_-]*(?:\s+[^>]*)?>")
_EMPTY_PARENS_RE = re.compile(r"\(\s*[:;,-]*\s*\)")
_MULTISPACE_RE = re.compile(r"\s+")


def _strip_embedded_json(text: str) -> tuple[str, bool]:
    """Remove JSON object/array payloads while preserving ordinary parenthetical prose."""
    out: list[str] = []
    idx = 0
    length = len(text)
    removed = False

    while idx < length:
        ch = text[idx]
        if ch in "{[":
            close_ch = "}" if ch == "{" else "]"
            depth = 0
            in_string = False
            escape = False
            end_idx = -1
            for scan in range(idx, length):
                cur = text[scan]
                if in_string:
                    if escape:
                        escape = False
                    elif cur == "\\":
                        escape = True
                    elif cur == '"':
                        in_string = False
                else:
                    if cur == '"':
                        in_string = True
                    elif cur == ch:
                        depth += 1
                    elif cur == close_ch:
                        depth -= 1
                        if depth == 0:
                            end_idx = scan
                            break
            if end_idx != -1:
                candidate = text[idx : end_idx + 1]
                # Only treat as JSON payload when it parses cleanly as dict/list with object-like content.
                if '"' in candidate or ":" in candidate:
                    try:
                        parsed = json.loads(candidate)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, dict) or (
                        isinstance(parsed, list)
                        and any(isinstance(item, dict) for item in parsed)
                    ):
                        removed = True
                        out.append(" ")
                        idx = end_idx + 1
                        continue
        out.append(ch)
        idx += 1

    return "".join(out), removed


def extract_speakable_text(raw_text: str) -> tuple[str, list[str]]:
    """Strip internal markup, JSON, tool identifiers, markdown, and sensitive tokens before TTS."""
    if not raw_text:
        return "", []

    stripped: list[str] = []
    text = raw_text

    if _FENCED_BLOCK_RE.search(text):
        text = _FENCED_BLOCK_RE.sub(" ", text)
        stripped.append("code_block")

    if _INTERNAL_XML_BLOCK_RE.search(text):
        text = _INTERNAL_XML_BLOCK_RE.sub(" ", text)
        stripped.append("internal_markup")

    if _BRACKET_ANNOTATION_RE.search(text):
        text = _BRACKET_ANNOTATION_RE.sub(" ", text)
        stripped.append("internal_annotation")

    text, removed_json = _strip_embedded_json(text)
    if removed_json:
        stripped.append("json_payload")

    if _INTERNAL_TOOL_NAMES_RE.search(text) or _STATE_KV_RE.search(text):
        text = _INTERNAL_TOOL_NAMES_RE.sub(" ", text)
        text = _STATE_KV_RE.sub(" ", text)
        stripped.append("tool_name")

    if _HTML_TAG_RE.search(text):
        text = _HTML_TAG_RE.sub(" ", text)
        if "internal_markup" not in stripped:
            stripped.append("internal_markup")

    if _MARKDOWN_DECOR_RE.search(text):
        text = _MARKDOWN_DECOR_RE.sub(" ", text)
        stripped.append("markdown")

    redacted = sanitize_sensitive_text(text)
    if redacted != text:
        stripped.append("sensitive_redacted")
        text = redacted

    text = _EMPTY_PARENS_RE.sub(" ", text)
    text = _MULTISPACE_RE.sub(" ", text).strip()
    # Clean stray spacing before sentence punctuation left behind after stripping tokens.
    text = re.sub(r"\s+([,.!?;:])", r"\1", text).strip()
    return text, stripped
