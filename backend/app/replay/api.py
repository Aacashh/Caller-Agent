"""REST API router for Ticket #9 text-only replay snapshots and prompt comparisons."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.config import Settings
from app.replay.comparator import (
    IncompatibleSnapshotError,
    LiveReplayBlockedError,
    compare_prompts_on_snapshot,
)
from app.replay.prompt_variants import list_prompt_variants
from app.replay.snapshot_store import ReplaySnapshotStore


class CompareRequest(BaseModel):
    snapshot_id: str | None = None
    snapshot: dict[str, Any] | None = None
    prompt_a: str
    prompt_b: str
    run_mode: str = Field(default="fixture")
    execution_order: str = Field(default="a_then_b")


def create_replay_router(
    *,
    snapshot_store: ReplaySnapshotStore,
    settings: Settings,
) -> APIRouter:
    """Mount /api/replay endpoints with zero secret leakage and explicit live/fixture status."""
    router = APIRouter(prefix="/api/replay", tags=["replay"])

    @router.get("/prompts")
    async def get_replay_prompts() -> dict[str, Any]:
        avail = settings.provider_availability
        return {
            "prompts": list_prompt_variants(),
            "run_modes": [
                {
                    "id": "fixture",
                    "label": "Fixture Replay (Offline, Deterministic)",
                    "ready": True,
                    "external_egress": False,
                    "blocker": None,
                },
                {
                    "id": "live",
                    "label": "Live Sarvam 105B Conversations",
                    "ready": avail.sarvam_key_present,
                    "external_egress": True,
                    "blocker": (
                        None
                        if avail.sarvam_key_present
                        else (
                            "SARVAM_API_KEY is missing on the backend. "
                            "MISTRAL_KEY cannot authenticate Sarvam 105B Conversations."
                        )
                    ),
                },
            ],
            "sarvam_key_present": avail.sarvam_key_present,
            "mistral_key_present": avail.mistral_key_present,
            "mistral_authorizes_sarvam": False,
            "audio_supported": False,
        }

    @router.get("/snapshots")
    async def list_replay_snapshots() -> dict[str, Any]:
        snapshots = snapshot_store.list()
        return {
            "snapshots": snapshots,
            "count": len(snapshots),
            "audio_supported": False,
        }

    @router.get("/snapshots/{snapshot_id}")
    async def get_replay_snapshot(snapshot_id: str) -> dict[str, Any]:
        record = snapshot_store.get(snapshot_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"Snapshot '{snapshot_id}' not found.")
        return record

    @router.post("/snapshots", status_code=201)
    async def create_replay_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            record = snapshot_store.create(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return record

    @router.post("/snapshots/seed")
    async def seed_demo_snapshots() -> dict[str, Any]:
        added = snapshot_store.seed_demo_snapshots()
        all_snapshots = snapshot_store.list()
        return {
            "added_count": len(added),
            "snapshots": all_snapshots,
            "count": len(all_snapshots),
        }

    @router.delete("/snapshots/{snapshot_id}")
    async def delete_replay_snapshot(snapshot_id: str) -> dict[str, Any]:
        deleted = snapshot_store.delete(snapshot_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Snapshot '{snapshot_id}' not found.")
        return {"deleted": True, "snapshot_id": snapshot_id}

    @router.post("/compare")
    async def compare_replay(body: CompareRequest) -> Any:
        if body.snapshot is not None:
            target_snapshot = body.snapshot
        elif body.snapshot_id:
            found = snapshot_store.get(body.snapshot_id)
            if found is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Snapshot '{body.snapshot_id}' not found (it may have been deleted).",
                )
            target_snapshot = found
        else:
            raise HTTPException(
                status_code=422,
                detail="Provide either 'snapshot_id' or an inline 'snapshot' object.",
            )

        try:
            result = await compare_prompts_on_snapshot(
                snapshot=target_snapshot,
                prompt_a=body.prompt_a,
                prompt_b=body.prompt_b,
                run_mode=body.run_mode,  # type: ignore[arg-type]
                execution_order=body.execution_order,  # type: ignore[arg-type]
                sarvam_key_configured=settings.provider_availability.sarvam_key_present,
                mistral_key_present=settings.provider_availability.mistral_key_present,
                sarvam_base_url=settings.sarvam_api_base_url,
            )
            return result
        except IncompatibleSnapshotError as exc:
            return JSONResponse(status_code=422, content=exc.to_response_dict())
        except LiveReplayBlockedError as exc:
            return JSONResponse(status_code=503, content=exc.to_response_dict())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    return router
