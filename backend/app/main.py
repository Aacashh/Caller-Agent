"""FastAPI application factory exposing /api/health and /ws/call on loopback."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.adapters.tts.models import TTS_PROVIDER_FIXTURE, TTS_SAMPLE_REPLIES  # Ticket #3
from app.adapters.tts.registry import list_tts_providers  # Ticket #3
from app.clock import Clock
from app.voice_catalog import MODELS, local_dir, model_ids, model_blocker
from app.config import Settings, load_settings
from app.fixtures.emi_cases import get_public_knowledge_catalog
from app.observability.event_bus import EventBus
# Ticket #5: Local SQLite sink, Arize Phoenix exporter/process, and read-only history API.
from app.observability.history_api import create_history_router
from app.observability.phoenix_exporter import PhoenixExporter
from app.observability.phoenix_process import PhoenixProcessManager
from app.observability.sqlite_sink import SQLiteEventSink, SQLiteEventStore
from app.orchestrator.presets import WarmthTracker, list_voice_presets  # Ticket #6
from app.orchestrator.session_manager import CallOrchestrator, SessionManager
from app.orchestrator.ws_transport import handle_call_websocket
# Ticket #9: Text-only replay snapshot store and side-by-side prompt comparison router.
from app.replay.api import create_replay_router
from app.replay.snapshot_store import ReplaySnapshotStore
# Ticket #7: Shared local VAD status & sprint speech benchmark summary endpoints.
from app.turntaking import (
    DEFAULT_BACKCHANNEL_MAX_MS,
    DEFAULT_COMPLETE_SILENCE_MS,
    DEFAULT_UNFINISHED_SILENCE_MS,
    compute_benchmark_summary,
    default_sprint_sample_trials,
    detect_silero_availability,
    detect_smart_turn_availability,
)


class BackchannelRequest(BaseModel):
    provider: str
    sample_rate_hz: int = Field(default=16_000, ge=8_000, le=48_000)
    language: str | None = None
    voice_settings: dict[str, object] | None = None


def create_app(
    *,
    settings: Settings | None = None,
    preload_models: bool | None = None,
    session_manager: SessionManager | None = None,
    event_bus: EventBus | None = None,
    orchestrator_factory: Callable[[], CallOrchestrator] | None = None,
    clock: Clock | None = None,
    sqlite_store: SQLiteEventStore | None = None,
    phoenix_exporter: PhoenixExporter | None = None,
    phoenix_process_manager: PhoenixProcessManager | None = None,
    replay_store: ReplaySnapshotStore | None = None,  # Ticket #9
) -> FastAPI:
    effective_settings = settings or load_settings()
    effective_settings.validate_loopback()
    effective_sessions = session_manager or SessionManager()
    effective_bus = event_bus or EventBus()
    effective_warmth = WarmthTracker()  # Ticket #6: app-scoped cold/warm tracker.

    # Ticket #5: Wire durable SQLite sink and async Phoenix OTLP exporter onto EventBus.
    owns_store = False
    effective_store = sqlite_store
    if effective_store is None and effective_settings.observability_db_path:
        effective_store = SQLiteEventStore(
            effective_settings.observability_db_path,
            phoenix_base_url=effective_settings.phoenix_collector_url,
            phoenix_project_name=effective_settings.phoenix_project_name,
        )
        owns_store = True

    owns_exporter = False
    effective_exporter = phoenix_exporter
    if (
        effective_exporter is None
        and effective_store is not None
        and effective_settings.phoenix_export_enabled
    ):
        effective_exporter = PhoenixExporter(
            effective_store,
            phoenix_base_url=effective_settings.phoenix_collector_url,
            project_name=effective_settings.phoenix_project_name,
        )
        owns_exporter = True

    effective_process_manager = phoenix_process_manager or PhoenixProcessManager(
        base_url=effective_settings.phoenix_collector_url
    )

    # Ticket #9: Isolated text-only replay snapshot store (ignored SQLite or :memory: in tests).
    owns_replay_store = False
    effective_replay_store = replay_store
    if effective_replay_store is None:
        effective_replay_store = ReplaySnapshotStore(
            effective_settings.replay_db_path or ":memory:",
            seed_defaults=True,
        )
        owns_replay_store = True

    sqlite_sink: SQLiteEventSink | None = None
    if effective_store is not None:
        sqlite_sink = SQLiteEventSink(
            effective_store,
            on_trace_ready=effective_exporter.notify if effective_exporter is not None else None,
        )
        effective_bus.subscribe(sqlite_sink)

    def _preferred_local_whisper() -> tuple[str, str] | None:
        for size in ("small", "base", "tiny"):
            mid = f"local-whisper-{size}"
            if model_blocker(mid, effective_settings) is None:
                return size, mid
        return None

    warmup: dict[str, str] = {}

    async def warm_model(mid: str) -> None:
        from app.adapters.dialogue.chat_stream import OllamaDialogueAdapter, installed_models
        from app.adapters.stt.local_whisper import LocalWhisperSTTAdapter
        from app.adapters.tts.local_kokoro import LocalKokoroTTSAdapter

        try:
            if MODELS[mid]["stage"] == "llm":
                if mid not in (await installed_models() or set()):
                    warmup[mid] = "unavailable"
                    return
                adapter = OllamaDialogueAdapter(model_id=mid, session_id="startup")
                ready = await adapter.preload()
            else:
                if mid == "local-sravaani-15":
                    from app.adapters.stt.sravaani import SraVaaniAdapter
                    speech = SraVaaniAdapter(local_dir(mid))
                elif mid == "local-kokoro":
                    speech = LocalKokoroTTSAdapter(local_dir(mid))
                elif MODELS[mid]["stage"] == "tts":
                    from app.adapters.tts.registry import build_tts_adapter
                    speech = build_tts_adapter(mid, settings=effective_settings)
                else:
                    speech = LocalWhisperSTTAdapter(mid.removeprefix("local-whisper-"), local_dir(mid))
                await asyncio.to_thread(speech.preload)
                ready = True
            warmup[mid] = "ready" if ready else "failed"
        except Exception:
            warmup[mid] = "failed"
            logging.getLogger(__name__).warning("Local warmup failed for %s. Calls can retry.", mid)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks = []
        enabled = settings is None if preload_models is None else preload_models
        if enabled:
            preferred = _preferred_local_whisper()
            selected = os.getenv("LOCAL_OLLAMA_PRELOAD", "qwen3:0.6b").strip()
            if selected in model_ids("llm", "local"):
                warmup[selected] = "warming"
            for mid in os.getenv("LOCAL_TTS_PRELOAD", "local-kokoro,local-piper").split(","):
                mid = mid.strip()
                if mid in model_ids("tts", "local") and model_blocker(mid, effective_settings) is None:
                    warmup[mid] = "warming"
            # Qwen presets pin Tiny even when the studio picks a larger cached
            # recognizer for custom pipelines. Warm each distinct checkpoint once.
            if model_blocker("local-whisper-tiny", effective_settings) is None:
                warmup["local-whisper-tiny"] = "warming"
            if os.getenv("LOCAL_SRAVAANI_PRELOAD") == "1":
                warmup["local-sravaani-15"] = (
                    "unavailable" if model_blocker("local-sravaani-15", effective_settings) else "warming"
                )
            if preferred:
                warmup[preferred[1]] = "warming"
            tasks = [asyncio.create_task(warm_model(mid)) for mid in warmup if warmup[mid] == "warming"]
        if effective_settings.phoenix_auto_start:
            await asyncio.to_thread(effective_process_manager.start_if_needed)
        if effective_exporter is not None:
            effective_exporter.start()
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if owns_exporter and effective_exporter is not None:
                await effective_exporter.stop()
            effective_process_manager.stop()
            if owns_store and effective_store is not None:
                effective_store.close()
            if owns_replay_store and effective_replay_store is not None:
                effective_replay_store.close()

    app = FastAPI(
        title="Velora Finserve Caller-Agent Local Demo API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = effective_settings
    app.state.session_manager = effective_sessions
    app.state.event_bus = effective_bus
    app.state.warmth_tracker = effective_warmth  # Ticket #6
    # Ticket #5: Expose observability components for inspection and tests.
    app.state.sqlite_store = effective_store
    app.state.sqlite_sink = sqlite_sink
    app.state.phoenix_exporter = effective_exporter
    app.state.phoenix_process_manager = effective_process_manager
    app.state.replay_store = effective_replay_store  # Ticket #9

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(effective_settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],  # Ticket #9: allow snapshot DELETE
        allow_headers=["Content-Type"],
    )

    @app.middleware("http")
    async def enforce_loopback_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin is not None and not effective_settings.is_origin_allowed(origin):
            return JSONResponse(
                status_code=403,
                content={
                    "error": "origin_not_allowed",
                    "message": "Origin is not permitted for the local Caller-Agent API.",
                },
            )
        return await call_next(request)

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        from app.adapters.dialogue.chat_stream import installed_models
        from app.adapters.tts.controls import voice_controls
        installed = await installed_models()
        # Ticket #5: Non-blocking observability summary backed strictly by local SQLite counts.
        obs_summary: dict[str, object] = {
            "db_enabled": effective_store is not None,
            "phoenix_export_enabled": effective_exporter is not None,
            "phoenix_ui_url": effective_settings.phoenix_collector_url,
            "pending_exports": 0,
        }
        if effective_store is not None:
            exp_sum = effective_store.get_export_summary()
            obs_summary["pending_exports"] = exp_sum["pending_count"]
            obs_summary["exported_traces"] = exp_sum["exported_count"]
            obs_summary["failed_exports"] = exp_sum["failed_count"]
        return {
            "status": "ok",
            "mode": "local",
            "audio_transient": True,
            "active_session": effective_sessions.has_active_session,
            "allowed_origins": list(effective_settings.allowed_origins),
            "providers": effective_settings.provider_availability.to_public_dict(),
            "observability": obs_summary,
            # Ticket #4: boolean-only dialogue provider readiness (never exposes keys).
            "dialogue_providers": effective_settings.dialogue_provider_catalog(installed),
            "voice_controls": voice_controls(),
            "model_warmup": dict(warmup),
            "model_blockers": {mid: model_blocker(mid, effective_settings, installed) for mid in MODELS},
        }

    # Ticket #3: safe public TTS readiness catalog and EN/HI/HX synthetic test replies.
    @app.get("/api/tts/status")
    async def tts_status() -> dict[str, object]:
        return {
            "default_provider": TTS_PROVIDER_FIXTURE,
            "providers": [p.to_public_dict() for p in list_tts_providers(effective_settings)],
            "samples": [
                {
                    "id": s.id,
                    "language_mode": s.language_mode,
                    "language_label": s.language_label,
                    "sarvam_language_code": s.sarvam_language_code,
                    "month_token": s.month_token,
                    "amount_token": s.amount_token,
                    "text": s.text,
                }
                for s in TTS_SAMPLE_REPLIES
            ],
        }

    # Ticket #2: public non-secret STT provider readiness and EN/HI/HX fixture catalog.
    @app.get("/api/stt/catalog")
    async def stt_catalog() -> dict[str, object]:
        from app.adapters.stt.fixture_stt import list_public_fixture_metadata
        from app.adapters.stt.saaras_v4 import (
            SAARAS_V4_MODEL,
            SUPPORTED_SAARAS_MODES,
        )

        avail = effective_settings.provider_availability
        return {
            "sarvam_key_present": avail.sarvam_key_present,
            "mistral_key_present": avail.mistral_key_present,
            "mistral_authorizes_sarvam": False,
            "live_blocker": (
                None
                if avail.sarvam_key_present
                else (
                    "SARVAM_API_KEY is not configured on the backend. "
                    "MISTRAL_KEY cannot authenticate Sarvam Saaras v4."
                )
            ),
            "providers": [
                {
                    "id": "noop-local",
                    "label": "Noop Local (Ticket #1 default)",
                    "ready": True,
                    "fixture": False,
                    "supports_partials": False,
                    "blocker": None,
                },
                {
                    "id": "fixture-saaras-v4",
                    "label": "Fixture Saaras v4 (Offline EN/HI/HX)",
                    "ready": True,
                    "fixture": True,
                    "supports_partials": True,
                    "model": "saaras:v4-fixture",
                    "modes": list(SUPPORTED_SAARAS_MODES),
                    "blocker": None,
                },
                {
                    "id": "saaras-v4",
                    "label": "Sarvam Saaras v4 (Live Realtime Codemix)",
                    "ready": avail.sarvam_key_present,
                    "fixture": False,
                    "supports_partials": True,
                    "model": SAARAS_V4_MODEL,
                    "modes": list(SUPPORTED_SAARAS_MODES),
                    "blocker": (
                        None
                        if avail.sarvam_key_present
                        else "Missing SARVAM_API_KEY (MISTRAL_KEY cannot authenticate Sarvam)"
                    ),
                },
                *[
                    {
                        "id": mid, "label": MODELS[mid]["label"], "model": mid,
                        "ready": blocker is None, "blocker": blocker,
                        "supports_partials": provider == "local" or "realtime" in mid, "fixture": False,
                    }
                    for provider in ("mistral", "local")
                    for mid in model_ids("stt", provider)
                    for blocker in [model_blocker(mid, effective_settings)]
                ],
            ],
            "fixtures": list_public_fixture_metadata(),
        }

    # Ticket #6: public non-secret India voice preset and per-stage (S1/L1/T1) readiness endpoint.
    @app.get("/api/voice/presets")
    async def voice_presets() -> dict[str, object]:
        from app.adapters.dialogue.chat_stream import installed_models
        return list_voice_presets(effective_settings, await installed_models())

    # Ticket #7: public non-secret VAD readiness & configurable turn-taking defaults.
    @app.get("/api/turntaking/status")
    async def turntaking_status() -> dict[str, object]:
        probe = detect_silero_availability()
        smart_turn = detect_smart_turn_availability()
        return {
            "supported_turn_modes": ["manual_test", "shared_vad"],
            "unsupported_turn_modes": ["provider_native"],
            "default_complete_silence_ms": DEFAULT_COMPLETE_SILENCE_MS,
            "default_unfinished_silence_ms": DEFAULT_UNFINISHED_SILENCE_MS,
            "default_backchannel_max_ms": DEFAULT_BACKCHANNEL_MAX_MS,
            "signal_source": probe.signal_source,
            "silero_available": probe.available,
            "unavailable_signals": list(probe.unavailable_signals),
            "detail": probe.detail,
            "smart_turn_available": smart_turn.available,
            "smart_turn_detail": smart_turn.detail,
        }

    # Ticket #7: labeled EN/HI/HX sprint speech benchmark sample (explicitly non-qualifying).
    @app.get("/api/turntaking/benchmark")
    async def turntaking_benchmark() -> dict[str, object]:
        probe = detect_silero_availability()
        trials = default_sprint_sample_trials()
        summary = compute_benchmark_summary(
            trials,
            ordinary_response_latencies_ms=[],
            evidence_kind="fixture_sample",
        )
        summary["signal_source"] = probe.signal_source
        summary["silero_available"] = probe.available
        summary["unavailable_signals"] = list(probe.unavailable_signals)
        return summary

    # Public Velora Finserve knowledge catalog + backend-enforced guardrails for System Design view.
    @app.get("/api/knowledge")
    async def knowledge_catalog() -> dict[str, object]:
        return get_public_knowledge_catalog()

    @app.post("/api/audio/backchannels")
    async def audio_backchannels(req: BackchannelRequest) -> dict[str, object]:
        from app.orchestrator.backchannel_cues import get_backchannel_bank

        return await get_backchannel_bank(
            provider_id=req.provider,
            settings=effective_settings,
            sample_rate_hz=req.sample_rate_hz,
            language=req.language,
            voice_settings=req.voice_settings,
        )

    # Ticket #5: Read-only local call history, turn waterfall, and Phoenix health routes.
    app.include_router(
        create_history_router(
            store=effective_store,
            exporter=effective_exporter,
            process_manager=effective_process_manager,
            phoenix_base_url=effective_settings.phoenix_collector_url,
        )
    )

    # Ticket #9: Text-only replay snapshots, prompt catalog, and side-by-side comparison routes.
    app.include_router(
        create_replay_router(
            snapshot_store=effective_replay_store,
            settings=effective_settings,
        )
    )

    default_orch_factory = orchestrator_factory or (
        lambda: CallOrchestrator(
            settings=effective_settings,
            clock=clock,
            event_bus=effective_bus,
            warmth_tracker=effective_warmth,
        )
    )

    @app.websocket("/ws/call")
    async def ws_call(websocket: WebSocket) -> None:
        await handle_call_websocket(
            websocket,
            settings=effective_settings,
            session_manager=effective_sessions,
            event_bus=effective_bus,
            orchestrator_factory=default_orch_factory,
            clock=clock,
        )

    return app


app = create_app()
