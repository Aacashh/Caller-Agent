"""Streaming chat transports. Only caller-facing content enters the sentence buffer."""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

import httpx

from app.adapters.dialogue.emi_chat import DialogueAPIError, EMIChatDialogueAdapter

OLLAMA = "http://127.0.0.1:11434"
OnText = Callable[[str], Awaitable[None]]

_REAL_ASYNC_CLIENT = httpx.AsyncClient
_POOLED_CLIENTS: dict[tuple[bool, float], httpx.AsyncClient] = {}


@asynccontextmanager
async def _borrow_client(*, local: bool, timeout: float):
    if httpx.AsyncClient is not _REAL_ASYNC_CLIENT:
        async with httpx.AsyncClient(timeout=timeout, trust_env=not local) as client:
            yield client
        return
    key = (local, round(float(timeout), 1))
    client = _POOLED_CLIENTS.get(key)
    if client is None or client.is_closed:
        client = _REAL_ASYNC_CLIENT(
            timeout=timeout,
            trust_env=not local,
            limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=60.0),
        )
        _POOLED_CLIENTS[key] = client
    yield client


async def installed_models() -> set[str] | None:
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
            response = await client.get(f"{OLLAMA}/api/tags")
            response.raise_for_status()
            return {m["name"] for m in response.json()["models"] if not m.get("remote_host")}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return None


async def stream_chat(
    url,
    headers,
    payload,
    timeout,
    on_text: OnText,
    *,
    local=False,
    api_error: type[DialogueAPIError] = DialogueAPIError,
):
    """Read Ollama NDJSON or OpenAI/Mistral/Sarvam SSE, assembling fragmented tool arguments privately."""
    content = ""
    calls = {}
    usage = None
    finished = False
    if local:
        payload = {
            "model": payload["model"], "messages": payload["messages"], "tools": payload["tools"],
            "keep_alive": "30m", "think": False, "options": {"num_ctx": 8192, "num_predict": 350, "temperature": 0.2},
        }
    try:
        async with _borrow_client(local=local, timeout=timeout) as client:
            async with client.stream("POST", url, headers=headers, json={**payload, "stream": True}) as response:
                if response.status_code >= 400:
                    raise api_error(f"Chat request failed with HTTP {response.status_code}.")
                content_type = (response.headers.get("content-type") or "").lower()
                if not local and "application/json" in content_type and "text/event-stream" not in content_type:
                    data = json.loads((await response.aread()).decode("utf-8"))
                    if isinstance(data, dict) and "error" in data:
                        raise api_error("Chat provider reported an error.")
                    choices = data.get("choices") if isinstance(data, dict) else None
                    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                        msg = choices[0].get("message") or {}
                        if isinstance(msg, dict) and not msg.get("tool_calls"):
                            raw_content = msg.get("content") or ""
                            if isinstance(raw_content, list):
                                raw_content = "".join(
                                    b["text"] for b in raw_content if isinstance(b, dict) and b.get("type") == "text"
                                )
                            if isinstance(raw_content, str) and raw_content.strip():
                                await on_text(raw_content)
                    return data
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    if not local:
                        if not line.startswith("data:"):
                            continue
                        line = line[5:].strip()
                        if line == "[DONE]":
                            break
                    packet = json.loads(line)
                    if "error" in packet:
                        raise api_error("Chat provider reported a stream error.")
                    if local:
                        delta = packet["message"]
                        finished = packet.get("done") is True
                        if finished:
                            p, c = packet.get("prompt_eval_count"), packet.get("eval_count")
                            if isinstance(p, int) and isinstance(c, int):
                                usage = dict(prompt_tokens=p, completion_tokens=c, total_tokens=p+c)
                    else:
                        usage = packet.get("usage") or usage
                        if not packet.get("choices"):
                            continue
                        choice = packet["choices"][0]
                        finished |= bool(choice.get("finish_reason"))
                        delta = choice.get("delta") or {}
                    for i, part in enumerate(delta.get("tool_calls") or []):
                        index = len(calls) if local else part.get("index", i)
                        call = calls.setdefault(index, {"type": "function", "function": {"arguments": ""}})
                        if part.get("id"):
                            call["id"] = part["id"]
                        fn = part["function"]
                        if fn.get("name"):
                            call["function"]["name"] = fn["name"]
                        args = fn.get("arguments", "")
                        if isinstance(args, dict):
                            call["function"]["arguments"] = args
                        elif args:
                            call["function"]["arguments"] += args
                    piece = delta.get("content") or ""
                    if isinstance(piece, list):
                        piece = "".join(b["text"] for b in piece if b.get("type") == "text")
                    if piece:
                        content += piece
                        if not calls:
                            await on_text(content)
    except DialogueAPIError:
        raise
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        raise api_error("Chat stream failed. Check provider availability and model selection.") from None
    if not finished:
        raise api_error("Chat stream ended prematurely.")
    message = {"content": content, "tool_calls": list(calls.values())}
    return {"choices": [{"message": message}], "usage": usage}


class OllamaDialogueAdapter(EMIChatDialogueAdapter):
    api_error = DialogueAPIError
    external_egress = False

    def __init__(self, *, model_id, session_id, fixture_id=None):
        self.provider_id = model_id
        super().__init__(api_key="", base_url=OLLAMA, model_id=model_id, session_id=session_id,
                         fixture_id=fixture_id, timeout_seconds=240, http_post=None)

    async def preload(self) -> bool:
        # Warm only the selected local model and static tool/system prefix during the greeting.
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=self._timeout_seconds) as client:
                response = await client.post(f"{OLLAMA}/api/chat", json={
                    "model": self.model_id, "messages": self._build_messages("")[:1],
                    "tools": list(self.tool_definitions), "stream": False, "think": False,
                    "keep_alive": "30m", "options": {"num_ctx": 8192, "num_predict": 1},
                })
                response.raise_for_status()
                return True
        except httpx.HTTPError:
            # The actual turn reports provider failures through the normal error event.
            return False

    def _headers(self, session_id):
        return {}

    async def _stream(self, url, headers, payload, timeout, on_text):
        return await stream_chat(f"{OLLAMA}/api/chat", {}, payload, timeout, on_text, local=True)
