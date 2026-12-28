"""Single-session guard and CallOrchestrator owning the public call interface.

Both live browser WebSocket calls and the deterministic fixture driver invoke the
exact same CallOrchestrator methods and emit the exact same CallEvent stream.
Audio stays strictly transient in memory and is never persisted or logged.
"""

from __future__ import annotations

import asyncio
from collections import deque
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.adapters.dialogue.emi_chat import EMIChatDialogueAdapter
from app.adapters.dialogue.canned import CannedDialogueAdapter
# Ticket #4: Sarvam 105B Conversations and scripted offline EMI dialogue double.
from app.adapters.dialogue.emi_domain import (
    build_safe_fallback_reply,
    detect_language,
    sanitize_sensitive_text,
    validate_reply_policy,
)
from app.adapters.dialogue.sarvam_105b import (
    MissingProviderCredentialError,
    SARVAM_PROVIDER_ID,
    Sarvam105BDialogueAdapter,
)
from app.adapters.dialogue.emi_chat import DialogueAPIError
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.protocols import (
    DialogueAdapter,
    DialogueTurnContext,
    STTAdapter,
    TransportSink,
    TTSAdapter,
)
from app.adapters.stt.fixture_stt import (
    FixtureSTTStreamError,
    FixtureSaarasV4STTAdapter,
)
from app.adapters.stt.noop import NoopSTTAdapter
from app.adapters.stt.saaras_v4 import (
    SAARAS_V4_MODEL,
    STTAdapterError,
    STTConfigurationError,
    SaarasV4STTAdapter,
)
from app.adapters.tts.canned import CannedTTSAdapter
from app.adapters.tts.models import (  # Ticket #3
    MissingTTSCredentialsError,
    TTSSynthesisError,
    format_sample_spec,
)
from app.adapters.tts.pronunciation import speech_text
from app.adapters.tts.registry import build_tts_adapter  # Ticket #3
from app.clock import Clock, ManualClock, SystemClock
from app.config import Settings, load_sarvam_api_key, load_mistral_api_key
from app.adapters.dialogue.caller_cues import signals
from app.adapters.stt.locale_hint import transcript_locale
from app.voice_catalog import CATALOG, MODELS, local_dir, model_ids, model_blocker
from app.fixtures.emi_cases import SUPPORTED_FIXTURE_IDS  # Ticket #4
from app.contracts.audio_frame import (
    AudioDirection,
    AudioFrame,
    AudioFrameFlags,
    encode_audio_frame,
)
from app.contracts.events import (
    CallEvent,
    EventSource,
    EvidenceType,
    PlaybackAckRequest,
    SessionStartRequest,
)
from app.contracts.session import (
    AudioFormat,
    Capabilities,
    SessionState,
    UnsupportedAudioFormatError,
    negotiate_audio_format,
)
from app.observability.event_bus import EventBus
from app.observability.trace_ids import derive_span_id, derive_trace_id  # Ticket #5
from app.orchestrator.lookup_coordinator import (  # Ticket #8
    LookupCoordinator,
    LookupRecord,
    LookupSettings,
    should_intercept_lookup_month,
)
from app.orchestrator.presets import (  # Ticket #6
    PRESET_IN_SARVAM_LIVE,
    SARVAM_KEY_MISSING_BLOCKER,
    SIMULATION_DISCLOSURE_TEXT,
    TIMING_NOTE_DESCRIPTIVE,
    WarmthTracker,
    extract_speakable_text,
    resolve_preset,
)
from app.redaction import redact_payload
from app.turntaking import (  # Ticket #7
    DEFAULT_BACKCHANNEL_MAX_MS,
    DEFAULT_COMPLETE_SILENCE_MS,
    DEFAULT_UNFINISHED_SILENCE_MS,
    InterruptionTrialRecord,
    LocalSmartTurnPredictor,
    SharedVADController,
    SileroOrEnergyVAD,
    TurnTakingSettings,
    classify_interruption,
    compute_benchmark_summary,
    truncate_assistant_reply_to_rendered,
)


class SessionAlreadyActiveError(RuntimeError):
    """Raised when a second live session attempts to start while one is already active."""


class SessionProtocolError(ValueError):
    """Raised when a call interface method is invoked in an invalid lifecycle state."""


class UnsupportedSettingError(SessionProtocolError):
    """Raised when a client requests an unavailable provider or unsupported turn mode."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class SessionStartedResult:
    session_id: str
    audio_format: AudioFormat
    capabilities: Capabilities
    event: CallEvent


@dataclass(frozen=True, slots=True)
class AudioIngestResult:
    accepted: bool
    turn_id: str | None
    events: tuple[CallEvent, ...]
    error_code: str | None = None
    error_message: str | None = None


class SessionManager:
    """Enforces at most one active live call session across the backend process."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._active_session_id: str | None = None

    @property
    def has_active_session(self) -> bool:
        return self._active_session_id is not None

    @property
    def active_session_id(self) -> str | None:
        return self._active_session_id

    async def try_acquire(self, session_id: str) -> bool:
        async with self._lock:
            if self._active_session_id is not None:
                return False
            self._active_session_id = session_id
            return True

    async def release(self, session_id: str) -> None:
        async with self._lock:
            if self._active_session_id == session_id:
                self._active_session_id = None


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


