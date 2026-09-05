"""OpenAI-compatible chat client used by the reference Agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

import httpx

from ..errors import OdaError


@dataclass
class ChatResult:
    content: Optional[str]
    tool_calls: list[dict] = field(default_factory=list)
    usage: "ChatUsage | None" = None


@dataclass(frozen=True)
class ChatUsage:
    """Provider-reported token usage for one chat-completions response.

    Fields remain optional because OpenAI-compatible providers may omit usage,
    or expose only a subset of the standard counters.  Values are never
    estimated here.
    """

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_prompt_tokens: int | None = None
    reasoning_tokens: int | None = None

    @classmethod
    def from_response(cls, value: object) -> "ChatUsage | None":
        if not isinstance(value, Mapping):
            return None
        prompt_details = value.get("prompt_tokens_details")
        completion_details = value.get("completion_tokens_details")
        prompt_details = prompt_details if isinstance(prompt_details, Mapping) else {}
        completion_details = completion_details if isinstance(completion_details, Mapping) else {}
        usage = cls(
            prompt_tokens=_usage_int(value.get("prompt_tokens")),
            completion_tokens=_usage_int(value.get("completion_tokens")),
            total_tokens=_usage_int(value.get("total_tokens")),
            cached_prompt_tokens=_usage_int(prompt_details.get("cached_tokens")),
            reasoning_tokens=_usage_int(completion_details.get("reasoning_tokens")),
        )
        return usage if any(item is not None for item in usage.__dict__.values()) else None

    def to_dict(self) -> dict[str, int]:
        return {
            name: value
            for name, value in self.__dict__.items()
            if value is not None
        }


def _usage_int(value: Any) -> int | None:
    """Accept only non-negative integer token counters from a provider."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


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
        body = response.json()
        message = body["choices"][0]["message"]
        return ChatResult(
            content=message.get("content"),
            tool_calls=list(message.get("tool_calls") or []),
            usage=ChatUsage.from_response(body.get("usage")),
        )
