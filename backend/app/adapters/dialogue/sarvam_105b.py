"""Sarvam 105B Conversations adapter implementing DialogueAdapter with hard tool guardrails.

Security rules:
- Loads SARVAM_API_KEY strictly on the backend (never from MISTRAL_KEY; never exposed to browser/logs).
- Reports missing SARVAM_API_KEY explicitly without silently substituting Mistral or fixtures.
- Executes every model tool request through EMIToolExecutor so verification, month scope,
  explicit consent, idempotency reconciliation, and OTP redaction stay outside the prompt.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from typing import Any

from app.adapters.dialogue.emi_chat import DialogueAPIError, EMIChatDialogueAdapter, HttpPostFn
from app.adapters.dialogue.state import DialogueStateSnapshot
from app.fixtures.emi_cases import EMIFixtureStore

SARVAM_PROVIDER_ID = "sarvam-105b-conversations"
SARVAM_DEFAULT_BASE_URL = "https://api.sarvam.ai/v2"
SARVAM_DEFAULT_MODEL_ID = "sarvam-105b-conversations"

class MissingProviderCredentialError(RuntimeError):
    """Raised when SARVAM_API_KEY is absent; never falls back to MISTRAL_KEY or mock."""


class SarvamAPIError(DialogueAPIError):
    """Raised on upstream Sarvam HTTP/network failures without leaking credentials or bodies."""


def _default_urllib_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    encoded = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            body = resp.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        raise SarvamAPIError(f"Sarvam API request failed with HTTP {exc.code}.") from None
    except urllib.error.URLError:
        raise SarvamAPIError("Sarvam API connection failed.") from None
    except TimeoutError:
        raise SarvamAPIError("Sarvam API request timed out.") from None
    except json.JSONDecodeError:
        raise SarvamAPIError("Sarvam API returned non-JSON payload.") from None


async def _default_async_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    return await asyncio.to_thread(_default_urllib_post, url, headers, payload, timeout_seconds)


class Sarvam105BDialogueAdapter(EMIChatDialogueAdapter):
    """Backend-only Sarvam 105B client with the shared EMI tool executor."""

    provider_id = SARVAM_PROVIDER_ID
    api_error = SarvamAPIError

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = SARVAM_DEFAULT_BASE_URL,
        model_id: str = SARVAM_DEFAULT_MODEL_ID,
        timeout_seconds: float = 20.0,
        max_tool_rounds: int = 4,
        session_id: str = "sess_sarvam_emi",
        fixture_id: str | None = None,
        fixture_store: EMIFixtureStore | None = None,
        initial_snapshot: DialogueStateSnapshot | dict[str, Any] | None = None,
        http_post: HttpPostFn | None = None,
    ) -> None:
        resolved_key = (
            api_key
            if api_key is not None
            else (os.getenv("SARVAM_API_KEY", "").strip() or os.getenv("SARVAM_KEY", "").strip())
        )
        self._api_key = resolved_key.strip()
        if not self._api_key:
            raise MissingProviderCredentialError(
                "SARVAM_API_KEY is not configured on the backend. "
                "MISTRAL_KEY cannot authenticate Sarvam 105B Conversations. "
                "Configure SARVAM_API_KEY for live calls or select 'scripted-emi-local' offline."
            )
        super().__init__(
            api_key=self._api_key,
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
        return await stream_chat(url, headers, payload, timeout, on_text, api_error=SarvamAPIError)

    def _headers(self, session_id: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "api-subscription-key": self._api_key,
            "Content-Type": "application/json",
            "x-session-affinity": session_id,
        }