class CallOrchestrator:
    """Core public call interface shared by live WebSocket sessions and deterministic drivers."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        clock: Clock | None = None,
        event_bus: EventBus | None = None,
        stt_adapter: STTAdapter | None = None,
        dialogue_adapter: DialogueAdapter | None = None,
        tts_adapter: TTSAdapter | None = None,
        tts_factory: Callable[[str, str | None], TTSAdapter] | None = None,  # Ticket #3
        session_id_factory: Callable[[], str] | None = None,
        event_id_factory: Callable[[], str] | None = None,
        transport: TransportSink | None = None,
        warmth_tracker: WarmthTracker | None = None,  # Ticket #6
        turn_taking_settings: TurnTakingSettings | None = None,  # Ticket #7
        vad: SileroOrEnergyVAD | None = None,  # Ticket #7
        lookup_settings: LookupSettings | None = None,  # Ticket #8
    ) -> None:
        self._settings = settings or Settings()
        self._clock: Clock = clock or SystemClock()
        self.event_bus = event_bus or EventBus()
        self._stt: STTAdapter = stt_adapter or NoopSTTAdapter()
        # Ticket #2: track explicit adapter injection and per-turn STT timing/idempotency state.
        self._stt_explicit = stt_adapter is not None
        self._turn_start_ms: float = 0.0
        self._turn_first_partial_ms: float | None = None
        self._finalized_turns: set[str] = set()
        self._stt_turn_error: dict[str, Any] | None = None
        self._dialogue: DialogueAdapter = dialogue_adapter or CannedDialogueAdapter(
            reply_text=self._settings.canned_reply_text
        )
        # Ticket #4: track whether caller supplied a custom dialogue adapter override.
        self._uses_default_dialogue = dialogue_adapter is None
        self._tts: TTSAdapter = tts_adapter or CannedTTSAdapter(
            duration_ms=self._settings.canned_reply_duration_ms
        )
        # Ticket #3: allow explicit TTS provider/voice selection without silent fallback.
        self._tts_factory: Callable[[str, str | None], TTSAdapter] = tts_factory or (
            lambda provider_id, voice: build_tts_adapter(
                provider_id, settings=self._settings, voice=voice
            )
        )
        self._tts_explicit = tts_adapter is not None  # Ticket #6
        self._session_id_factory = session_id_factory or (lambda: _new_id("sess"))
        self._event_id_factory = event_id_factory or (lambda: _new_id("evt"))
        self._transport = transport
        # Ticket #6: preset metadata, warmth tracking, stage usage, and once-only turn guards.
        self._warmth_tracker = warmth_tracker or WarmthTracker()
        self._preset_id: str | None = None
        self._run_kind: str = "local"
        self._approved_providers: tuple[str, ...] = ()
        self._simulation_acknowledged: bool = False
        self._session_warmth: str = "cold"
        self._turn_speech_end_ms: dict[str, float] = {}
        self._generation_tts_events: dict[int, tuple[str | None, str | None]] = {}
        self._processed_end_request_ids: set[str] = set()
        self._turns_consumed: int = 0
        self._duplicate_turns_ignored: int = 0
        self._active_month: str | None = None
        self._last_stage_error: dict[str, Any] | None = None
        self._stt_billable_ms_total: float = 0.0
        self._llm_prompt_tokens_total: int = 0
        self._llm_completion_tokens_total: int = 0
        self._llm_total_tokens_total: int = 0
        self._llm_usage_seen: bool = False
        self._tts_char_count_total: int = 0
        self._last_speech_end_to_first_rendered_ms: float | None = None

        self._state: SessionState = "idle"
        self._session_id: str | None = None
        self._session_start_ms: float = 0.0
        self._audio_format: AudioFormat | None = None
        self._capabilities = Capabilities()
        self._mode: str = "live"
        self._config_generation = 1
        self._event_seq = 0
        self._turn_counter = 0
        self._active_turn_id: str | None = None
        self._turn_started_event_id: str | None = None
        self._turn_audio_frames = 0
        self._turn_audio_samples = 0
        self._turn_first_audio_emitted = False

        self._last_inbound_seq = 0
        self._inbound_sample_offset = 0
        self._outbound_seq = 0

        self._latest_playback_generation = 0
        self._active_playback_generation: int | None = None
        self._active_playback_turn_id: str | None = None
        self._generation_turns: dict[int, str] = {}
        self._min_valid_playback_generation = 1
        self._cancelled_generations: set[int] = set()
        self._first_rendered_generations: set[int] = set()
        self._completed_generations: set[int] = set()
        self._active_tts_task: asyncio.Task[None] | None = None
        self._active_tts_adapter: TTSAdapter | None = None  # Ticket #3
        self._generation_tts_meta: dict[int, dict[str, Any]] = {}  # Ticket #3
        self._generation_rendered_offsets: dict[int, int] = {}  # Ticket #3
        self._last_rendered_sample_total = 0
        # Ticket #7: shared VAD/endpointing state, LLM cancellation, truncation & benchmark tracking.
        self._turntaking_settings = turn_taking_settings or TurnTakingSettings()
        self._vad = vad or SileroOrEnergyVAD()
        self._smart_turn = LocalSmartTurnPredictor()
        self._vad_controller = SharedVADController(
            settings=self._turntaking_settings,
            vad=self._vad,
            smart_turn=self._smart_turn,
        )
        self._preroll_frames: deque[tuple[bytes, int]] = deque(maxlen=15)
        self._pending_continuation_prefix: str = ""
        self._just_committed_turn_id: str | None = None
        self._just_committed_text: str | None = None
        self._just_committed_snapshot: Any = None
        self._just_committed_gen: int | None = None
        self._active_llm_task: asyncio.Task[Any] | None = None
        self._reply_task: asyncio.Task[list[CallEvent]] | None = None
        self._warmup_task: asyncio.Task[None] | None = None
        self._stt_prewarm_task: asyncio.Task[None] | None = None
        self._turn_backchannel_emitted: bool = False
        self._last_backchannel_ms: float = -10_000.0
        self._generation_reply_text: dict[int, str] = {}
        self._generation_total_samples: dict[int, int] = {}
        self._generation_tts_completed: set[int] = set()
        self._taken_over_generations: set[int] = set()
        self._last_vad_decision: str | None = None
        self._ordinary_latencies_ms: list[float] = []
        self._interruption_trials: list[InterruptionTrialRecord] = []
        self._last_interruption_stop_ms: float | None = None
        self._false_stop_count = 0
        self._ack_count = 0
        self._takeover_count = 0
        # Ticket #8: provider-independent lookup generation, slow-update, and stale-result guard.
        self._base_lookup_settings = lookup_settings or LookupSettings()
        self._lookup_coordinator = LookupCoordinator(settings=self._base_lookup_settings)
        self._slow_update_generations: set[int] = set()
        self._lookup_tasks: dict[int, list[asyncio.Task[None]]] = {}
        self._caller_speaking_for_lookup: bool = False

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def audio_format(self) -> AudioFormat | None:
        return self._audio_format

    @property
    def active_turn_id(self) -> str | None:
        return self._active_turn_id

    @property
    def active_playback_generation(self) -> int | None:
        return self._active_playback_generation

    @property
    def min_valid_playback_generation(self) -> int:
        return self._min_valid_playback_generation

    # Ticket #4: expose active dialogue adapter for pre-turn snapshot/restore in Ticket #9.
    @property
    def dialogue_adapter(self) -> DialogueAdapter:
        return self._dialogue

    # Ticket #7: expose active turn-taking settings and VAD controller.
    @property
    def turntaking_settings(self) -> TurnTakingSettings:
        return self._turntaking_settings

    @property
    def vad_controller(self) -> SharedVADController:
        return self._vad_controller

    # Ticket #8: expose provider-independent lookup coordinator and active month.
    @property
    def lookup_coordinator(self) -> LookupCoordinator:
        return self._lookup_coordinator

    @property
    def active_month(self) -> str | None:
        return self._lookup_coordinator.active_month or self._active_month

    def attach_transport(self, transport: TransportSink | None) -> None:
        self._transport = transport

    def _elapsed_ms(self) -> float:
        raw = self._clock.monotonic_ms() - self._session_start_ms
        return round(max(0.0, raw), 3)

    async def _emit(
        self,
        *,
        source: EventSource,
        event_type: str,
        payload: dict[str, Any] | None = None,
        turn_id: str | None = None,
        parent_event_id: str | None = None,
        evidence_type: EvidenceType = "observed",
        playback_generation: int | None = None,
        language: str | None = None,
        trace_id: str | None = None,
        span_id: str | None = None,
    ) -> CallEvent:
        if self._session_id is None:
            raise SessionProtocolError("Cannot emit event before session.start.")
        self._event_seq += 1
        gen = (
            self._latest_playback_generation
            if playback_generation is None
            else playback_generation
        )
        event_id = self._event_id_factory()
        # Ticket #5: Attach stable W3C trace/span IDs when enabled on live/persisted sessions.
        effective_trace_id = trace_id
        effective_span_id = span_id
        if self._settings.trace_ids_enabled:
            if effective_trace_id is None:
                effective_trace_id = derive_trace_id(self._session_id, turn_id)
            if effective_span_id is None:
                effective_span_id = derive_span_id(self._session_id, event_id)
        event = CallEvent(
            event_id=event_id,
            session_id=self._session_id,
            sequence=self._event_seq,
            turn_id=turn_id,
            parent_event_id=parent_event_id,
            monotonic_offset_ms=self._elapsed_ms(),
            wall_time_iso=self._clock.wall_time_iso(),
            source=source,
            type=event_type,
            evidence_type=evidence_type,
            config_generation=self._config_generation,
            playback_generation=gen,
            language=language,
            trace_id=effective_trace_id,
            span_id=effective_span_id,
            payload=redact_payload(payload or {}),
        )
        await self.event_bus.publish(event)
        if self._transport is not None:
            await self._transport.send_event(event)
        return event

    def _require_active(self) -> None:
        if self._state != "active" or self._session_id is None or self._audio_format is None:
            raise SessionProtocolError("Session is not active.")

    def _build_capabilities(self) -> Capabilities:
        return Capabilities(
            duplex_binary_audio=True,
            audio_frame_protocol="CA01",
            partial_transcripts=self._stt.supports_partials,
            streaming_tts=bool(getattr(self._tts, "supports_streaming", False)),  # Ticket #3
            # Ticket #4: reflect active dialogue adapter tool & egress capabilities.
            tool_calling=bool(getattr(self._dialogue, "supports_tools", False)),
            playback_cancellation=True,
            playback_ack=True,
            recording=False,
            phoenix_export=self._settings.phoenix_export_enabled,  # Ticket #5
            external_egress=bool(
                getattr(self._stt, "uses_external_network", False)  # Ticket #6
                or self._stt.provider_id == "saaras-v4"
                or getattr(self._tts, "uses_external_network", False)  # Ticket #3
                or getattr(self._dialogue, "external_egress", False)  # Ticket #4
            ),
        )

    # Ticket #4: explicit per-session dialogue adapter resolution with zero silent fallback.
    def _resolve_dialogue_adapter(
        self,
        requested_llm: str | None,
        *,
        session_id: str,
        fixture_id: str | None,
    ) -> DialogueAdapter:
        if requested_llm is None or requested_llm == self._dialogue.provider_id:
            return self._dialogue
        if self._uses_default_dialogue and requested_llm in model_ids("llm", "local"):
            from app.adapters.dialogue.chat_stream import OllamaDialogueAdapter
            return OllamaDialogueAdapter(model_id=requested_llm, session_id=session_id, fixture_id=fixture_id)
        if self._uses_default_dialogue and requested_llm in model_ids("llm", "mistral"):
            from app.adapters.dialogue.mistral import MistralDialogueAdapter
            return MistralDialogueAdapter(
                api_key=load_mistral_api_key() or "", model_id=requested_llm,
                session_id=session_id, fixture_id=fixture_id,
            )
        if self._uses_default_dialogue and requested_llm == "scripted-emi-local":
            return ScriptedEMIDialogueAdapter(session_id=session_id, fixture_id=fixture_id)
        if self._uses_default_dialogue and requested_llm in {
            SARVAM_PROVIDER_ID,
            self._settings.sarvam_model_id,
        }:
            try:
                return Sarvam105BDialogueAdapter(
                    api_key=load_sarvam_api_key() or "",
                    base_url=self._settings.sarvam_api_base_url,
                    model_id=self._settings.sarvam_model_id,
                    session_id=session_id,
                    fixture_id=fixture_id,
                )
            except MissingProviderCredentialError as exc:
                raise UnsupportedSettingError("missing_provider_credential", str(exc)) from None
        raise UnsupportedSettingError(
            "unsupported_provider",
            f"Requested llm provider {requested_llm!r} is unavailable. "
            f"Configured adapter is {self._dialogue.provider_id!r}; silent substitution is disabled.",
        )

    async def start_session(
        self,
        request: SessionStartRequest,
        transport: TransportSink | None = None,
    ) -> SessionStartedResult:
        if self._state != "idle":
            raise SessionProtocolError(f"Cannot start session from state {self._state!r}.")
        if request.recording_consent:
            raise SessionProtocolError(
                "Audio recording is disabled in Ticket #1; audio remains strictly transient."
            )
        if request.providers.turn_mode not in {"manual_test", "shared_vad"}:
            raise UnsupportedSettingError(
                "unsupported_turn_mode",
                f"Turn mode {request.providers.turn_mode!r} is not supported. "
                "Supported turn_mode values: ['manual_test', 'shared_vad']. "
                "Provider-native detection is not available in this build.",
            )
        audio_format = negotiate_audio_format(request.audio)
        # Ticket #7: resolve effective turn-taking settings & initialize local VAD controller.
        effective_turntaking = TurnTakingSettings(
            turn_mode=request.providers.turn_mode,
            complete_silence_ms=(
                request.providers.complete_silence_ms
                if request.providers.complete_silence_ms is not None
                else self._turntaking_settings.complete_silence_ms
            ),
            unfinished_silence_ms=(
                request.providers.unfinished_silence_ms
                if request.providers.unfinished_silence_ms is not None
                else self._turntaking_settings.unfinished_silence_ms
            ),
            backchannel_max_ms=(
                request.providers.backchannel_max_ms
                if request.providers.backchannel_max_ms is not None
                else self._turntaking_settings.backchannel_max_ms
            ),
            takeover_min_ms=(
                request.providers.backchannel_max_ms
                if request.providers.backchannel_max_ms is not None
                else self._turntaking_settings.takeover_min_ms
            ),
        )
        self._turntaking_settings = effective_turntaking
        self._vad.sample_rate_hz = audio_format.sample_rate_hz
        self._vad_controller = SharedVADController(
            settings=effective_turntaking,
            vad=self._vad,
            smart_turn=self._smart_turn,
        )
        self._preroll_frames.clear()
        self._pending_continuation_prefix = ""
        self._just_committed_turn_id = None
        self._just_committed_text = None
        self._just_committed_snapshot = None
        self._just_committed_gen = None
        self._turn_backchannel_emitted = False
        self._last_backchannel_ms = -10_000.0
        self._last_vad_decision = None
        self._generation_reply_text.clear()
        self._generation_total_samples.clear()
        self._generation_tts_completed.clear()
        self._taken_over_generations.clear()
        self._ordinary_latencies_ms.clear()
        self._interruption_trials.clear()
        self._last_interruption_stop_ms = None
        self._false_stop_count = 0
        self._ack_count = 0
        self._takeover_count = 0
        # Ticket #8: initialize operator lookup delay & slow-update settings per session.
        self._lookup_coordinator = LookupCoordinator(
            settings=LookupSettings(
                lookup_delay_ms=(
                    request.providers.lookup_delay_ms
                    if request.providers.lookup_delay_ms is not None
                    else self._base_lookup_settings.lookup_delay_ms
                ),
                slow_update_ms=(
                    request.providers.slow_update_ms
                    if request.providers.slow_update_ms is not None
                    else self._base_lookup_settings.slow_update_ms
                ),
            )
        )
        self._slow_update_generations.clear()
        self._lookup_tasks.clear()
        self._caller_speaking_for_lookup = False
        # Ticket #6: enforce explicit pre-input simulation disclosure when explicitly declined.
        if request.providers.simulation_acknowledged is False:
            raise UnsupportedSettingError(
                "simulation_disclosure_required",
                "Acknowledge the simulation disclosure before starting the call.",
            )
        # Ticket #6: resolve explicit India voice preset without silent provider substitution.
        requested_stt_id = request.providers.stt
        requested_llm_id = request.providers.llm
        requested_tts_id = request.providers.tts
        preset_id: str | None = request.providers.preset_id
        preset_approved: tuple[str, ...] | None = None
        if preset_id is not None:
            try:
                preset = resolve_preset(preset_id, self._settings)
            except KeyError as exc:
                raise UnsupportedSettingError("unsupported_preset", str(exc)) from None
            if (
                (requested_stt_id is not None and requested_stt_id != preset.stt_provider_id)
                or (requested_llm_id is not None and requested_llm_id != preset.llm_provider_id)
                or (requested_tts_id is not None and requested_tts_id != preset.tts_provider_id)
            ):
                raise UnsupportedSettingError(
                    "preset_provider_mismatch",
                    f"Provider overrides do not match preset {preset_id!r}. "
                    f"Approved providers: {list(preset.approved_providers)}.",
                )
            if (
                preset_id == PRESET_IN_SARVAM_LIVE
                and not (self._stt_explicit and not self._uses_default_dialogue and self._tts_explicit)
                and not load_sarvam_api_key()
            ):
                raise UnsupportedSettingError(
                    "missing_sarvam_api_key",
                    SARVAM_KEY_MISSING_BLOCKER,
                )
            requested_stt_id = preset.stt_provider_id
            requested_llm_id = preset.llm_provider_id
            requested_tts_id = preset.tts_provider_id
            preset_approved = preset.approved_providers

        for stage, mid in (("stt", requested_stt_id), ("llm", requested_llm_id), ("tts", requested_tts_id)):
            if mid not in MODELS:
                continue
            if MODELS[mid]["stage"] != stage:
                raise UnsupportedSettingError("unsupported_provider", f"{mid} cannot serve {stage}.")
            if MODELS[mid]["provider"] == "mistral" and not load_mistral_api_key():
                raise UnsupportedSettingError("missing_mistral_api_key", "Configure MISTRAL_KEY on the backend.")
            if MODELS[mid]["provider"] == "local":
                from app.adapters.dialogue.chat_stream import installed_models
                installed = await installed_models() if stage == "llm" else None
                blocker = model_blocker(mid, self._settings, installed)
                if blocker:
                    raise UnsupportedSettingError("local_model_unavailable", blocker)
        candidate_session_id = self._session_id_factory()
        # Ticket #4: keep dialogue fixture_id scoped separately from STT fixture_id.
        dialogue_fixture_id = request.providers.dialogue_fixture_id or (
            request.fixture_id if request.fixture_id in SUPPORTED_FIXTURE_IDS else None
        )
        # Ticket #6: avoid passing an EMI dialogue fixture ID into STT fixture resolution.
        self._direction = request.providers.call_direction
        self._opening_pending = self._direction is not None
        if self._direction == "inbound" and dialogue_fixture_id:
            raise UnsupportedSettingError("inbound_scenario", "Borrower scenarios are for outbound calls.")
        if self._direction == "outbound" and dialogue_fixture_id not in SUPPORTED_FIXTURE_IDS:
            raise UnsupportedSettingError("outbound_scenario", "Select an outbound borrower scenario.")
        stt_fixture_id = (
            None if request.fixture_id in SUPPORTED_FIXTURE_IDS else request.fixture_id
        )
        resolved_dialogue = self._resolve_dialogue_adapter(
            requested_llm_id,
            session_id=candidate_session_id,
            fixture_id=dialogue_fixture_id,
        )
        # Ticket #2: resolve built-in STT adapters dynamically when none was explicitly injected.
        resolved_stt = self._stt
        if not self._stt_explicit and requested_stt_id is not None:
            requested_stt = requested_stt_id
            if requested_stt == "noop-local":
                resolved_stt = NoopSTTAdapter()
            elif requested_stt == "fixture-saaras-v4":
                try:
                    resolved_stt = FixtureSaarasV4STTAdapter.from_fixture_id(
                        stt_fixture_id,
                        mode=request.providers.stt_mode or "codemix",
                        clock=self._clock,
                    )
                except ValueError as exc:
                    raise UnsupportedSettingError("invalid_fixture_id", str(exc)) from None
            elif requested_stt in model_ids("stt", "mistral"):
                from app.adapters.stt import voxtral
                adapter = voxtral.VoxtralRealtimeSTTAdapter if "realtime" in requested_stt else voxtral.VoxtralSTTAdapter
                resolved_stt = adapter(
                    api_key=load_mistral_api_key() or "",
                    model=requested_stt,
                    language=request.providers.stt_language,
                    clock=self._clock,
                )
            elif requested_stt == "local-sravaani-15":
                from app.adapters.stt.sravaani import SraVaaniAdapter
                resolved_stt = SraVaaniAdapter(local_dir(requested_stt), request.providers.stt_language)
            elif requested_stt in model_ids("stt", "local"):
                from app.adapters.stt.local_whisper import LocalWhisperSTTAdapter
                hint = (request.providers.stt_language or "").strip().lower().replace("_", "-")
                if requested_stt == "local-whisper-base-en" and hint not in {
                    "", "auto", "all", "en", "en-in", "en-hi", "hi-en", "en+hi", "hinglish", "hx", "codemix",
                } and hint.split("-", 1)[0] != "en":
                    raise UnsupportedSettingError("unsupported_language", "Whisper Base.en supports English only.")
                resolved_stt = LocalWhisperSTTAdapter(
                    model_size=requested_stt.removeprefix("local-whisper-"),
                    model_dir=local_dir(requested_stt),
                    language=request.providers.stt_language,
                )
            elif requested_stt == "saaras-v4":
                saaras_lang = request.providers.stt_language or "auto"
                if saaras_lang.strip().lower().replace("_", "-") in {
                    "en-hi", "hi-en", "en+hi", "hinglish", "hx", "codemix", "all",
                }:
                    saaras_lang = "auto"
                candidate = SaarasV4STTAdapter(
                    api_key_loader=load_sarvam_api_key,
                    model=SAARAS_V4_MODEL,
                    mode=request.providers.stt_mode or "codemix",
                    language_code=saaras_lang,
                    clock=self._clock,
                )
                try:
                    candidate.validate_before_connect(audio_format)
                except STTConfigurationError as exc:
                    raise UnsupportedSettingError(exc.code, exc.message) from None
                resolved_stt = candidate
            else:
                raise UnsupportedSettingError(
                    "unsupported_provider",
                    f"Requested stt provider {requested_stt!r} is unavailable. "
                    "See /api/stt/catalog for supported models. "
                    "silent substitution is disabled.",
                )
        if requested_stt_id is not None and requested_stt_id != resolved_stt.provider_id:
            raise UnsupportedSettingError(
                "unsupported_provider",
                f"Requested stt provider {requested_stt_id!r} is unavailable. "
                f"Configured adapter is {resolved_stt.provider_id!r}; silent substitution is disabled.",
            )
        self._stt = resolved_stt
        self._vad_controller = SharedVADController(
            settings=effective_turntaking,
            vad=self._vad,
            smart_turn=self._smart_turn,
            partials_expected=self._stt.supports_partials,
        )
        # Ticket #3: allow explicitly registered TTS adapters, rejecting missing creds/unknown IDs.
        controls = request.providers.voice_settings
        if controls and requested_tts_id is None:
            raise UnsupportedSettingError("unsupported_provider", "Select a voice engine before tuning it.")
        if requested_tts_id is not None and (requested_tts_id != self._tts.provider_id or controls):
            try:
                if controls:
                    self._tts = build_tts_adapter(requested_tts_id, settings=self._settings, controls=controls)
                else:
                    self._tts = self._tts_factory(requested_tts_id, None)
            except MissingTTSCredentialsError as exc:
                raise UnsupportedSettingError("missing_credentials", str(exc)) from None
            except ValueError as exc:
                raise UnsupportedSettingError("unsupported_provider", str(exc)) from None
        if transport is not None:
            self._transport = transport

        self._dialogue = resolved_dialogue
        # Only bind the server-owned synthetic borrower in acknowledged inbound demos.
        if (request.providers.linked_demo_account and request.providers.simulation_acknowledged
                and self._direction == "inbound"):
            from app.fixtures.emi_cases import EMIFixtureStore
            demo_state = getattr(resolved_dialogue, "state", None)
            if isinstance(getattr(demo_state, "fixture", None), EMIFixtureStore):
                demo_state.verified_alias = demo_state.fixture.borrower_alias
                demo_state.verification_status = "verified"
        self._session_id = candidate_session_id
        self._session_start_ms = self._clock.monotonic_ms()
        self._audio_format = audio_format
        self._mode = request.mode
        self._capabilities = self._build_capabilities()
        self._state = "active"
        # Ticket #6: record authoritative run_kind, approved allowlist, disclosure ack, and warmth.
        self._preset_id = preset_id
        self._approved_providers = preset_approved or (
            self._stt.provider_id,
            self._dialogue.provider_id,
            self._tts.provider_id,
        )
        self._simulation_acknowledged = request.providers.simulation_acknowledged is True
        if self._capabilities.external_egress:
            self._run_kind = "live"
        elif (
            request.mode == "fixture"
            or "fixture" in self._stt.provider_id
            or "scripted" in self._dialogue.provider_id
            or "fixture" in self._tts.provider_id
        ):
            self._run_kind = "fixture"
        else:
            self._run_kind = "local"
        route_key = (
            f"{self._preset_id or 'custom'}:"
            f"{self._stt.provider_id}:{self._dialogue.provider_id}:{self._tts.provider_id}"
        )
        self._session_warmth = self._warmth_tracker.claim_run_warmth(route_key)
        self._turn_speech_end_ms.clear()
        self._generation_tts_events.clear()
        self._processed_end_request_ids.clear()
        self._turns_consumed = 0
        self._duplicate_turns_ignored = 0
        self._active_month = None
        self._last_stage_error = None
        self._stt_billable_ms_total = 0.0
        self._llm_prompt_tokens_total = 0
        self._llm_completion_tokens_total = 0
        self._llm_total_tokens_total = 0
        self._llm_usage_seen = False
        self._tts_char_count_total = 0
        self._last_speech_end_to_first_rendered_ms = None

        event = await self._emit(
            source="orchestrator",
            event_type="session.started",
            playback_generation=0,
            payload={
                "mode": self._mode,
                **({"call_direction": self._direction} if self._direction else {}),
                "preset_id": self._preset_id,
                "run_kind": self._run_kind,
                "run_warmth": self._session_warmth,
                "session_warmth": self._session_warmth,
                "approved_providers": list(self._approved_providers),
                **({"voice_settings": controls} if controls else {}),
                "pricing_version": CATALOG["version"],
                "pricing": {
                    MODELS[mid]["stage"]: MODELS[mid] for mid in self._approved_providers
                    if mid in MODELS and "rate" in MODELS[mid]
                },
                "fixture_id": request.fixture_id,
                "recording_consent": False,
                "audio_transient": True,
                "audio": audio_format.to_payload(),
                "capabilities": self._capabilities.model_dump(),
                "providers": {
                    "stt": self._stt.provider_id,
                    "llm": self._dialogue.provider_id,
                    "tts": self._tts.provider_id,
                    "turn_mode": request.providers.turn_mode,
                },
                "turntaking": self._turntaking_settings.to_payload(vad=self._vad),
                "lookup": self._lookup_coordinator.snapshot_state(),
                "request_id": request.request_id,
                "simulation_disclosure": SIMULATION_DISCLOSURE_TEXT,
                "simulation_disclosure_required": True,
                "simulation_acknowledged": self._simulation_acknowledged,
                "timing_note": TIMING_NOTE_DESCRIPTIVE,
            },
        )
        if self._direction is None and self._mode == "live" and hasattr(self._stt, "prewarm"):
            self._stt_prewarm_task = asyncio.create_task(self._stt.prewarm(audio_format))
        return SessionStartedResult(
            session_id=self._session_id,
            audio_format=audio_format,
            capabilities=self._capabilities,
            event=event,
        )

    async def start_turn(
        self,
        *,
        turn_id: str | None = None,
        request_id: str | None = None,
    ) -> CallEvent:
        self._require_active()
        assert self._session_id is not None and self._audio_format is not None
        if self._active_turn_id is not None:
            raise SessionProtocolError(f"Turn {self._active_turn_id} is already active.")
        # Ticket #6: never reopen an already-consumed turn ID.
        if turn_id is not None and turn_id in self._finalized_turns:
            raise SessionProtocolError(
                f"Turn {turn_id!r} was already finalized and cannot be restarted."
            )

        self._turn_counter += 1
        assigned_turn_id = turn_id or f"turn_{self._turn_counter:04d}"
        self._active_turn_id = assigned_turn_id
        self._turn_audio_frames = 0
        self._turn_audio_samples = 0
        self._turn_first_audio_emitted = False
        # Ticket #2: reset per-turn STT timing and error flags.
        self._turn_start_ms = self._elapsed_ms()
        self._turn_first_partial_ms = None
        self._stt_turn_error = None
        self._turn_backchannel_emitted = False
        # Ticket #8: keep mic open during in-flight lookups and suppress 2s update while caller speaks.
        if self._lookup_coordinator.has_active_lookup:
            self._caller_speaking_for_lookup = True

        stt_start_error: tuple[str, str, bool] | None = None
        try:
            await self._stt.start_turn(self._session_id, assigned_turn_id, self._audio_format)
        except (STTAdapterError, FixtureSTTStreamError) as exc:
            stt_start_error = (exc.code, exc.message, exc.recoverable)
            self._stt_turn_error = {
                "code": exc.code,
                "message": exc.message,
                "recoverable": exc.recoverable,
            }
        event = await self._emit(
            source="orchestrator",
            event_type="turn.started",
            turn_id=assigned_turn_id,
            payload={
                "turn_index": self._turn_counter,
                "request_id": request_id,
            },
        )
        self._turn_started_event_id = event.event_id
        # Ticket #2: surface start error or explicitly unavailable partials on STT stream.
        if stt_start_error is not None:
            code, message, recoverable = stt_start_error
            await self._emit(
                source="stt",
                event_type="error",
                turn_id=assigned_turn_id,
                parent_event_id=event.event_id,
                evidence_type="unavailable",
                payload={
                    "code": code,
                    "message": message,
                    "provider": self._stt.provider_id,
                    "recoverable": recoverable,
                },
            )
        elif not self._stt.supports_partials and self._stt.provider_id not in {
            "noop-local",
            "fixture-stt-local",
        }:
            await self._emit(
                source="stt",
                event_type="stt.partials_unavailable",
                turn_id=assigned_turn_id,
                parent_event_id=event.event_id,
                evidence_type="unavailable",
                payload={
                    "provider": self._stt.provider_id,
                    "partials_available": False,
                    "reason": "provider_or_mode_no_partials",
                },
            )
        return event

    async def push_inbound_audio(self, frame: AudioFrame) -> AudioIngestResult:
        self._require_active()
        assert self._audio_format is not None

        if frame.direction != AudioDirection.INBOUND:
            return AudioIngestResult(
                accepted=False,
                turn_id=self._active_turn_id,
                events=(),
                error_code="invalid_direction",
                error_message="Only inbound audio frames are accepted from the caller.",
            )
        if frame.sequence <= self._last_inbound_seq:
            return AudioIngestResult(
                accepted=False,
                turn_id=self._active_turn_id,
                events=(),
                error_code="non_monotonic_sequence",
                error_message=(
                    f"Inbound frame sequence {frame.sequence} must exceed "
                    f"{self._last_inbound_seq}."
                ),
            )
        if frame.sample_offset < self._inbound_sample_offset:
            return AudioIngestResult(
                accepted=False,
                turn_id=self._active_turn_id,
                events=(),
                error_code="non_monotonic_sample_offset",
                error_message=(
                    f"Inbound sample_offset {frame.sample_offset} must be >= "
                    f"{self._inbound_sample_offset}."
                ),
            )

        emitted: list[CallEvent] = []
        self._last_inbound_seq = frame.sequence
        self._inbound_sample_offset = frame.sample_offset + frame.sample_count

        pre_vad_result = None
        if self._active_turn_id is None:
            if self._turntaking_settings.turn_mode == "shared_vad":
                # Gate turn start on VAD speech onset; keep a ~300 ms pre-speech ring buffer so
                # leading silence never spawns phantom turns, streams silence to STT, or cancels typing sounds.
                pre_vad_result = self._vad.process_frame(
                    frame.payload,
                    sample_rate_hz=self._audio_format.sample_rate_hz,
                )
                if not pre_vad_result.is_speech:
                    self._preroll_frames.append((frame.payload, frame.sample_offset))
                    return AudioIngestResult(accepted=True, turn_id=None, events=())

                # Continuation stitching: if caller resumes before any audio of the just-committed
                # turn has been rendered, cancel speculative LLM/TTS, restore dialogue state, and
                # prepend the prior sentence to this resumed turn.
                if self._just_committed_turn_id is not None and self._just_committed_text:
                    llm_running = self._active_llm_task is not None and not self._active_llm_task.done()
                    tts_pre_audible = (
                        self._just_committed_gen is not None
                        and self._just_committed_gen not in self._first_rendered_generations
                        and self._active_playback_generation == self._just_committed_gen
                    )
                    if (llm_running and self._just_committed_gen is None) or tts_pre_audible:
                        llm_task = self._active_llm_task
                        self._active_llm_task = None
                        if llm_task is not None and not llm_task.done():
                            llm_task.cancel()
                            try:
                                await llm_task
                            except asyncio.CancelledError:
                                pass
                        elif self._just_committed_snapshot is not None:
                            restore_fn = getattr(self._dialogue, "restore_snapshot", None)
                            if callable(restore_fn):
                                restore_fn(self._just_committed_snapshot)
                        if tts_pre_audible and self._just_committed_gen is not None:
                            emitted.append(
                                await self.cancel_playback(
                                    reason="continuation_merged",
                                    playback_generation=self._just_committed_gen,
                                )
                            )
                        self._pending_continuation_prefix = self._just_committed_text
                        self._just_committed_turn_id = None
                        self._just_committed_text = None
                        self._just_committed_snapshot = None
                        self._just_committed_gen = None
                        emitted.append(
                            await self._emit(
                                source="orchestrator",
                                event_type="turntaking.continuation_merged",
                                evidence_type="observed",
                                payload={
                                    "decision": "continuation_merged",
                                    "merged_prefix": sanitize_sensitive_text(
                                        self._pending_continuation_prefix
                                    ),
                                    "reason": "caller_continued_before_first_audio",
                                },
                            )
                        )
            emitted.append(await self.start_turn())

        turn_id = self._active_turn_id
        preroll_to_flush: list[tuple[bytes, int]] = []
        if pre_vad_result is not None and self._preroll_frames:
            preroll_to_flush = list(self._preroll_frames)
            self._preroll_frames.clear()
            for pre_pcm, _ in preroll_to_flush:
                self._turn_audio_frames += 1
                self._turn_audio_samples += len(pre_pcm) // (
                    self._audio_format.sample_width_bytes * self._audio_format.channels
                )

        self._turn_audio_frames += 1
        self._turn_audio_samples += frame.sample_count

        if not self._turn_first_audio_emitted:
            self._turn_first_audio_emitted = True
            emitted.append(
                await self._emit(
                    source="audio",
                    event_type="turn.audio_started",
                    turn_id=turn_id,
                    parent_event_id=self._turn_started_event_id,
                    payload={
                        "direction": "inbound",
                        "frame_sequence": frame.sequence,
                        "sample_offset": frame.sample_offset,
                        "sample_count": frame.sample_count,
                        "sample_rate_hz": self._audio_format.sample_rate_hz,
                        "synthetic": bool(frame.flags & AudioFrameFlags.SYNTHETIC),
                        **({"preroll_frames": len(preroll_to_flush)} if preroll_to_flush else {}),
                    },
                )
            )

        # Ticket #2: isolate STT disconnects/errors and record first partial timing cleanly.
        try:
            partials = []
            if self._stt_turn_error is None:
                for pre_pcm, pre_offset in preroll_to_flush:
                    partials.extend(await self._stt.push_audio(pre_pcm, pre_offset))
                partials.extend(await self._stt.push_audio(frame.payload, frame.sample_offset))
        except (STTAdapterError, FixtureSTTStreamError) as exc:
            self._stt_turn_error = {
                "code": exc.code,
                "message": exc.message,
                "recoverable": exc.recoverable,
            }
            emitted.append(
                await self._emit(
                    source="stt",
                    event_type="error",
                    turn_id=turn_id,
                    parent_event_id=self._turn_started_event_id,
                    evidence_type="unavailable",
                    payload={
                        "code": exc.code,
                        "message": exc.message,
                        "provider": self._stt.provider_id,
                        "recoverable": exc.recoverable,
                    },
                )
            )
            return AudioIngestResult(
                accepted=True,
                turn_id=turn_id,
                events=tuple(emitted),
                error_code=exc.code,
                error_message=exc.message,
            )

        for partial in partials:
            partial_payload: dict[str, Any] = {
                "text": sanitize_sensitive_text(partial.text) if partial.text else None,
                "is_final": False,
                "provider": partial.provider,
            }
            if partial.metadata:
                elapsed_partial = partial.metadata.get("first_partial_ms")
                if self._turn_first_partial_ms is None:
                    self._turn_first_partial_ms = (
                        float(elapsed_partial)
                        if isinstance(elapsed_partial, (int, float))
                        else round(max(0.0, self._elapsed_ms() - self._turn_start_ms), 3)
                    )
                partial_payload["partials_available"] = partial.partials_available
                partial_payload["first_partial_ms"] = self._turn_first_partial_ms
                partial_payload["metadata"] = partial.metadata
            emitted.append(
                await self._emit(
                    source="stt",
                    event_type="stt.partial",
                    turn_id=turn_id,
                    parent_event_id=self._turn_started_event_id,
                    language=partial.language,
                    evidence_type="inferred",
                    payload=partial_payload,
                )
            )

        # Ticket #7: in shared_vad mode, advance local VAD and handle live barge-in vs endpointing.
        if self._turntaking_settings.turn_mode == "shared_vad":
            vad_decision = self._vad_controller.evaluate(
                now_ms=self._elapsed_ms(),
                pcm_s16le=frame.payload,
                vad_result=pre_vad_result,
                sample_rate_hz=self._audio_format.sample_rate_hz,
                transcript=partials[-1].text if partials else None,
                replace_transcript=hasattr(self._stt, "observe_vad"),
            )
            if hasattr(self._stt, "observe_vad") and vad_decision.decision == "wait":
                self._stt.observe_vad(bool(vad_decision.evidence["vad_is_speech"]), vad_decision.silence_elapsed_ms)
            should_emit = (
                vad_decision.decision == "commit_turn"
                or vad_decision.evidence.get("timer_reset")
                or vad_decision.decision != self._last_vad_decision
            )
            self._last_vad_decision = vad_decision.decision
            if should_emit and vad_decision.decision != "idle":
                vad_payload = vad_decision.to_payload()
                vad_payload["transcript"] = sanitize_sensitive_text(
                    str(vad_payload.get("transcript") or "")
                )
                emitted.append(
                    await self._emit(
                        source="orchestrator",
                        event_type="turntaking.decision",
                        turn_id=turn_id,
                        parent_event_id=self._turn_started_event_id,
                        evidence_type="inferred",
                        payload=vad_payload,
                    )
                )
            # Ticket #8: track caller speech during pending lookups so updates never talk over caller.
            if self._lookup_coordinator.has_active_lookup and vad_decision.evidence.get("vad_is_speech"):
                self._caller_speaking_for_lookup = True

            llm_in_flight = self._active_llm_task is not None and not self._active_llm_task.done()
            tts_in_flight = self._active_tts_task is not None and not self._active_tts_task.done()
            playback_active = (
                self._active_playback_generation is not None or llm_in_flight or tts_in_flight
            )
            target_gen = self._active_playback_generation or self._latest_playback_generation
            if playback_active and target_gen > 0 and target_gen not in self._taken_over_generations:
                barge_in = classify_interruption(
                    text=vad_decision.transcript or None,
                    speech_duration_ms=vad_decision.speech_duration_ms,
                    playback_active=True,
                    playback_generation=target_gen,
                    backchannel_max_ms=self._turntaking_settings.backchannel_max_ms,
                    takeover_min_ms=self._turntaking_settings.takeover_min_ms,
                    base_unavailable_signals=self._vad.unavailable_signals,
                )
                if (
                    vad_decision.evidence.get("vad_is_speech")
                    and barge_in.decision == "takeover_stop"
                ):
                    self._taken_over_generations.add(target_gen)
                    emitted.extend(
                        await self.handle_interruption(
                            text=vad_decision.transcript or None,
                            speech_duration_ms=vad_decision.speech_duration_ms,
                            onset_ms=vad_decision.onset_ms,
                        )
                    )
                elif vad_decision.decision == "commit_turn":
                    if barge_in.decision == "backchannel_continue":
                        emitted.extend(
                            await self.handle_interruption(
                                text=vad_decision.transcript or None,
                                speech_duration_ms=vad_decision.speech_duration_ms,
                                onset_ms=vad_decision.onset_ms,
                            )
                        )
                        # Discard transient backchannel turn cleanly without stopping playback.
                        await self._stt.cancel()
                        self._vad_controller.reset_utterance()
                        self._preroll_frames.clear()
                        self._last_vad_decision = None
                        self._active_turn_id = None
                        self._turn_started_event_id = None
                        self._turn_audio_frames = 0
                        self._turn_audio_samples = 0
                        self._turn_first_audio_emitted = False
                        self._turn_first_partial_ms = None
                        self._stt_turn_error = None
                    else:
                        self._taken_over_generations.add(target_gen)
                        emitted.extend(
                            await self.handle_interruption(
                                text=vad_decision.transcript or None,
                                speech_duration_ms=vad_decision.speech_duration_ms,
                                onset_ms=vad_decision.onset_ms,
                            )
                        )
                        committed_events = await self.end_turn(
                            turn_id=turn_id,
                        )
                        emitted.extend(committed_events)
            elif vad_decision.decision == "commit_turn":
                committed_events = await self.end_turn(
                    turn_id=turn_id,
                )
                emitted.extend(committed_events)
            elif (
                not playback_active
                and vad_decision.decision == "wait"
                and not vad_decision.evidence.get("vad_is_speech")
                and vad_decision.speech_duration_ms >= 2200.0
                and vad_decision.silence_elapsed_ms >= 180.0
                and vad_decision.completeness.status != "complete"
                and not self._turn_backchannel_emitted
            ):
                now_ms = self._elapsed_ms()
                if (now_ms - self._last_backchannel_ms) >= 6000.0:
                    self._turn_backchannel_emitted = True
                    self._last_backchannel_ms = now_ms
                    bc_lang = (
                        detect_language(vad_decision.transcript)
                        if vad_decision.transcript
                        else None
                    )
                    emitted.append(
                        await self._emit(
                            source="orchestrator",
                            event_type="agent.backchannel",
                            turn_id=turn_id,
                            parent_event_id=self._turn_started_event_id,
                            language=bc_lang,
                            evidence_type="inferred",
                            payload={
                                "kind": "listening",
                                "speech_duration_ms": round(vad_decision.speech_duration_ms, 1),
                                "silence_elapsed_ms": round(vad_decision.silence_elapsed_ms, 1),
                            },
                        )
                    )

        return AudioIngestResult(accepted=True, turn_id=turn_id, events=tuple(emitted))

    async def submit_text_turn(
        self,
        *,
        text: str,
        turn_id: str | None = None,
        request_id: str | None = None,
        wait_for_audio: bool = False,
    ) -> list[CallEvent]:
        """Accept a finalized text turn directly (used by Ticket #4 EMI flow and tests)."""
        self._require_active()
        # Ticket #6: once-only turn consumption for repeated turn_id or request_id.
        if turn_id is not None and turn_id in self._finalized_turns:
            self._duplicate_turns_ignored += 1
            return []
        if request_id is not None and request_id in self._processed_end_request_ids:
            self._duplicate_turns_ignored += 1
            return []
        emitted: list[CallEvent] = []
        if self._active_turn_id is None:
            emitted.append(await self.start_turn(turn_id=turn_id, request_id=request_id))
        active_turn_id = self._active_turn_id
        emitted.append(
            await self._emit(
                source="client",
                event_type="turn.input_text",
                turn_id=active_turn_id,
                parent_event_id=self._turn_started_event_id,
                # Ticket #4: redact EN/HI/HX OTP/PIN variants before event emission.
                payload={"text": sanitize_sensitive_text(text), "request_id": request_id},
            )
        )
        tail = await self.end_turn(
            turn_id=active_turn_id,
            request_id=request_id,
            text=text,
            wait_for_audio=wait_for_audio,
        )
        emitted.extend(tail)
        return emitted

    async def end_turn(
        self,
        *,
        turn_id: str | None = None,
        request_id: str | None = None,
        text: str | None = None,
        wait_for_audio: bool = False,
    ) -> list[CallEvent]:
        """Finalize the active caller turn and produce one reply + outbound audio stream."""
        self._require_active()
        assert self._session_id is not None and self._audio_format is not None

        emitted: list[CallEvent] = []
        # Ticket #2/#6: idempotent finalization — repeated turn_id or request_id is ignored once.
        if self._active_turn_id is None and turn_id is not None and turn_id in self._finalized_turns:
            self._duplicate_turns_ignored += 1
            return emitted
        if (
            self._active_turn_id is None
            and request_id is not None
            and request_id in self._processed_end_request_ids
        ):
            self._duplicate_turns_ignored += 1
            return emitted
        if turn_id is not None and turn_id in self._finalized_turns:
            self._duplicate_turns_ignored += 1
            return emitted
        if self._active_turn_id is None:
            emitted.append(await self.start_turn(turn_id=turn_id, request_id=request_id))
        elif turn_id is not None and turn_id != self._active_turn_id:
            raise SessionProtocolError(
                f"Requested turn_id {turn_id!r} does not match active turn {self._active_turn_id!r}."
            )

        current_turn_id = self._active_turn_id
        assert current_turn_id is not None
        parent_event_id = self._turn_started_event_id
        frames_count = self._turn_audio_frames
        samples_count = self._turn_audio_samples
        audio_duration_ms = round((samples_count / self._audio_format.sample_rate_hz) * 1000.0, 2)
        first_partial_ms = self._turn_first_partial_ms
        turn_start_ms = self._turn_start_ms
        prior_stt_error = self._stt_turn_error
        turn_warmth = (
            "cold" if self._session_warmth == "cold" and self._turns_consumed == 0 else "warm"
        )

        # Reset active turn fields immediately so transient turn counters cannot leak across turns.
        self._active_turn_id = None
        self._turn_started_event_id = None
        self._turn_audio_frames = 0
        self._turn_audio_samples = 0
        self._turn_first_audio_emitted = False
        self._turn_first_partial_ms = None
        self._stt_turn_error = None
        self._turn_backchannel_emitted = False
        self._vad_controller.reset_utterance()  # Ticket #7: prevent uncommitted partial leaking across turns.
        self._preroll_frames.clear()
        self._last_vad_decision = None
        self._caller_speaking_for_lookup = False  # Ticket #8
        self._finalized_turns.add(current_turn_id)
        if request_id is not None:
            self._processed_end_request_ids.add(request_id)

        turn_ended_event = await self._emit(
            source="orchestrator",
            event_type="turn.ended",
            turn_id=current_turn_id,
            parent_event_id=parent_event_id,
            payload={
                "inbound_frames": frames_count,
                "inbound_samples": samples_count,
                "inbound_duration_ms": audio_duration_ms,
                "request_id": request_id,
                "run_warmth": turn_warmth,
            },
        )
        emitted.append(turn_ended_event)
        speech_end_ms = turn_ended_event.monotonic_offset_ms
        self._turn_speech_end_ms[current_turn_id] = speech_end_ms

        # Ticket #2: handle STT finalization errors without crashing or leaking provider payloads.
        stt_error_event: CallEvent | None = None
        if prior_stt_error is not None:
            final_text = text
            final_language: str | None = None
            final_provider = self._stt.provider_id
            final_partials_available = self._stt.supports_partials
            final_billable_ms = audio_duration_ms
            final_metadata: dict[str, Any] = {
                "disconnected": True,
                "error_code": prior_stt_error["code"],
                "recoverable": prior_stt_error["recoverable"],
            }
        else:
            try:
                stt_result = await self._stt.end_turn()
                final_text = text if text is not None else stt_result.text
                final_language = stt_result.language
                final_provider = stt_result.provider
                if final_text and final_provider in MODELS and MODELS[final_provider]["provider"] != "fixture":
                    final_language = transcript_locale(final_text, final_language)
                final_partials_available = stt_result.partials_available
                final_billable_ms = stt_result.billable_audio_ms
                final_metadata = dict(stt_result.metadata)
                if (
                    self._mode == "live"
                    and self._state == "active"
                    and self._audio_format is not None
                    and hasattr(self._stt, "prewarm")
                ):
                    if self._stt_prewarm_task is not None and not self._stt_prewarm_task.done():
                        self._stt_prewarm_task.cancel()
                    self._stt_prewarm_task = asyncio.create_task(
                        self._stt.prewarm(self._audio_format)
                    )
            except (STTAdapterError, FixtureSTTStreamError) as exc:
                stt_error_event = await self._emit(
                    source="stt",
                    event_type="error",
                    turn_id=current_turn_id,
                    parent_event_id=parent_event_id,
                    evidence_type="unavailable",
                    payload={
                        "code": exc.code,
                        "message": exc.message,
                        "provider": self._stt.provider_id,
                        "recoverable": exc.recoverable,
                    },
                )
                emitted.append(stt_error_event)
                final_text = text
                final_language = None
                final_provider = self._stt.provider_id
                final_partials_available = self._stt.supports_partials
                final_billable_ms = audio_duration_ms
                final_metadata = {
                    "disconnected": True,
                    "error_code": exc.code,
                    "recoverable": exc.recoverable,
                }

        # Stitch any pending continuation prefix captured when caller resumed before first audio.
        if self._pending_continuation_prefix:
            prefix = self._pending_continuation_prefix
            self._pending_continuation_prefix = ""
            if final_text and final_text.strip():
                final_text = f"{prefix} {final_text.strip()}".strip()
            else:
                final_text = prefix
            final_metadata = {**final_metadata, "continuation_merged": True}

        final_evidence: EvidenceType = "observed" if final_text is not None else "unavailable"
        effective_billable_ms = (
            float(final_billable_ms)
            if isinstance(final_billable_ms, (int, float))
            else audio_duration_ms
        )
        self._stt_billable_ms_total = round(self._stt_billable_ms_total + effective_billable_ms, 3)
        # Ticket #4: redact EN/HI/HX OTP/PIN variants before event emission.
        stt_payload: dict[str, Any] = {
            **signals(final_text),
            "text": sanitize_sensitive_text(final_text) if final_text is not None else None,
            "is_final": True,
            "provider": final_provider,
            "partials_available": final_partials_available,
            "billable_audio_ms": final_billable_ms,
            "stt_billable_ms": effective_billable_ms,
            "finalize_ms": round(max(0, self._elapsed_ms() - speech_end_ms), 3),
            "run_warmth": turn_warmth,
            "speech_end_ms": speech_end_ms,
            "metadata": final_metadata,
        }
        if final_provider not in {"noop-local", "fixture-stt-local"}:
            stt_payload["first_partial_ms"] = final_metadata.get(
                "first_partial_ms", first_partial_ms
            )
            stt_payload["final_ms"] = final_metadata.get(
                "final_ms", round(max(0.0, self._elapsed_ms() - turn_start_ms), 3)
            )
        stt_event = await self._emit(
            source="stt",
            event_type="stt.final",
            turn_id=current_turn_id,
            parent_event_id=parent_event_id,
            language=final_language,
            evidence_type=final_evidence,
            payload=stt_payload,
        )
        emitted.append(stt_event)

        # Ticket #6: on STT failure without explicit fallback text, stop cleanly without fabricating a reply.
        if (prior_stt_error is not None or stt_error_event is not None) and text is None:
            err_info = prior_stt_error or {
                "code": str(stt_error_event.payload.get("code", "stt_error")) if stt_error_event else "stt_error",
                "message": str(stt_error_event.payload.get("message", "STT stage failed.")) if stt_error_event else "STT stage failed.",
                "recoverable": True,
            }
            self._last_stage_error = {
                "stage": "stt",
                "code": err_info["code"],
                "message": err_info["message"],
                "provider": final_provider,
                "recoverable": bool(err_info.get("recoverable", True)),
                "fabricated_reply": False,
                "turn_id": current_turn_id,
            }
            return emitted

        # Ignore empty audio finals also on manually committed recognizer turns.
        recognizer = MODELS.get(final_provider, {})
        live_stt = recognizer.get("stage") == "stt" and recognizer.get("provider") != "fixture"
        if text is None and not (final_text or "").strip():
            if self._turntaking_settings.turn_mode == "shared_vad" or live_stt:
                return emitted

        # Ticket #8: when lookup_delay_ms > 0, intercept verified EMI month lookups/corrections
        # strictly before mutating dialogue state so stale results cannot leak into history or tools.
        if self._lookup_coordinator.lookup_delay_ms > 0 and final_text:
            intercepted_month = self._maybe_intercept_lookup_month(final_text)
            if intercepted_month is not None:
                lookup_events = await self.start_lookup(
                    month=intercepted_month,
                    turn_id=current_turn_id,
                    parent_event_id=stt_event.event_id,
                    user_text=final_text,
                    language=final_language or detect_language(final_text),
                )
                emitted.extend(lookup_events)
                return emitted

        # Record pre-turn snapshot for potential continuation stitching if caller resumes before first audio.
        if self._turntaking_settings.turn_mode == "shared_vad" and text is None and final_text:
            snap_fn = getattr(self._dialogue, "get_pre_turn_snapshot", None)
            self._just_committed_turn_id = current_turn_id
            self._just_committed_text = final_text
            self._just_committed_snapshot = snap_fn() if callable(snap_fn) else None
            self._just_committed_gen = None
        else:
            self._just_committed_turn_id = None
            self._just_committed_text = None
            self._just_committed_snapshot = None
            self._just_committed_gen = None

        # Ticket #4/#6/#7: run dialogue in a cancellable task so takeover stops in-flight LLM generation.
        if self._reply_task is not None:
            if not self._reply_task.done():
                self._reply_task.cancel()
                if self._active_tts_task and not self._active_tts_task.done():
                    await self.cancel_playback(reason="superseded_by_new_turn")
            await asyncio.gather(self._reply_task, return_exceptions=True)
            self._reply_task = None
        response = self._complete_dialogue_reply(
            turn_id=current_turn_id,
            parent_event_id=stt_event.event_id,
            user_text=final_text,
            language=final_language,
            turn_warmth=turn_warmth,
            speech_end_ms=speech_end_ms,
            effective_billable_ms=effective_billable_ms,
            request_id=request_id,
            wait_for_audio=wait_for_audio,
        )
        # Keep the websocket receive loop available for microphone frames, acknowledgements
        # and hangup while a streaming model is producing speech.
        if (not wait_for_audio and getattr(self._transport, "concurrent_dialogue", False)
                and isinstance(self._dialogue, EMIChatDialogueAdapter)
                and self._dialogue.supports_streaming):
            self._reply_task = asyncio.create_task(response)
            await asyncio.sleep(0)
        else:
            emitted.extend(await response)
        return emitted

    def _maybe_intercept_lookup_month(self, text: str) -> str | None:
        dialogue_state = getattr(self._dialogue, "state", None)
        if dialogue_state is None:
            return None
        return should_intercept_lookup_month(
            text,
            verification_status=getattr(dialogue_state, "verification_status", None),
            consent_status=getattr(dialogue_state, "consent_status", None),
            pending_action_id=getattr(dialogue_state, "pending_action_id", None),
        )

    def _record_usage(self, raw_usage: Any) -> dict[str, Any]:
        if isinstance(raw_usage, dict) and any(
            isinstance(raw_usage.get(k), int)
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        ):
            p_tok = int(raw_usage.get("prompt_tokens", 0) or 0)
            c_tok = int(raw_usage.get("completion_tokens", 0) or 0)
            t_tok = int(raw_usage.get("total_tokens", p_tok + c_tok) or (p_tok + c_tok))
            self._llm_prompt_tokens_total += p_tok
            self._llm_completion_tokens_total += c_tok
            self._llm_total_tokens_total += t_tok
            self._llm_usage_seen = True
            # Keys omit "token" so secret-key redactors never mask non-secret integer usage counts.
            llm_usage: dict[str, Any] = {
                "prompt": p_tok,
                "cached": min(p_tok, max(0, int(raw_usage.get("cached_tokens") or 0))),
                "complete": raw_usage.get("complete", True),
                "completion": c_tok,
                "total": t_tok,
                "unit": "tokens",
                "usage_source": "provider_reported",
            }
        else:
            llm_usage = {
                "prompt": None,
                "completion": None,
                "total": None,
                "unit": "tokens",
                "usage_source": "unavailable" if self._capabilities.external_egress else "unavailable_offline_fixture",
            }

        return llm_usage

    async def _complete_dialogue_reply(
        self,
        *,
        turn_id: str,
        parent_event_id: str | None,
        user_text: str | None,
        language: str | None,
        turn_warmth: str,
        speech_end_ms: float,
        effective_billable_ms: float,
        request_id: str | None = None,
        wait_for_audio: bool = False,
    ) -> list[CallEvent]:
        """Run dialogue generation, policy checks, tool/reply events, and outbound TTS playback."""
        assert self._session_id is not None
        emitted: list[CallEvent] = []
        current_turn_id = turn_id
        dialogue_started = self._elapsed_ms()

        prefix = ""
        status_spoken = ""
        generation = 0
        stream_task = None
        sentences: asyncio.Queue[str | None] = asyncio.Queue()

        async def speak_tool_status(tool_name: str, status_text: str, lang: str) -> None:
            nonlocal status_spoken, generation, stream_task
            cleaned_status = status_text.strip()
            if stream_task is not None or not cleaned_status:
                return
            emitted.append(
                await self._emit(
                    source="orchestrator",
                    event_type="tool.status",
                    turn_id=current_turn_id,
                    parent_event_id=parent_event_id,
                    language=lang,
                    payload={
                        "tool_name": tool_name,
                        "status_text": cleaned_status,
                    },
                )
            )
            generation = await self._begin_reply_audio(current_turn_id, cleaned_status)
            stream_task = asyncio.create_task(
                self._stream_outbound_audio(
                    turn_id=current_turn_id,
                    parent_event_id=parent_event_id,
                    generation=generation,
                    reply_text=cleaned_status,
                    language=lang,
                    request_id=request_id,
                    run_warmth=turn_warmth,
                    speech_end_ms=speech_end_ms,
                    stt_billable_ms=effective_billable_ms,
                    sentences=sentences,
                    notify_on_queue_wait=True,
                )
            )
            self._active_tts_task = stream_task
            status_spoken = cleaned_status
            self._generation_reply_text[generation] = cleaned_status

        async def speak_prefix(text: str, lang: str) -> None:
            nonlocal prefix, generation, stream_task
            spoken, annotations = extract_speakable_text(text)
            if annotations or not spoken.startswith(prefix) or spoken == prefix:
                return
            if stream_task is None:
                generation = await self._begin_reply_audio(current_turn_id, spoken)
                stream_task = asyncio.create_task(self._stream_outbound_audio(
                    turn_id=current_turn_id, parent_event_id=parent_event_id,
                    generation=generation, reply_text=spoken, language=lang,
                    request_id=request_id, run_warmth=turn_warmth, speech_end_ms=speech_end_ms,
                    stt_billable_ms=effective_billable_ms, sentences=sentences,
                ))
                self._active_tts_task = stream_task
            else:
                sentences.put_nowait(spoken[len(prefix):].strip())
            prefix = spoken
            self._generation_reply_text[generation] = (
                f"{status_spoken} {spoken}".strip() if status_spoken else spoken
            )

        context = DialogueTurnContext(session_id=self._session_id, turn_id=current_turn_id,
                                      user_text=user_text, language=language)
        reply = None
        llm_task = None
        try:
            if isinstance(self._dialogue, EMIChatDialogueAdapter):
                response = self._dialogue.respond(
                    context,
                    on_sentence=speak_prefix,
                    on_tool_call=speak_tool_status,
                )
            else:
                response = self._dialogue.respond(context)
            llm_task = asyncio.create_task(response)
            self._active_llm_task = llm_task
            reply = await llm_task
        except asyncio.CancelledError:
            # Cancelled cleanly by a takeover interruption; do not emit stale reply/audio.
            return emitted
        except (MissingProviderCredentialError, DialogueAPIError) as exc:
            reported = getattr(exc, "usage", None)
            failed_usage = self._record_usage(reported)
            err_code = (
                "missing_provider_credential"
                if isinstance(exc, MissingProviderCredentialError)
                else "dialogue_provider_error"
            )
            self._last_stage_error = {
                "stage": "llm",
                "code": err_code,
                "message": str(exc),
                "provider": self._dialogue.provider_id,
                "recoverable": True,
                "fabricated_reply": False,
                "turn_id": current_turn_id,
            }
            err_event = await self._emit(
                source="llm",
                event_type="error",
                turn_id=current_turn_id,
                parent_event_id=parent_event_id,
                payload={
                    "stage": "llm",
                    "code": err_code,
                    "message": str(exc),
                    "llm_usage": failed_usage,
                    "provider": self._dialogue.provider_id,
                    "recoverable": True,
                    "fabricated_reply": False,
                },
            )
            emitted.append(err_event)
            return emitted
        except Exception as exc:  # noqa: BLE001 — surface recoverable error without leaking secrets
            safe_msg = f"Dialogue stage failed ({type(exc).__name__})."
            self._last_stage_error = {
                "stage": "llm",
                "code": "dialogue_provider_error",
                "message": safe_msg,
                "provider": self._dialogue.provider_id,
                "recoverable": True,
                "fabricated_reply": False,
                "turn_id": current_turn_id,
            }
            err_event = await self._emit(
                source="llm",
                event_type="error",
                turn_id=current_turn_id,
                parent_event_id=parent_event_id,
                payload={
                    "stage": "llm",
                    "code": "dialogue_provider_error",
                    "message": safe_msg,
                    "provider": self._dialogue.provider_id,
                    "recoverable": True,
                    "fabricated_reply": False,
                },
            )
            emitted.append(err_event)
            return emitted
        finally:
            if self._active_llm_task is llm_task:
                self._active_llm_task = None
            if reply is None and stream_task is not None:
                if (llm_task is not None and not llm_task.cancelled()
                        and self._active_playback_generation == generation and self._state == "active"):
                    await self.cancel_playback(reason="dialogue_stream_failed", playback_generation=generation)
                else:
                    stream_task.cancel()
                    await asyncio.gather(stream_task, return_exceptions=True)

        # Ticket #6: record exact single-turn consumption, preserve active_month, and capture usage.
        self._turns_consumed += 1
        effective_active_month = reply.active_month or self._active_month
        if effective_active_month is not None:
            self._active_month = effective_active_month
        llm_usage = self._record_usage(reply.metadata.get("usage"))

        # Ticket #8: backend reply policy gate preventing duplicate-payment or refund guarantees.
        # Also verify unconfirmed demo references strictly when dialogue tracks confirmed state.
        reply_text = reply.text
        dialogue_state = getattr(self._dialogue, "state", None)
        confirmed_ref = reply.metadata.get("confirmed_demo_reference")
        if not isinstance(confirmed_ref, str):
            latest_fn = getattr(dialogue_state, "latest_confirmed_reference", None)
            confirmed_ref = latest_fn() if callable(latest_fn) else None
        raw_violations = validate_reply_policy(reply_text, confirmed_reference=confirmed_ref)
        enforces_ref_check = dialogue_state is not None
        policy_violations = [
            v
            for v in raw_violations
            if enforces_ref_check or v != "unconfirmed_demo_reference"
        ]
        policy_replaced = False
        if policy_violations:
            emitted.append(
                await self._emit(
                    source="policy",
                    event_type="tool.outcome",
                    turn_id=current_turn_id,
                    parent_event_id=parent_event_id,
                    language=reply.language,
                    payload={
                        "tool_name": "reply_policy_gate",
                        "status": "blocked",
                        "guardrail_blocked": True,
                        "reason": "reply_policy_violation",
                        "violations": policy_violations,
                        "active_month": effective_active_month,
                    },
                )
            )
            reply_text = build_safe_fallback_reply(
                reply.language,
                confirmed_reference=confirmed_ref,
            )
            policy_replaced = True

        spoken_text, stripped_annotations = extract_speakable_text(reply_text)
        tts_char_count = len(spoken_text)
        if self._tts.provider_id in MODELS and MODELS[self._tts.provider_id]["provider"] != "fixture":
            tts_char_count = len(speech_text(spoken_text, self._resolve_tts_language(spoken_text, reply.language, self._tts)))

        # Ticket #4: emit each redacted tool outcome / guardrail check as a first-class event.
        for tool_evt in reply.tool_events:
            tool_source: EventSource = "policy" if tool_evt.get("guardrail_blocked") else "llm"
            emitted.append(
                await self._emit(
                    source=tool_source,
                    event_type="tool.outcome",
                    turn_id=current_turn_id,
                    parent_event_id=parent_event_id,
                    language=reply.language,
                    payload=dict(tool_evt),
                )
            )

        reply_metadata = dict(reply.metadata)
        if policy_replaced:
            reply_metadata["policy_violations"] = policy_violations
            reply_metadata["policy_replaced"] = True

        reply_payload: dict[str, Any] = {
            **signals(user_text),
            "text": reply_text,
            "spoken_text": spoken_text,
            "tts_sanitized": bool(stripped_annotations),
            "stripped_annotations": stripped_annotations,
            "provider": reply.provider,
            "prompt_version": reply.prompt_version,
            "dialogue_ms": round(max(0, self._elapsed_ms() - dialogue_started), 3),
            "active_month": effective_active_month,
            "run_warmth": turn_warmth,
            "turn_consumption_count": 1,
            "stt_billable_ms": effective_billable_ms,
            "llm_usage": llm_usage,
            "tts_char_count": tts_char_count,
            "speech_end_ms": speech_end_ms,
            "tool_events": list(reply.tool_events),
            "metadata": reply_metadata,
        }
        # Ticket #4: surface structured EMI fields when supplied without altering canned payloads.
        for key in ("action_id", "confirmed_demo_reference", "active_branch", "verification_status", "consent_status"):
            if key in reply_metadata:
                reply_payload[key] = reply_metadata[key]

        reply_event = await self._emit(
            source="llm",
            event_type="llm.reply_text",
            turn_id=current_turn_id,
            parent_event_id=parent_event_id,
            language=reply.language,
            payload=reply_payload,
        )
        emitted.append(reply_event)

        # Ticket #6: if sanitization left zero speakable text, surface error without invoking TTS.
        if not spoken_text:
            safe_msg = "No caller-facing speakable text remained after stripping internal output."
            self._last_stage_error = {
                "stage": "tts",
                "code": "empty_speakable_text",
                "message": safe_msg,
                "provider": self._tts.provider_id,
                "recoverable": True,
                "fabricated_reply": False,
                "turn_id": current_turn_id,
            }
            emitted.append(
                await self._emit(
                    source="tts",
                    event_type="error",
                    turn_id=current_turn_id,
                    parent_event_id=reply_event.event_id,
                    payload={
                        "stage": "tts",
                        "code": "empty_speakable_text",
                        "message": safe_msg,
                        "provider": self._tts.provider_id,
                        "recoverable": True,
                        "fabricated_reply": False,
                        "stripped_annotations": stripped_annotations,
                    },
                )
            )
            return emitted

        self._tts_char_count_total += tts_char_count

        if stream_task is not None:
            remainder = spoken_text[len(prefix):].strip() if spoken_text.startswith(prefix) else spoken_text
            self._generation_reply_text[generation] = (
                f"{status_spoken} {spoken_text}".strip() if status_spoken else spoken_text
            )
            if remainder:
                sentences.put_nowait(remainder)
            sentences.put_nowait(None)
            if wait_for_audio:
                await stream_task
            return emitted

        generation = await self._begin_reply_audio(current_turn_id, spoken_text)
        task = asyncio.create_task(
            self._stream_outbound_audio(
                turn_id=current_turn_id,
                parent_event_id=reply_event.event_id,
                generation=generation,
                reply_text=spoken_text,
                language=reply.language,
                adapter=self._tts,
                request_id=request_id,
                run_warmth=turn_warmth,
                speech_end_ms=speech_end_ms,
                stt_billable_ms=effective_billable_ms,
                llm_usage=llm_usage,
                tts_sanitized=bool(stripped_annotations),
                stripped_annotations=stripped_annotations,
            )
        )
        self._active_tts_task = task
        if wait_for_audio:
            await task
        return emitted

    async def _begin_reply_audio(self, current_turn_id: str, spoken_text: str) -> int:
        # Cancel any prior in-flight playback before starting a new generation.
        if self._active_tts_task is not None and not self._active_tts_task.done():
            await self.cancel_playback(reason="superseded_by_new_turn")

        self._latest_playback_generation += 1
        generation = self._latest_playback_generation
        if self._just_committed_turn_id == current_turn_id:
            self._just_committed_gen = generation
        self._active_playback_generation = generation
        self._active_playback_turn_id = current_turn_id
        self._generation_turns[generation] = current_turn_id
        self._generation_reply_text[generation] = spoken_text  # Ticket #7
        self._generation_total_samples[generation] = 0  # Ticket #7
        self._min_valid_playback_generation = generation

        self._active_tts_adapter = self._tts  # Ticket #3
        return generation

    async def open_call(self) -> None:
        """Wait for the browser audio sink before sending the first generation."""
        if not self._opening_pending or self._turns_consumed:
            return
        self._opening_pending = False
        from app.adapters.dialogue.chat_stream import OllamaDialogueAdapter
        if isinstance(self._dialogue, OllamaDialogueAdapter):
            self._warmup_task = asyncio.create_task(self._dialogue.preload())
        if self._mode == "live" and self._audio_format is not None and hasattr(self._stt, "prewarm"):
            self._stt_prewarm_task = asyncio.create_task(self._stt.prewarm(self._audio_format))
        from app.adapters.dialogue.prompts.emi_support import CALL_OPENINGS, PROMPT_VERSION

        text = CALL_OPENINGS[self._direction]
        await self.synthesize_reply(text=text, language="en-IN")
        turn_id = self._active_playback_turn_id
        state = getattr(self._dialogue, "state", None)
        if state is not None:
            state.call_direction = self._direction
            state.record_delivered_turn(role="assistant", text=text, turn_id=turn_id, language="en-IN")
        await self._emit(
            source="orchestrator", event_type="llm.reply_text", turn_id=turn_id,
            playback_generation=self._active_playback_generation, language="en-IN",
            payload={"text": text, "active_branch": "opening", "prompt_version": PROMPT_VERSION,
                     "call_direction": self._direction},
        )

    # Ticket #3: direct operator-supplied synthetic reply synthesis through the same CA01 stream.
    async def synthesize_reply(
        self,
        *,
        text: str,
        language: str | None = None,
        provider: str | None = None,
        voice: str | None = None,
        request_id: str | None = None,
        wait_for_audio: bool = False,
    ) -> list[CallEvent]:
        """Synthesize an operator-supplied reply directly through the active playback queue."""
        self._require_active()
        cleaned = text.strip()
        if not cleaned:
            return [
                await self._emit(
                    source="tts",
                    event_type="error",
                    turn_id=self._active_turn_id,
                    payload={
                        "code": "invalid_tts_text",
                        "message": "Synthesis text cannot be empty.",
                        "recoverable": True,
                        "request_id": request_id,
                    },
                )
            ]

        target_provider = provider or self._tts.provider_id
        if target_provider == self._tts.provider_id and (voice is None or voice == self._tts.voice_id):
            adapter: TTSAdapter = self._tts
        else:
            try:
                adapter = self._tts_factory(target_provider, voice)
            except MissingTTSCredentialsError as exc:
                return [
                    await self._emit(
                        source="tts",
                        event_type="error",
                        turn_id=self._active_turn_id,
                        language=language,
                        payload={
                            "code": exc.code,
                            "provider": target_provider,
                            "model": self._settings.sarvam_tts_model,
                            "message": str(exc),
                            "recoverable": True,
                            "mistral_authorizes_sarvam": False,
                            "request_id": request_id,
                        },
                    )
                ]
            except ValueError as exc:
                return [
                    await self._emit(
                        source="tts",
                        event_type="error",
                        turn_id=self._active_turn_id,
                        language=language,
                        payload={
                            "code": "invalid_tts_request",
                            "provider": target_provider,
                            "message": str(exc),
                            "recoverable": True,
                            "request_id": request_id,
                        },
                    )
                ]

        if self._active_tts_task is not None and not self._active_tts_task.done():
            await self.cancel_playback(reason="superseded_by_new_reply")

        self._turn_counter += 1
        synthesis_turn_id = f"turn_{self._turn_counter:04d}"
        self._latest_playback_generation += 1
        generation = self._latest_playback_generation
        self._active_playback_generation = generation
        self._active_playback_turn_id = synthesis_turn_id
        self._generation_turns[generation] = synthesis_turn_id
        self._generation_reply_text[generation] = cleaned  # Ticket #7
        self._generation_total_samples[generation] = 0  # Ticket #7
        self._min_valid_playback_generation = generation
        self._active_tts_adapter = adapter

        task = asyncio.create_task(
            self._stream_outbound_audio(
                turn_id=synthesis_turn_id,
                parent_event_id=None,
                generation=generation,
                reply_text=cleaned,
                language=language,
                adapter=adapter,
                request_id=request_id,
            )
        )
        self._active_tts_task = task
        if wait_for_audio:
            await task
            return [e for e in self.event_bus.history if e.playback_generation == generation]
        return []

    @staticmethod
    def _resolve_tts_language(piece: str, language: str | None, adapter: TTSAdapter) -> str | None:
        if any("\u0900" <= ch <= "\u097f" for ch in piece):
            return "hi-IN"
        if (
            adapter.provider_id in MODELS
            and MODELS[adapter.provider_id]["provider"] == "local"
            and (language or "").lower() in {"hi", "hi-in", "hi-latn"}
            and detect_language(piece) == "en-IN"
        ):
            return "en-IN"
        return language

    async def _stream_outbound_audio(
        self,
        *,
        turn_id: str,
        parent_event_id: str | None,
        generation: int,
        reply_text: str,
        language: str | None,
        adapter: TTSAdapter | None = None,
        request_id: str | None = None,
        run_warmth: str | None = None,  # Ticket #6
        speech_end_ms: float | None = None,  # Ticket #6
        stt_billable_ms: float | None = None,  # Ticket #6
        llm_usage: dict[str, Any] | None = None,  # Ticket #6
        tts_sanitized: bool = False,  # Ticket #6
        stripped_annotations: list[str] | None = None,  # Ticket #6
        sentences: asyncio.Queue[str | None] | None = None,
        notify_on_queue_wait: bool = False,
    ) -> None:
        assert self._audio_format is not None
        active_adapter = adapter or self._tts
        sample_format = format_sample_spec(
            self._audio_format.encoding,
            self._audio_format.channels,
            self._audio_format.sample_rate_hz,
        )
        model_id = str(getattr(active_adapter, "model_id", active_adapter.voice_id))
        voice_id = active_adapter.voice_id
        def prepare_piece(piece: str) -> tuple[str, str | None]:
            piece_lang = self._resolve_tts_language(piece, language, active_adapter)
            if active_adapter.provider_id in MODELS and MODELS[active_adapter.provider_id]["provider"] != "fixture":
                return speech_text(piece, piece_lang), piece_lang
            return piece, piece_lang

        first_input, first_lang = prepare_piece(reply_text)
        char_count = len(first_input)
        request_ms = self._elapsed_ms()
        effective_warmth = run_warmth or self._session_warmth
        tts_meta: dict[str, Any] = {
            "provider": active_adapter.provider_id,
            "model": model_id,
            "voice": voice_id,
            "char_count": char_count,
            "tts_char_count": char_count,
            "sample_format": sample_format,
            "language": language,
            "request_ms": request_ms,
            "first_audio_received_ms": None,
            "ttfa_ms": None,
            "completed_receive_ms": None,
            "first_rendered_ms": None,
            "run_warmth": effective_warmth,
            "speech_end_ms": speech_end_ms,
            "stt_billable_ms": stt_billable_ms,
            "llm_usage": llm_usage,
            "spoken_text": reply_text,
            "tts_sanitized": tts_sanitized,
            "stripped_annotations": list(stripped_annotations or []),
        }
        self._generation_tts_meta[generation] = tts_meta

        sample_offset = 0
        frames_sent = 0
        first_chunk_seen = False
        requested_event_id: str | None = None
        started_event_id: str | None = None

        try:
            # Ticket #3/#6: timestamp request start and record sanitized spoken text & usage.
            requested_event = await self._emit(
                source="tts",
                event_type="tts.requested",
                turn_id=turn_id,
                parent_event_id=parent_event_id,
                playback_generation=generation,
                language=language,
                payload={
                    "provider": active_adapter.provider_id,
                    "model": model_id,
                    "voice": voice_id,
                    "char_count": char_count,
                    "tts_char_count": char_count,
                    "spoken_text": reply_text,
                    **({"streaming_reply": True} if sentences is not None else {}),
                    "tts_sanitized": tts_sanitized,
                    "stripped_annotations": list(stripped_annotations or []),
                    "run_warmth": effective_warmth,
                    "speech_end_ms": speech_end_ms,
                    "stt_billable_ms": stt_billable_ms,
                    "llm_usage": llm_usage,
                    "sample_format": sample_format,
                    "request_ms": request_ms,
                    "request_id": request_id,
                    "audio": self._audio_format.to_payload(),
                },
            )
            requested_event_id = requested_event.event_id
            self._generation_tts_events[generation] = (requested_event_id, None)

            async def chunks():
                nonlocal char_count, requested_event_id
                from dataclasses import replace

                synthesis_input = first_input
                synthesis_lang = first_lang
                while True:
                    final_frame = None
                    async for frame in active_adapter.synthesize(
                        synthesis_input, self._audio_format, language=synthesis_lang
                    ):
                        if sentences is not None and frame.is_final:
                            final_frame = frame
                        else:
                            yield frame
                    if sentences is None:
                        return
                    if notify_on_queue_wait and sentences.empty():
                        await self._emit(
                            source="orchestrator",
                            event_type="tool.typing",
                            turn_id=turn_id,
                            parent_event_id=requested_event_id,
                            playback_generation=generation,
                            language=language,
                            payload={"waiting_for_reply": True},
                        )
                    piece = await sentences.get()
                    if final_frame is not None:
                        yield replace(final_frame, is_final=piece is None)
                    if piece is None:
                        return
                    synthesis_input, synthesis_lang = prepare_piece(piece)
                    char_count += len(synthesis_input)
                    tts_meta.update(char_count=char_count, tts_char_count=char_count,
                                    spoken_text=self._generation_reply_text[generation])
                    event = await self._emit(
                        source="tts", event_type="tts.requested", turn_id=turn_id,
                        parent_event_id=requested_event_id, playback_generation=generation,
                        language=synthesis_lang, payload={"provider": active_adapter.provider_id,
                            "model": model_id, "voice": voice_id, "spoken_text": piece, "streaming_reply": True,
                            "char_count": len(synthesis_input), "tts_char_count": len(synthesis_input),
                            "request_id": request_id, "request_ms": self._elapsed_ms()},
                    )
                    requested_event_id = event.event_id

            async for chunk in chunks():
                if (
                    self._state != "active"
                    or generation in self._cancelled_generations
                    or generation < self._min_valid_playback_generation
                ):
                    break
                if not chunk.pcm_bytes:
                    continue

                if not first_chunk_seen:
                    first_chunk_seen = True
                    first_received_ms = self._elapsed_ms()
                    ttfa_ms = round(max(0.0, first_received_ms - request_ms), 3)
                    chunk_meta = chunk.metadata or {}
                    model_id = str(chunk_meta.get("model", model_id))
                    voice_id = str(chunk.voice or chunk_meta.get("voice", voice_id))
                    sample_format = str(chunk_meta.get("sample_format", sample_format))
                    tts_meta.update(
                        {
                            "model": model_id,
                            "voice": voice_id,
                            "sample_format": sample_format,
                            "first_audio_received_ms": first_received_ms,
                            "ttfa_ms": ttfa_ms,
                        }
                    )
                    first_chunk_samples = len(chunk.pcm_bytes) // (
                        self._audio_format.sample_width_bytes * self._audio_format.channels
                    )
                    first_recv_event = await self._emit(
                        source="tts",
                        event_type="tts.first_audio_received",
                        turn_id=turn_id,
                        parent_event_id=requested_event_id,
                        playback_generation=generation,
                        language=language,
                        payload={
                            "provider": active_adapter.provider_id,
                            "model": model_id,
                            "voice": voice_id,
                            "char_count": char_count,
                            "sample_format": sample_format,
                            "codec": chunk_meta.get("codec", "pcm_s16le"),
                            "language_code": chunk_meta.get("language_code", language),
                            "request_ms": request_ms,
                            "first_audio_received_ms": first_received_ms,
                            "ttfa_ms": ttfa_ms,
                            "first_chunk_bytes": len(chunk.pcm_bytes),
                            "first_chunk_samples": first_chunk_samples,
                        },
                    )
                    started_event = await self._emit(
                        source="tts",
                        event_type="tts.audio_started",
                        turn_id=turn_id,
                        parent_event_id=first_recv_event.event_id,
                        playback_generation=generation,
                        language=language,
                        payload={
                            "provider": active_adapter.provider_id,
                            "model": model_id,
                            "voice": voice_id,
                            "char_count": char_count,
                            "sample_format": sample_format,
                            "request_ms": request_ms,
                            "first_audio_received_ms": first_received_ms,
                            "ttfa_ms": ttfa_ms,
                            "audio": self._audio_format.to_payload(),
                        },
                    )
                    started_event_id = started_event.event_id
                    self._generation_tts_events[generation] = (requested_event_id, started_event_id)

                self._outbound_seq += 1
                flags = AudioFrameFlags.NONE
                if chunk.is_synthetic:
                    flags |= AudioFrameFlags.SYNTHETIC
                if chunk.is_final:
                    flags |= AudioFrameFlags.END_OF_STREAM

                frame = AudioFrame(
                    direction=AudioDirection.OUTBOUND,
                    sequence=self._outbound_seq,
                    playback_generation=generation,
                    sample_offset=sample_offset,
                    payload=chunk.pcm_bytes,
                    flags=flags,
                )
                sample_offset += frame.sample_count
                frames_sent += 1
                self._generation_total_samples[generation] = sample_offset  # Ticket #7

                if self._transport is not None:
                    raw = encode_audio_frame(
                        frame,
                        sample_alignment_bytes=self._audio_format.sample_width_bytes
                        * self._audio_format.channels,
                    )
                    await self._transport.send_audio_frame(raw)

                if self._settings.chunk_pacing_ms > 0:
                    await asyncio.sleep(self._settings.chunk_pacing_ms / 1000.0)
                else:
                    await asyncio.sleep(0)

            if (
                self._state == "active"
                and generation not in self._cancelled_generations
                and generation >= self._min_valid_playback_generation
            ):
                completed_receive_ms = self._elapsed_ms()
                tts_meta["completed_receive_ms"] = completed_receive_ms
                self._generation_tts_completed.add(generation)  # Ticket #7
                duration_ms = round((sample_offset / self._audio_format.sample_rate_hz) * 1000.0, 2)
                await self._emit(
                    source="tts",
                    event_type="tts.audio_completed",
                    turn_id=turn_id,
                    parent_event_id=started_event_id or requested_event_id or parent_event_id,
                    playback_generation=generation,
                    language=language,
                    payload={
                        "provider": active_adapter.provider_id,
                        "model": model_id,
                        "voice": voice_id,
                        "char_count": char_count,
                        "tts_char_count": char_count,
                        "run_warmth": effective_warmth,
                        "speech_end_ms": speech_end_ms,
                        "stt_billable_ms": stt_billable_ms,
                        "llm_usage": llm_usage,
                        "sample_format": sample_format,
                        "request_ms": request_ms,
                        "first_audio_received_ms": tts_meta["first_audio_received_ms"],
                        "ttfa_ms": tts_meta["ttfa_ms"],
                        "completed_receive_ms": completed_receive_ms,
                        "frames_sent": frames_sent,
                        "total_samples": sample_offset,
                        "duration_ms": duration_ms,
                    },
                )
        except asyncio.CancelledError:
            raise
        except MissingTTSCredentialsError as exc:
            if self._active_playback_generation == generation:
                self._active_playback_generation = None
                self._active_playback_turn_id = None
            self._last_stage_error = {
                "stage": "tts",
                "code": exc.code,
                "message": str(exc),
                "provider": active_adapter.provider_id,
                "recoverable": True,
                "fabricated_reply": False,
                "turn_id": turn_id,
            }
            if self._state == "active":
                await self._emit(
                    source="tts",
                    event_type="error",
                    turn_id=turn_id,
                    parent_event_id=requested_event_id or parent_event_id,
                    playback_generation=generation,
                    payload={
                        "stage": "tts",
                        "code": exc.code,
                        "provider": active_adapter.provider_id,
                        "model": model_id,
                        "message": str(exc),
                        "recoverable": True,
                        "fabricated_reply": False,
                        "mistral_authorizes_sarvam": False,
                    },
                )
        except TTSSynthesisError as exc:
            if self._active_playback_generation == generation:
                self._active_playback_generation = None
                self._active_playback_turn_id = None
            self._last_stage_error = {
                "stage": "tts",
                "code": exc.code,
                "message": str(exc),
                "provider": active_adapter.provider_id,
                "recoverable": exc.retryable,
                "fabricated_reply": False,
                "turn_id": turn_id,
            }
            if self._state == "active":
                await self._emit(
                    source="tts",
                    event_type="error",
                    turn_id=turn_id,
                    parent_event_id=started_event_id or requested_event_id or parent_event_id,
                    playback_generation=generation,
                    payload={
                        "stage": "tts",
                        "code": exc.code,
                        "provider": active_adapter.provider_id,
                        "model": model_id,
                        "message": str(exc),
                        "recoverable": exc.retryable,
                        "fabricated_reply": False,
                        "status_code": exc.status_code,
                        "frames_sent_before_error": frames_sent,
                        "samples_sent_before_error": sample_offset,
                    },
                )
        except Exception as exc:  # noqa: BLE001 — surface adapter failure without leaking raw payloads
            if self._active_playback_generation == generation:
                self._active_playback_generation = None
                self._active_playback_turn_id = None
            safe_msg = f"Synthesis failed ({type(exc).__name__})."
            self._last_stage_error = {
                "stage": "tts",
                "code": "tts_synthesis_failed",
                "message": safe_msg,
                "provider": active_adapter.provider_id,
                "recoverable": True,
                "fabricated_reply": False,
                "turn_id": turn_id,
            }
            if self._state == "active":
                await self._emit(
                    source="tts",
                    event_type="error",
                    turn_id=turn_id,
                    parent_event_id=started_event_id or requested_event_id or parent_event_id,
                    playback_generation=generation,
                    payload={
                        "stage": "tts",
                        "code": "tts_synthesis_failed",
                        "provider": active_adapter.provider_id,
                        "model": model_id,
                        "message": safe_msg,
                        "recoverable": True,
                        "fabricated_reply": False,
                        "frames_sent_before_error": frames_sent,
                        "samples_sent_before_error": sample_offset,
                    },
                )
        finally:
            if self._active_tts_adapter is active_adapter and self._active_playback_generation != generation:
                self._active_tts_adapter = None

    async def await_active_audio(self) -> None:
        """Await any currently running outbound audio stream (used by tests and drivers)."""
        task = self._active_tts_task
        if task is not None and not task.done():
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def acknowledge_playback(self, ack: PlaybackAckRequest) -> list[CallEvent]:
        """Record browser/driver rendered playback position, ignoring stale generations."""
        self._require_active()
        assert self._audio_format is not None

        if ack.playback_generation in self._cancelled_generations or (
            ack.playback_generation < self._min_valid_playback_generation
        ):
            return []

        if ack.total_rendered_samples > self._last_rendered_sample_total:
            self._last_rendered_sample_total = ack.total_rendered_samples
        # Ticket #3: track latest rendered sample offset per generation for cancellation reporting.
        prev_offset = self._generation_rendered_offsets.get(ack.playback_generation, 0)
        if ack.rendered_sample_offset > prev_offset:
            self._generation_rendered_offsets[ack.playback_generation] = ack.rendered_sample_offset

        rendered_ms = round(
            (ack.rendered_sample_offset / self._audio_format.sample_rate_hz) * 1000.0, 2
        )
        total_rendered_ms = round(
            (ack.total_rendered_samples / self._audio_format.sample_rate_hz) * 1000.0, 2
        )
        tts_meta = self._generation_tts_meta.get(ack.playback_generation, {})
        now_ms = self._elapsed_ms()
        request_ms = tts_meta.get("request_ms")
        first_received_ms = tts_meta.get("first_audio_received_ms")
        # Always attribute playback events to the generation's originating turn and TTS parent.
        turn_id = (
            self._generation_turns.get(ack.playback_generation)
            or ack.turn_id
            or self._active_playback_turn_id
        )
        tts_req_id, tts_start_id = self._generation_tts_events.get(
            ack.playback_generation, (None, None)
        )
        playback_parent_id = tts_start_id or tts_req_id
        speech_end_ms = tts_meta.get("speech_end_ms")
        if speech_end_ms is None and turn_id is not None:
            speech_end_ms = self._turn_speech_end_ms.get(turn_id)
        payload = {
            "rendered_sample_offset": ack.rendered_sample_offset,
            "total_rendered_samples": ack.total_rendered_samples,
            "rendered_ms": rendered_ms,
            "total_rendered_ms": total_rendered_ms,
            "client_monotonic_ms": ack.client_monotonic_ms,
            "request_ms": request_ms,
            "first_audio_received_ms": first_received_ms,
            "speech_end_ms": speech_end_ms,
            "run_warmth": tts_meta.get("run_warmth", self._session_warmth),
            "stt_billable_ms": tts_meta.get("stt_billable_ms"),
            "llm_usage": tts_meta.get("llm_usage"),
            "tts_char_count": tts_meta.get("tts_char_count"),
            "timing_note": TIMING_NOTE_DESCRIPTIVE,
        }
        emitted: list[CallEvent] = []
        emitted_milestone = False

        if ack.first_rendered and ack.playback_generation not in self._first_rendered_generations:
            self._first_rendered_generations.add(ack.playback_generation)
            if ack.playback_generation == self._just_committed_gen:
                # Caller has heard the assistant begin replying; future speech is a normal interruption/turn.
                self._just_committed_turn_id = None
                self._just_committed_text = None
                self._just_committed_snapshot = None
                self._just_committed_gen = None
            tts_meta["first_rendered_ms"] = now_ms
            receive_to_render_ms = (
                round(max(0.0, now_ms - first_received_ms), 3)
                if isinstance(first_received_ms, (int, float))
                else None
            )
            request_to_render_ms = (
                round(max(0.0, now_ms - request_ms), 3)
                if isinstance(request_ms, (int, float))
                else None
            )
            speech_end_to_first_rendered_ms = (
                round(max(0.0, now_ms - speech_end_ms), 3)
                if isinstance(speech_end_ms, (int, float))
                else None
            )
            tts_meta["receive_to_render_ms"] = receive_to_render_ms
            tts_meta["request_to_render_ms"] = request_to_render_ms
            tts_meta["speech_end_to_first_rendered_audio_ms"] = speech_end_to_first_rendered_ms
            if speech_end_to_first_rendered_ms is not None:
                self._last_speech_end_to_first_rendered_ms = speech_end_to_first_rendered_ms
                self._ordinary_latencies_ms.append(speech_end_to_first_rendered_ms)  # Ticket #7
            emitted_milestone = True
            emitted.append(
                await self._emit(
                    source="playback",
                    event_type="playback.started",
                    turn_id=turn_id,
                    parent_event_id=playback_parent_id,
                    playback_generation=ack.playback_generation,
                    payload={
                        **payload,
                        "first_rendered_ms": now_ms,
                        "receive_to_render_ms": receive_to_render_ms,
                        "request_to_render_ms": request_to_render_ms,
                        "speech_end_to_first_rendered_audio_ms": speech_end_to_first_rendered_ms,
                    },
                )
            )
        if ack.is_complete and ack.playback_generation not in self._completed_generations:
            self._completed_generations.add(ack.playback_generation)
            emitted_milestone = True
            emitted.append(
                await self._emit(
                    source="playback",
                    event_type="playback.completed",
                    turn_id=turn_id,
                    parent_event_id=playback_parent_id,
                    playback_generation=ack.playback_generation,
                    payload={
                        **payload,
                        "first_rendered_ms": tts_meta.get("first_rendered_ms"),
                        "final_rendered_ms": now_ms,
                        "receive_to_render_ms": tts_meta.get("receive_to_render_ms"),
                        "request_to_render_ms": tts_meta.get("request_to_render_ms"),
                        "speech_end_to_first_rendered_audio_ms": tts_meta.get(
                            "speech_end_to_first_rendered_audio_ms"
                        ),
                    },
                )
            )
        if not emitted_milestone:
            emitted.append(
                await self._emit(
                    source="playback",
                    event_type="playback.progress",
                    turn_id=turn_id,
                    parent_event_id=playback_parent_id,
                    playback_generation=ack.playback_generation,
                    payload=payload,
                )
            )

        if ack.is_complete and self._active_playback_generation == ack.playback_generation:
            self._active_playback_generation = None
            self._active_playback_turn_id = None
        if ack.is_complete and ack.playback_generation in self._slow_update_generations:
            self._lookup_coordinator.mark_update_playback_completed(ack.playback_generation)
        return emitted

    async def cancel_playback(
        self,
        *,
        request_id: str | None = None,
        reason: str = "operator_cancel",
        playback_generation: int | None = None,
    ) -> CallEvent:
        """Cancel active outbound audio and retire the generation so late frames are dropped."""
        self._require_active()

        target_gen = (
            playback_generation
            if playback_generation is not None
            else (self._active_playback_generation or self._latest_playback_generation)
        )
        if target_gen > 0:
            self._cancelled_generations.add(target_gen)
            if target_gen >= self._min_valid_playback_generation:
                self._min_valid_playback_generation = target_gen + 1
            if target_gen in self._slow_update_generations:
                self._lookup_coordinator.mark_update_playback_stopped(target_gen)

        turn_id = self._generation_turns.get(target_gen) or self._active_playback_turn_id
        active_adapter = self._active_tts_adapter  # Ticket #3
        self._active_playback_generation = None
        self._active_playback_turn_id = None
        self._active_tts_adapter = None

        if active_adapter is not None and active_adapter is not self._tts:
            await active_adapter.cancel()
        await self._tts.cancel()
        task = self._active_tts_task
        self._active_tts_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        tts_meta = self._generation_tts_meta.get(target_gen, {})
        final_rendered_offset = self._generation_rendered_offsets.get(target_gen, 0)
        final_rendered_ms = (
            round((final_rendered_offset / self._audio_format.sample_rate_hz) * 1000.0, 2)
            if self._audio_format is not None
            else 0.0
        )
        return await self._emit(
            source="playback",
            event_type="playback.cancelled",
            turn_id=turn_id,
            playback_generation=target_gen,
            payload={
                "cancelled_generation": target_gen,
                "min_valid_generation": self._min_valid_playback_generation,
                "reason": reason,
                "request_id": request_id,
                "final_rendered_sample_offset": final_rendered_offset,
                "final_rendered_ms": final_rendered_ms,
                "cancelled_at_ms": self._elapsed_ms(),
                "request_ms": tts_meta.get("request_ms"),
                "first_audio_received_ms": tts_meta.get("first_audio_received_ms"),
                "first_rendered_ms": tts_meta.get("first_rendered_ms"),
            },
        )

    async def sync_clock(self, *, client_monotonic_ms: float, sync_id: str) -> CallEvent:
        self._require_active()
        return await self._emit(
            source="orchestrator",
            event_type="clock.synced",
            payload={
                "sync_id": sync_id,
                "client_monotonic_ms": client_monotonic_ms,
                "server_monotonic_ms": round(self._clock.monotonic_ms(), 3),
                "server_offset_ms": self._elapsed_ms(),
            },
        )

    # Ticket #7: live turn-taking config update persisted with config_generation bump.
    async def update_turntaking_config(
        self,
        *,
        complete_silence_ms: int | None = None,
        unfinished_silence_ms: int | None = None,
        backchannel_max_ms: int | None = None,
        request_id: str | None = None,
    ) -> CallEvent:
        self._require_active()
        now_ms = self._elapsed_ms()
        updated = self._vad_controller.update_settings(
            complete_silence_ms=complete_silence_ms,
            unfinished_silence_ms=unfinished_silence_ms,
            backchannel_max_ms=backchannel_max_ms,
            takeover_min_ms=backchannel_max_ms,
            effective_ms=now_ms,
        )
        self._turntaking_settings = updated
        self._config_generation += 1
        return await self._emit(
            source="orchestrator",
            event_type="turntaking.config_updated",
            payload={
                "turntaking": updated.to_payload(vad=self._vad),
                "effective_ms": now_ms,
                "config_generation": self._config_generation,
                "request_id": request_id,
            },
        )

    # Ticket #7: evaluate one shared VAD/endpointing step using the active clock & emit CallEvent.
    async def evaluate_vad_step(
        self,
        *,
        is_speech: bool | None = None,
        pcm_s16le: bytes | None = None,
        transcript: str | None = None,
        duration_ms: float = 0.0,
        commit_on_endpoint: bool = True,
        request_id: str | None = None,
    ) -> list[CallEvent]:
        self._require_active()
        assert self._audio_format is not None
        now_ms = self._elapsed_ms()
        decision = self._vad_controller.evaluate(
            now_ms=now_ms,
            pcm_s16le=pcm_s16le,
            is_speech=is_speech,
            transcript=transcript,
            frame_duration_ms=duration_ms,
            sample_rate_hz=self._audio_format.sample_rate_hz,
        )
        self._last_vad_decision = decision.decision
        payload = decision.to_payload()
        payload["transcript"] = sanitize_sensitive_text(str(payload.get("transcript") or ""))
        payload["request_id"] = request_id
        payload["turn_mode"] = self._turntaking_settings.turn_mode

        emitted: list[CallEvent] = []
        decision_event = await self._emit(
            source="orchestrator",
            event_type="turntaking.decision",
            turn_id=self._active_turn_id,
            parent_event_id=self._turn_started_event_id,
            evidence_type="inferred",
            payload=payload,
        )
        emitted.append(decision_event)

        if commit_on_endpoint and decision.decision == "commit_turn":
            committed = await self.end_turn(
                turn_id=self._active_turn_id,
                request_id=request_id,
                text=decision.transcript or None,
            )
            emitted.extend(committed)
        return emitted

    # Ticket #7: classify interruption during playback; cancel LLM/TTS & truncate unheard tail on takeover.
    async def handle_interruption(
        self,
        *,
        text: str | None = None,
        speech_duration_ms: float,
        onset_ms: float | None = None,
        rendered_sample_offset: int | None = None,
        total_samples: int | None = None,
        alignment_available: bool = True,
        expected_label: str | None = None,
        language_code: str | None = None,
        request_id: str | None = None,
    ) -> list[CallEvent]:
        self._require_active()
        now_ms = self._elapsed_ms()
        effective_onset_ms = round(now_ms if onset_ms is None else max(0.0, float(onset_ms)), 3)
        active_gen = self._active_playback_generation
        llm_in_flight = self._active_llm_task is not None and not self._active_llm_task.done()
        tts_in_flight = self._active_tts_task is not None and not self._active_tts_task.done()
        playback_active = active_gen is not None or llm_in_flight or tts_in_flight
        target_gen = active_gen if active_gen is not None else self._latest_playback_generation
        turn_id = self._generation_turns.get(target_gen) or self._active_playback_turn_id

        safe_text = sanitize_sensitive_text((text or "").strip())
        classification = classify_interruption(
            text=text,
            speech_duration_ms=speech_duration_ms,
            playback_active=playback_active,
            playback_generation=active_gen,
            backchannel_max_ms=self._turntaking_settings.backchannel_max_ms,
            takeover_min_ms=self._turntaking_settings.takeover_min_ms,
            base_unavailable_signals=self._vad.unavailable_signals,
        )

        emitted: list[CallEvent] = []
        cls_dict = classification.to_dict()
        cls_dict["transcript"] = safe_text
        if cls_dict.get("matched_cue") is not None:
            cls_dict["matched_cue"] = sanitize_sensitive_text(str(cls_dict["matched_cue"]))
        if isinstance(cls_dict.get("evidence"), dict) and cls_dict["evidence"].get("matched_cue") is not None:
            cls_dict["evidence"]["matched_cue"] = sanitize_sensitive_text(
                str(cls_dict["evidence"]["matched_cue"])
            )
        eval_payload = {
            **cls_dict,
            "onset_ms": effective_onset_ms,
            "playback_stop_ms": None,
            "onset_to_stop_ms": None,
            "signal_source": self._vad.signal_source,
            "request_id": request_id,
            "llm_in_flight": llm_in_flight,
            "tts_in_flight": tts_in_flight,
        }
        eval_event = await self._emit(
            source="orchestrator",
            event_type="interruption.evaluated",
            turn_id=turn_id,
            playback_generation=target_gen,
            evidence_type="inferred",
            payload=eval_payload,
        )
        emitted.append(eval_event)

        if classification.decision == "backchannel_continue":
            self._ack_count += 1
            bc_event = await self._emit(
                source="orchestrator",
                event_type="interruption.backchannel",
                turn_id=turn_id,
                parent_event_id=eval_event.event_id,
                playback_generation=target_gen,
                evidence_type="observed",
                payload={
                    **eval_payload,
                    "playback_preserved": True,
                },
            )
            emitted.append(bc_event)
            if expected_label in {"interruption", "acknowledgment"}:
                lang = (language_code or "HX").upper()
                if lang not in {"EN", "HI", "HX"}:
                    lang = "HX"
                self._interruption_trials.append(
                    InterruptionTrialRecord(
                        trial_id=f"live_{len(self._interruption_trials) + 1:03d}",
                        label=expected_label,  # type: ignore[arg-type]
                        language=lang,  # type: ignore[arg-type]
                        transcript=safe_text,
                        speech_duration_ms=speech_duration_ms,
                        onset_ms=effective_onset_ms,
                        playback_stop_ms=None,
                        onset_to_stop_ms=None,
                        decision="backchannel_continue",
                        false_stop=False,
                        missed_stop=(expected_label == "interruption"),
                        signal_source=self._vad.signal_source,
                        unavailable_signals=classification.unavailable_signals,
                        is_fixture_sample=False,
                    )
                )
            return emitted

        # Takeover path: cancel LLM + TTS, retire playback generation, remove unheard tail!
        self._takeover_count += 1
        if target_gen > 0:
            self._taken_over_generations.add(target_gen)
        llm_cancelled = False
        llm_task = self._active_llm_task
        self._active_llm_task = None
        if llm_task is not None and not llm_task.done():
            llm_task.cancel()
            llm_cancelled = True
            try:
                await llm_task
            except asyncio.CancelledError:
                pass

        effective_rendered = (
            rendered_sample_offset
            if rendered_sample_offset is not None
            else (self._generation_rendered_offsets.get(target_gen) if alignment_available else None)
        )
        # Ticket #7: only trust internal total_samples once TTS synthesis has completed for this generation.
        tts_completed = target_gen in self._generation_tts_completed
        effective_total = (
            total_samples
            if total_samples is not None
            else (self._generation_total_samples.get(target_gen) if tts_completed else None)
        )
        reply_text = self._generation_reply_text.get(target_gen, "")
        truncation = truncate_assistant_reply_to_rendered(
            reply_text,
            rendered_sample_offset=effective_rendered,
            total_samples=effective_total,
            alignment_available=alignment_available,
        )

        # Remove unheard tail from dialogue adapter history if supported (skip transient slow updates).
        history_update: dict[str, Any] | None = None
        if target_gen not in self._slow_update_generations:
            truncate_fn = getattr(self._dialogue, "truncate_last_assistant_reply", None)
            if callable(truncate_fn):
                history_update = truncate_fn(
                    heard_text=truncation.heard_text,
                    turn_id=turn_id,
                    truncation_certainty=truncation.truncation_certainty,
                    clarification_needed=truncation.clarification_needed,
                    clarification_note=truncation.clarification_note,
                )

        cancelled_event = await self.cancel_playback(
            request_id=request_id,
            reason=f"takeover_stop:{classification.reason}",
            playback_generation=target_gen if target_gen > 0 else None,
        )
        emitted.append(cancelled_event)

        playback_stop_ms = cancelled_event.monotonic_offset_ms
        onset_to_stop_ms = round(max(0.0, playback_stop_ms - effective_onset_ms), 3)
        self._last_interruption_stop_ms = onset_to_stop_ms

        is_false_stop = expected_label == "acknowledgment"
        if is_false_stop:
            self._false_stop_count += 1

        trunc_dict = truncation.to_dict()
        for tkey in ("full_text", "heard_text", "unheard_tail"):
            if isinstance(trunc_dict.get(tkey), str):
                trunc_dict[tkey] = sanitize_sensitive_text(trunc_dict[tkey])

        takeover_payload = {
            **eval_payload,
            "playback_stop_ms": playback_stop_ms,
            "onset_to_stop_ms": onset_to_stop_ms,
            "false_stop": is_false_stop,
            "llm_cancelled": llm_cancelled,
            "cancelled_generation": target_gen,
            "min_valid_generation": self._min_valid_playback_generation,
            "truncation": trunc_dict,
            "history_update": history_update,
            "ordinary_response_latency_ms": self._last_speech_end_to_first_rendered_ms,
            "timing_note": (
                "onset_to_stop_ms measures interruption delay strictly separate from "
                "ordinary speech_end_to_first_rendered_audio_ms."
            ),
        }
        takeover_event = await self._emit(
            source="orchestrator",
            event_type="interruption.takeover",
            turn_id=turn_id,
            parent_event_id=eval_event.event_id,
            playback_generation=target_gen,
            evidence_type="observed",
            payload=takeover_payload,
        )
        emitted.append(takeover_event)

        if expected_label in {"interruption", "acknowledgment"} or expected_label is None:
            lang = (language_code or "HX").upper()
            if lang not in {"EN", "HI", "HX"}:
                lang = "HX"
            self._interruption_trials.append(
                InterruptionTrialRecord(
                    trial_id=f"live_{len(self._interruption_trials) + 1:03d}",
                    label="acknowledgment" if is_false_stop else "interruption",
                    language=lang,  # type: ignore[arg-type]
                    transcript=safe_text,
                    speech_duration_ms=speech_duration_ms,
                    onset_ms=effective_onset_ms,
                    playback_stop_ms=playback_stop_ms,
                    onset_to_stop_ms=onset_to_stop_ms,
                    decision="takeover_stop",
                    false_stop=is_false_stop,
                    missed_stop=False,
                    signal_source=self._vad.signal_source,
                    unavailable_signals=classification.unavailable_signals,
                    is_fixture_sample=False,
                )
            )
        return emitted

    def get_turntaking_summary(self) -> dict[str, Any]:
        """Return effective settings, decision counters, and benchmark summary (never mixed latencies)."""
        return {
            "turntaking": self._turntaking_settings.to_payload(vad=self._vad),
            "counters": {
                "takeover_count": self._takeover_count,
                "ack_count": self._ack_count,
                "false_stop_count": self._false_stop_count,
                "pause_resets": self._vad_controller.pause_resets,
            },
            "last_interruption_stop_ms": self._last_interruption_stop_ms,
            "last_ordinary_response_latency_ms": self._last_speech_end_to_first_rendered_ms,
            "benchmark": compute_benchmark_summary(
                self._interruption_trials,
                ordinary_response_latencies_ms=self._ordinary_latencies_ms,
                evidence_kind="session_recorded",
            ),
        }

    # Ticket #8: provider-independent lookup delay, slow-update, and stale-result controls.
    async def update_lookup_config(
        self,
        *,
        lookup_delay_ms: int | None = None,
        slow_update_ms: int | None = None,
        request_id: str | None = None,
    ) -> CallEvent:
        self._require_active()
        updated = self._lookup_coordinator.update_settings(
            lookup_delay_ms=lookup_delay_ms,
            slow_update_ms=slow_update_ms,
        )
        self._config_generation += 1
        return await self._emit(
            source="orchestrator",
            event_type="lookup.config_updated",
            payload={
                "lookup": updated.to_payload(),
                "effective_ms": self._elapsed_ms(),
                "config_generation": self._config_generation,
                "request_id": request_id,
            },
        )

    def _cancel_lookup_tasks(self, lookup_generation: int) -> None:
        tasks = self._lookup_tasks.pop(lookup_generation, [])
        current = asyncio.current_task()
        for task in tasks:
            if task is not current and not task.done():
                task.cancel()

    async def _cancel_all_lookup_tasks(self) -> None:
        all_tasks: list[asyncio.Task[None]] = []
        for tasks in self._lookup_tasks.values():
            all_tasks.extend(tasks)
        self._lookup_tasks.clear()
        current = asyncio.current_task()
        pending: list[asyncio.Task[None]] = []
        for task in all_tasks:
            if task is not current and not task.done():
                task.cancel()
                pending.append(task)
        for task in pending:
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _prefetch_fixture_record(self, month: str) -> dict[str, Any] | None:
        """Read a cloned snapshot of the fixture record without mutating dialogue state."""
        fixture_store = getattr(self._dialogue, "fixture_store", None)
        if fixture_store is None or not hasattr(fixture_store, "clone"):
            return None
        cloned = fixture_store.clone()
        return cloned.lookup_month(month)

    async def start_lookup(
        self,
        *,
        month: str,
        turn_id: str | None = None,
        parent_event_id: str | None = None,
        user_text: str | None = None,
        language: str | None = None,
        delay_ms: int | None = None,
        slow_update_ms: int | None = None,
    ) -> list[CallEvent]:
        """Start a provider-independent lookup generation, superseding any in-flight lookup."""
        self._require_active()
        effective_turn_id = turn_id or self._active_turn_id or f"turn_{self._turn_counter + 1:04d}"
        effective_lang = language or detect_language(user_text)
        now_ms = self._elapsed_ms()
        is_manual = isinstance(self._clock, ManualClock)
        prefetched = self._prefetch_fixture_record(month)

        record, superseded = self._lookup_coordinator.begin_lookup(
            month=month,
            turn_id=effective_turn_id,
            parent_event_id=parent_event_id,
            user_text=sanitize_sensitive_text(user_text) if user_text else None,
            language=effective_lang,
            now_ms=now_ms,
            is_manual_clock=is_manual,
            delay_ms=delay_ms,
            slow_update_ms=slow_update_ms,
            prefetched_record=prefetched,
        )
        self._active_month = month
        emitted: list[CallEvent] = []

        if superseded is not None:
            # Keep DialogueState.superseded_months aligned for live prompts & Ticket #9 snapshots
            # without polluting looked_up_months or delivered_turns with stale June records.
            if superseded.superseded_month != superseded.new_month:
                dialogue_state = getattr(self._dialogue, "state", None)
                superseded_list = getattr(dialogue_state, "superseded_months", None)
                if (
                    isinstance(superseded_list, list)
                    and superseded.superseded_month not in superseded_list
                ):
                    superseded_list.append(superseded.superseded_month)
            # Cancel scheduled timers for superseded generation (keep record for stale-arrival detection).
            self._cancel_lookup_tasks(superseded.superseded_generation)
            if superseded.cancel_update_playback_generation is not None:
                # Immediately retire obsolete contextual update playback.
                cancelled_ev = await self.cancel_playback(
                    reason="lookup_superseded_during_update",
                    playback_generation=superseded.cancel_update_playback_generation,
                )
                emitted.append(cancelled_ev)
            if superseded.suppress_pending_update:
                emitted.append(
                    await self._emit(
                        source="orchestrator",
                        event_type="lookup.update_suppressed",
                        turn_id=superseded.turn_id,
                        parent_event_id=superseded.parent_event_id,
                        language=effective_lang,
                        payload={
                            "lookup_generation": superseded.superseded_generation,
                            "month": superseded.superseded_month,
                            "reason": "superseded_before_update",
                            "superseded_by_generation": superseded.new_generation,
                            "superseded_by_month": superseded.new_month,
                        },
                    )
                )
            emitted.append(
                await self._emit(
                    source="orchestrator",
                    event_type="lookup.superseded",
                    turn_id=effective_turn_id,
                    parent_event_id=parent_event_id,
                    language=effective_lang,
                    payload={
                        "superseded_generation": superseded.superseded_generation,
                        "superseded_month": superseded.superseded_month,
                        "new_generation": superseded.new_generation,
                        "new_month": superseded.new_month,
                    },
                )
            )

        started_ev = await self._emit(
            source="orchestrator",
            event_type="lookup.started",
            turn_id=effective_turn_id,
            parent_event_id=parent_event_id,
            language=effective_lang,
            payload={
                "lookup_generation": record.lookup_generation,
                "month": record.month,
                "delay_ms": record.delay_ms,
                "slow_update_ms": record.slow_update_ms,
                "active_generation": record.lookup_generation,
                "active_month": record.month,
                "timer_mode": "manual_clock" if is_manual else "async_timer",
            },
        )
        emitted.append(started_ev)

        if not is_manual:
            update_task = asyncio.create_task(self._run_live_lookup_update_timer(record))
            complete_task = asyncio.create_task(self._run_live_lookup_completion_timer(record))
            self._lookup_tasks[record.lookup_generation] = [update_task, complete_task]
        return emitted

    async def _run_live_lookup_update_timer(self, record: LookupRecord) -> None:
        try:
            # Wait against the shared monotonic clock so coarse Windows asyncio.sleep wakeups
            # never exit early before update_due_ms and silently drop the contextual update.
            while self._state == "active":
                remaining_ms = record.update_due_ms - self._elapsed_ms()
                if remaining_ms <= 0.0:
                    break
                await asyncio.sleep(remaining_ms / 1000.0)
            if self._state != "active":
                return
            await self._emit_lookup_update_if_due(record.lookup_generation, wait_for_audio=False)
        except asyncio.CancelledError:
            return

    async def _run_live_lookup_completion_timer(self, record: LookupRecord) -> None:
        try:
            while self._state == "active":
                remaining_ms = record.due_ms - self._elapsed_ms()
                if remaining_ms <= 0.0:
                    break
                await asyncio.sleep(remaining_ms / 1000.0)
            if self._state != "active":
                return
            await self.deliver_lookup_result(
                lookup_generation=record.lookup_generation,
                month=record.month,
                wait_for_audio=False,
            )
        except asyncio.CancelledError:
            return

    async def _emit_lookup_update_if_due(
        self,
        lookup_generation: int,
        *,
        wait_for_audio: bool = False,
    ) -> list[CallEvent]:
        caller_busy = (
            self._caller_speaking_for_lookup
            or self._active_turn_id is not None
            or self._takeover_in_progress()
        )
        decision = self._lookup_coordinator.evaluate_due_update(
            lookup_generation=lookup_generation,
            now_ms=self._elapsed_ms(),
            caller_speaking=caller_busy,
        )
        if decision is None:
            return []
        action, rec, text_or_reason = decision
        if action == "suppress":
            return [
                await self._emit(
                    source="orchestrator",
                    event_type="lookup.update_suppressed",
                    turn_id=rec.turn_id,
                    parent_event_id=rec.parent_event_id,
                    language=rec.language,
                    payload={
                        "lookup_generation": rec.lookup_generation,
                        "month": rec.month,
                        "reason": text_or_reason,
                        "elapsed_ms": round(max(0.0, self._elapsed_ms() - rec.started_ms), 3),
                        "slow_update_ms": rec.slow_update_ms,
                    },
                )
            ]

        # Speak exactly ONE brief contextual update without modifying dialogue history or turns_consumed.
        update_text = sanitize_sensitive_text(text_or_reason)
        if self._active_tts_task is not None and not self._active_tts_task.done():
            await self.cancel_playback(reason="superseded_by_lookup_update")
        self._latest_playback_generation += 1
        pb_gen = self._latest_playback_generation
        update_turn_id = f"{rec.turn_id}_update"
        self._slow_update_generations.add(pb_gen)
        self._lookup_coordinator.bind_update_playback(rec.lookup_generation, pb_gen)
        self._active_playback_generation = pb_gen
        self._active_playback_turn_id = update_turn_id
        self._generation_turns[pb_gen] = update_turn_id
        self._generation_reply_text[pb_gen] = update_text
        self._generation_total_samples[pb_gen] = 0
        self._min_valid_playback_generation = pb_gen
        self._active_tts_adapter = self._tts

        update_ev = await self._emit(
            source="orchestrator",
            event_type="lookup.update_sent",
            turn_id=rec.turn_id,
            parent_event_id=rec.parent_event_id,
            playback_generation=pb_gen,
            language=rec.language,
            payload={
                "lookup_generation": rec.lookup_generation,
                "month": rec.month,
                "language": rec.language,
                "text": update_text,
                "elapsed_ms": round(max(0.0, self._elapsed_ms() - rec.started_ms), 3),
                "slow_update_ms": rec.slow_update_ms,
                "playback_generation": pb_gen,
            },
        )
        task = asyncio.create_task(
            self._stream_outbound_audio(
                turn_id=update_turn_id,
                parent_event_id=update_ev.event_id,
                generation=pb_gen,
                reply_text=update_text,
                language=rec.language,
                adapter=self._tts,
                run_warmth=self._session_warmth,
                speech_end_ms=self._turn_speech_end_ms.get(rec.turn_id),
            )
        )
        self._active_tts_task = task
        if wait_for_audio:
            await task
        return [update_ev]

    def _takeover_in_progress(self) -> bool:
        return self._active_playback_generation in self._taken_over_generations if self._active_playback_generation else False

    async def poll_lookups(self, *, wait_for_audio: bool = False) -> list[CallEvent]:
        """Advance ManualClock-driven slow updates and due lookup completions."""
        self._require_active()
        emitted: list[CallEvent] = []
        active_gen = self._lookup_coordinator.active_generation
        if active_gen is not None:
            emitted.extend(
                await self._emit_lookup_update_if_due(active_gen, wait_for_audio=wait_for_audio)
            )
        due = self._lookup_coordinator.find_due_completions(now_ms=self._elapsed_ms())
        for rec in due:
            emitted.extend(
                await self.deliver_lookup_result(
                    lookup_generation=rec.lookup_generation,
                    month=rec.month,
                    wait_for_audio=wait_for_audio,
                )
            )
        return emitted

    async def deliver_lookup_result(
        self,
        *,
        lookup_generation: int,
        month: str | None = None,
        wait_for_audio: bool = False,
    ) -> list[CallEvent]:
        """Accept an active lookup result or discard stale results before reaching dialogue state."""
        self._require_active()
        now_ms = self._elapsed_ms()
        outcome, rec, detail = self._lookup_coordinator.accept_or_discard_result(
            lookup_generation=lookup_generation,
            month=month,
            now_ms=now_ms,
        )
        if outcome == "already_handled":
            return []

        self._cancel_lookup_tasks(lookup_generation)

        if outcome == "discarded_stale":
            return [
                await self._emit(
                    source="orchestrator",
                    event_type="lookup.stale_result_discarded",
                    turn_id=rec.turn_id if rec is not None else None,
                    parent_event_id=rec.parent_event_id if rec is not None else None,
                    language=rec.language if rec is not None else None,
                    payload=detail,
                )
            ]

        assert rec is not None
        emitted: list[CallEvent] = []
        # If the lookup completed before its 2 s update fired, suppress the pending update cleanly.
        suppressed = self._lookup_coordinator.suppress_pending_update(
            rec.lookup_generation, "completed_before_update"
        )
        if suppressed is not None:
            emitted.append(
                await self._emit(
                    source="orchestrator",
                    event_type="lookup.update_suppressed",
                    turn_id=rec.turn_id,
                    parent_event_id=rec.parent_event_id,
                    language=rec.language,
                    payload={
                        "lookup_generation": rec.lookup_generation,
                        "month": rec.month,
                        "reason": "completed_before_update",
                        "elapsed_ms": round(max(0.0, now_ms - rec.started_ms), 3),
                        "slow_update_ms": rec.slow_update_ms,
                    },
                )
            )
            detail = {**detail, "update_suppressed": True, "update_status": "suppressed"}

        # Stop any active slow-update playback so the substantive answer never talks over it.
        if (
            rec.update_playback_generation is not None
            and rec.update_playing
            and self._active_playback_generation == rec.update_playback_generation
        ):
            emitted.append(
                await self.cancel_playback(
                    reason="lookup_completed",
                    playback_generation=rec.update_playback_generation,
                )
            )

        completed_ev = await self._emit(
            source="orchestrator",
            event_type="lookup.completed",
            turn_id=rec.turn_id,
            parent_event_id=rec.parent_event_id,
            language=rec.language,
            payload=detail,
        )
        emitted.append(completed_ev)

        turn_warmth = (
            "cold" if self._session_warmth == "cold" and self._turns_consumed == 0 else "warm"
        )
        speech_end_ms = self._turn_speech_end_ms.get(rec.turn_id, completed_ev.monotonic_offset_ms)
        reply_events = await self._complete_dialogue_reply(
            turn_id=rec.turn_id,
            parent_event_id=completed_ev.event_id,
            user_text=rec.user_text,
            language=rec.language,
            turn_warmth=turn_warmth,
            speech_end_ms=speech_end_ms,
            effective_billable_ms=0.0,
            wait_for_audio=wait_for_audio,
        )
        emitted.extend(reply_events)
        return emitted

    def get_lookup_summary(self) -> dict[str, Any]:
        """Return current lookup settings, active generation/month, and lifecycle records."""
        return self._lookup_coordinator.snapshot_state()

    async def emit_error(
        self,
        *,
        code: str,
        message: str,
        source: EventSource = "orchestrator",
        request_id: str | None = None,
    ) -> CallEvent:
        return await self._emit(
            source=source,
            event_type="error",
            turn_id=self._active_turn_id,
            payload={"code": code, "message": message, "request_id": request_id},
        )

    async def end_session(
        self,
        *,
        request_id: str | None = None,
        reason: str = "hangup",
    ) -> CallEvent:
        """Stop active work, discard transient buffers, and finalize the session cleanly."""
        if self._state != "active":
            raise SessionProtocolError("Cannot end a session that is not active.")

        if self._warmup_task is not None:
            self._warmup_task.cancel()
            await asyncio.gather(self._warmup_task, return_exceptions=True)
            self._warmup_task = None
        if self._stt_prewarm_task is not None:
            self._stt_prewarm_task.cancel()
            await asyncio.gather(self._stt_prewarm_task, return_exceptions=True)
            self._stt_prewarm_task = None
        retired_turn = self._active_turn_id
        retired_gen = self._active_playback_generation
        if retired_gen is not None:
            self._cancelled_generations.add(retired_gen)
            self._min_valid_playback_generation = max(
                self._min_valid_playback_generation, retired_gen + 1
            )

        active_adapter = self._active_tts_adapter  # Ticket #3
        self._active_tts_adapter = None
        await self._cancel_all_lookup_tasks()  # Ticket #8
        if self._reply_task is not None:
            self._reply_task.cancel()
            await asyncio.gather(self._reply_task, return_exceptions=True)
            self._reply_task = None
        llm_task = self._active_llm_task  # Ticket #7
        self._active_llm_task = None
        if llm_task is not None and not llm_task.done():
            llm_task.cancel()
            try:
                await llm_task
            except asyncio.CancelledError:
                pass
        await self._stt.cancel()
        stt_close = getattr(self._stt, "close", None)
        if callable(stt_close):
            await stt_close()
        if active_adapter is not None and active_adapter is not self._tts:
            await active_adapter.cancel()
        await self._tts.cancel()
        task = self._active_tts_task
        self._active_tts_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        self._active_turn_id = None
        self._active_playback_generation = None
        self._active_playback_turn_id = None
        self._turn_audio_frames = 0
        self._turn_audio_samples = 0
        self._preroll_frames.clear()
        self._pending_continuation_prefix = ""
        self._just_committed_turn_id = None
        self._just_committed_text = None
        self._just_committed_snapshot = None
        self._just_committed_gen = None

        # Publish once even when the socket drops during the final send.
        self._state = "ended"
        event = await self._emit(
            source="orchestrator",
            event_type="session.ended",
            turn_id=retired_turn,
            payload={
                "reason": reason,
                "request_id": request_id,
                "audio_retained": False,
                "total_inbound_samples": self._inbound_sample_offset,
                "total_rendered_samples": self._last_rendered_sample_total,
                "min_valid_generation": self._min_valid_playback_generation,
                "preset_id": self._preset_id,
                "run_kind": self._run_kind,
                "run_warmth": self._session_warmth,
                "active_month": self._active_month,
                "turns_consumed": self._turns_consumed,
                "duplicate_turns_ignored": self._duplicate_turns_ignored,
                "stage_usage": {
                    "stt_billable_ms": round(self._stt_billable_ms_total, 2),
                    "llm_usage": (
                        {
                            "prompt": self._llm_prompt_tokens_total,
                            "completion": self._llm_completion_tokens_total,
                            "total": self._llm_total_tokens_total,
                            "unit": "tokens",
                            "usage_source": "provider_reported",
                        }
                        if self._llm_usage_seen
                        else {
                            "prompt": None,
                            "completion": None,
                            "total": None,
                            "unit": "tokens",
                            "usage_source": "unavailable_offline_fixture",
                        }
                    ),
                    "tts_char_count": self._tts_char_count_total,
                },
                "last_speech_end_to_first_rendered_audio_ms": (
                    self._last_speech_end_to_first_rendered_ms
                ),
                "last_stage_error": self._last_stage_error,
                "lookup": self._lookup_coordinator.snapshot_state(),
                "timing_note": TIMING_NOTE_DESCRIPTIVE,
            },
        )
        return event


__all__ = [
    "AudioIngestResult",
    "CallOrchestrator",
    "SessionAlreadyActiveError",
    "SessionManager",
    "SessionProtocolError",
    "SessionStartedResult",
    "UnsupportedAudioFormatError",
    "UnsupportedSettingError",
]
