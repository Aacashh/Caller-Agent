"""Default Ticket #1 deterministic dialogue responder (no external model calls)."""

from __future__ import annotations

from app.adapters.protocols import DialogueReply, DialogueTurnContext

DEFAULT_CANNED_REPLY = (
    "This is a simulated Velora Finserve test reply. Your test turn was received."
)


class CannedDialogueAdapter:
    """Returns a single deterministic test reply without invoking any LLM provider."""

    provider_id = "canned-local"

    def __init__(self, reply_text: str = DEFAULT_CANNED_REPLY) -> None:
        self._reply_text = reply_text

    async def respond(self, context: DialogueTurnContext) -> DialogueReply:
        return DialogueReply(
            text=self._reply_text,
            language=context.language or "en-IN",
            provider=self.provider_id,
            prompt_version="canned-v1",
            metadata={"canned": True, "had_user_text": bool(context.user_text)},
        )
