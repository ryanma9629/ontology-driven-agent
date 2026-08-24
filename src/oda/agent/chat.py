"""OpenAI-compatible chat client used by the reference Agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

import httpx

from ..errors import OdaError


@dataclass
class ChatResult:
    content: Optional[str]
    tool_calls: list[dict] = field(default_factory=list)


class ChatClient:
    """OpenAI-compatible chat completions client."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        client: Optional[httpx.Client] = None,
        timeout: float = 300.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self._client = client or httpx.Client(timeout=timeout)

    def complete(self, messages: list[dict], tools: Sequence[dict]) -> ChatResult:
        payload: dict = {"model": self.model, "messages": messages}
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        try:
            response = self._client.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
        except httpx.TimeoutException as exc:
            raise OdaError(
                "timeout",
                "chat API timed out",
                hint="retry, or raise the timeout via ODA_CHAT_TIMEOUT",
            ) from exc
        except httpx.HTTPError as exc:
            raise OdaError(
                "internal_error",
                f"chat API request failed: {type(exc).__name__}",
            ) from exc
        if response.status_code != 200:
            raise OdaError(
                "internal_error",
                f"chat API error {response.status_code}: {response.text[:200]}",
                hint="check ODA_CHAT_BASE_URL / ODA_CHAT_MODEL / ODA_CHAT_API_KEY",
            )
        message = response.json()["choices"][0]["message"]
        return ChatResult(
            content=message.get("content"),
            tool_calls=list(message.get("tool_calls") or []),
        )
