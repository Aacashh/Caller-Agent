"""Public model metadata shared with the studio. Credentials never enter this file."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import Settings

CATALOG = json.loads(Path(__file__).with_name("voice_models.json").read_text(encoding="utf-8"))
MODELS = CATALOG["models"]
PIPELINES = CATALOG["pipelines"]


def model_ids(stage: str, provider: str) -> tuple[str, ...]:
    return tuple(k for k, m in MODELS.items() if m["stage"] == stage and m["provider"] == provider)


def local_dir(model_id: str) -> str | None:
    name = model_id.removesuffix("-indian-english").upper().replace("-", "_")
    configured = os.getenv(f"{name}_DIR", "").strip()
    if configured:
        return configured
    folder = Path(__file__).resolve().parents[1] / "models" / model_id.removeprefix("local-")
    if model_id == "local-pocket-indian-english" and not folder.is_dir():
        folder = folder.parent / "pocket"
    if folder.is_dir():
        return str(folder)
    if model_id.startswith("local-whisper-"):
        size = model_id.removeprefix("local-whisper-").replace("-en", ".en")
        cache = Path(os.getenv("HF_HUB_CACHE") or Path.home() / ".cache/huggingface/hub")
        repo = cache / f"models--Systran--faster-whisper-{size}"
        ref = repo / "refs/main"
        if ref.is_file():
            revision = ref.read_text().strip()
            if len(revision) == 40 and all(c in "0123456789abcdef" for c in revision):
                return str(repo / "snapshots" / revision)
    return None


def model_blocker(model_id: str, settings: Settings, installed: set[str] | None = None) -> str | None:
    provider = MODELS[model_id]["provider"]
    keys = settings.provider_availability
    if provider == "mistral" and not keys.mistral_key_present:
        return "Configure MISTRAL_KEY on the backend."
    if provider == "sarvam" and not keys.sarvam_key_present:
        return "Configure SARVAM_API_KEY on the backend."
    if provider != "local":
        return None
    if MODELS[model_id]["stage"] == "llm":
        if installed is None:
            return "Start Ollama on 127.0.0.1:11434."
        return None if model_id in installed else f"Run ollama pull {model_id}."
    path = local_dir(model_id)
    if model_id == "local-sravaani-15":
        from app.adapters.stt.sravaani import blocker
        return blocker(path)
    if model_id.startswith("local-whisper-"):
        from app.adapters.stt.local_whisper import local_whisper_blocker
        return local_whisper_blocker(path)
    if model_id == "local-dhvaani":
        from app.adapters.tts.local_dhvaani import local_dhvaani_blocker
        return local_dhvaani_blocker(path)
    if model_id == "local-piper":
        from app.adapters.tts.local_piper import local_piper_blocker
        return local_piper_blocker(path)
    if model_id == "local-kokoro":
        from app.adapters.tts.local_kokoro import local_kokoro_blocker
        return local_kokoro_blocker(path)
    from app.adapters.tts.local_pocket import local_pocket_blocker
    return local_pocket_blocker(path)
