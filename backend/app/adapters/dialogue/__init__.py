"""Dialogue/LLM adapters for Caller-Agent (canned, scripted EMI fixture, Sarvam 105B)."""

from app.adapters.dialogue.canned import CannedDialogueAdapter, DEFAULT_CANNED_REPLY
from app.adapters.dialogue.sarvam_105b import (
    MissingProviderCredentialError,
    SARVAM_PROVIDER_ID,
    Sarvam105BDialogueAdapter,
    SarvamAPIError,
)
from app.adapters.dialogue.scripted_emi import ScriptedEMIDialogueAdapter
from app.adapters.dialogue.state import DialogueState, DialogueStateSnapshot

__all__ = [
    "CannedDialogueAdapter",
    "DEFAULT_CANNED_REPLY",
    "DialogueState",
    "DialogueStateSnapshot",
    "MissingProviderCredentialError",
    "SARVAM_PROVIDER_ID",
    "Sarvam105BDialogueAdapter",
    "SarvamAPIError",
    "ScriptedEMIDialogueAdapter",
]
