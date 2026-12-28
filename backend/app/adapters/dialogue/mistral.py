"""Mistral chat completions for the guarded Velora Finserve dialogue."""

from __future__ import annotations

from typing import Any


from app.adapters.dialogue.emi_chat import DialogueAPIError, EMIChatDialogueAdapter, HttpPostFn
from app.adapters.dialogue.state import DialogueStateSnapshot
from app.fixtures.emi_cases import EMIFixtureStore

MISTRAL_DEFAULT_BASE_URL = "https://api.mistral.ai/v1"
MISTRAL_DEFAULT_MODEL_ID = "mistral-small-2603"


class MistralAPIError(DialogueAPIError):
    """Sanitized Mistral chat error."""


class MistralCredentialError(DialogueAPIError):
    """Missing backend Mistral credentials."""


class MistralDialogueAdapter(EMIChatDialogueAdapter):
    """Backend-only chat completion adapter with synthetic EMI function calls."""

    api_error = MistralAPIError

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = MISTRAL_DEFAULT_BASE_URL,
        model_id: str = MISTRAL_DEFAULT_MODEL_ID,
        timeout_seconds: float = 20.0,
        max_tool_rounds: int = 4,
        session_id: str = "sess_mistral_emi",
        fixture_id: str | None = None,
        fixture_store: EMIFixtureStore | None = None,
        initial_snapshot: DialogueStateSnapshot | dict[str, Any] | None = None,
        http_post: HttpPostFn | None = None,
    ) -> None:
        key = (api_key or "").strip()
        if not key:
            raise MistralCredentialError("MISTRAL_KEY is not configured on the backend.")
        self.provider_id = model_id
        super().__init__(
            api_key=key,
            base_url=base_url,
            model_id=model_id,
            timeout_seconds=timeout_seconds,
            max_tool_rounds=max_tool_rounds,
            session_id=session_id,
            fixture_id=fixture_id,
            fixture_store=fixture_store,
            initial_snapshot=initial_snapshot,
            http_post=http_post,
        )

    async def _stream(self, url, headers, payload, timeout, on_text):
        from app.adapters.dialogue.chat_stream import stream_chat
        return await stream_chat(url, headers, payload, timeout, on_text, api_error=MistralAPIError)

    def _headers(self, session_id: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

    def _request_options(self) -> dict[str, Any]:
        options = super()._request_options()
        # Reasoning models control sampling temperature on the server.
        options.pop("temperature", None)
        options["parallel_tool_calls"] = False
        if self.model_id == "mistral-large-4-0":
            options.update(reasoning_effort="low", max_tokens=1_024)
        elif self.model_id == MISTRAL_DEFAULT_MODEL_ID:
            options["reasoning_effort"] = "none"
        elif self.model_id in {"mistral-5-0-nano", "mistral-5-0-flash"}:
            options.update(reasoning_effort="low", max_tokens=2_048)
        return options
