"""Reference demo agent (F1-B): a minimal pull-based agent loop.

The agent is deliberately agent-agnostic: it talks to any OpenAI-compatible
``/chat/completions`` endpoint and uses the five Ontoda tools as plain
function calls. It demonstrates the core interaction model — the model
pulls ontology content into its context via ``recall_ontology`` /
``query_ontology`` and only then answers.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

import httpx

from .errors import OntodaError
from .query.dsl import Query
from .service import OntodaService

logger = logging.getLogger(__name__)

# The exact JSON schema of the query DSL (SPEC §6), so the model does not
# have to guess the shape (snake_case fields, operator maps, ...).
_QUERY_DSL_SCHEMA = Query.model_json_schema()
_QUERY_DSL_EXAMPLE = (
    '{"select": "Invoice", '
    '"where": {"customer.country": "USA", "status": ["paid", "shipped"], '
    '"total": {"$gt": 100}}, '
    '"traverse": [{"link": "customer", "project": ["first_name"]}], '
    '"project": ["total", "billing_country"], '
    '"order_by": [{"property": "total", "direction": "desc"}], "limit": 20}'
)

SYSTEM_PROMPT = (
    "You are an agent grounded in the Ontoda ontology service. The ontology "
    "describes the domain's object types, properties, links, and actions.\n\n"
    "Workflow:\n"
    "1. If the question needs domain concepts, call recall_ontology with a "
    "short query to discover the relevant object types (you get concept "
    "cards).\n"
    "2. Call expand to read a concept's full definition when you need its "
    "properties or links.\n"
    "3. Call query_ontology to fetch actual instances; write precise filters.\n"
    "4. invoke_action only for permissioned operations (write actions may be "
    "blocked by approval — report that to the user).\n"
    "5. Answer in the user's language using the T-Box names you found; never "
    "invent concepts that are not in the ontology."
)

TOOL_SPECS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "recall_ontology",
            "description": "Discover which T-Box concepts are relevant (exact + semantic).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What you are looking for."},
                    "top_k": {"type": "integer", "default": 8},
                    "domain": {"type": "string", "description": "Optional domain filter."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "expand",
            "description": "Return the full definition of an object type.",
            "parameters": {
                "type": "object",
                "properties": {"concept": {"type": "string"}},
                "required": ["concept"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_ontology",
            "description": "Fetch A-Box instances with a structured JSON query. Follow the exact schema and snake_case field names.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        **_QUERY_DSL_SCHEMA,
                        "description": (
                            "The query DSL object (see schema). Example: "
                            + _QUERY_DSL_EXAMPLE
                        ),
                    },
                    "cursor": {"type": "string", "description": "Pagination cursor."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "invoke_action",
            "description": "Run a permissioned action on an instance.",
            "parameters": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string"},
                    "action": {"type": "string"},
                    "key": {"description": "The instance's key value."},
                    "args": {"type": "object"},
                    "idempotency_key": {"type": "string"},
                },
                "required": ["concept", "action", "key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ontology_domains",
            "description": "List the ontology's domains (names and descriptions).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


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
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self._client = client or httpx.Client(timeout=60.0)

    def complete(self, messages: list[dict], tools: Sequence[dict]) -> ChatResult:
        response = self._client.post(
            f"{self.base_url}/chat/completions",
            json={"model": self.model, "messages": messages, "tools": list(tools), "tool_choice": "auto"},
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        if response.status_code != 200:
            raise OntodaError(
                "internal_error",
                f"chat API error {response.status_code}: {response.text[:200]}",
                hint="check ONTODA_CHAT_BASE_URL / ONTODA_CHAT_MODEL / ONTODA_CHAT_API_KEY",
            )
        message = response.json()["choices"][0]["message"]
        return ChatResult(
            content=message.get("content"),
            tool_calls=list(message.get("tool_calls") or []),
        )


def _run_tool(service: OntodaService, name: str, arguments: dict) -> dict:
    """Execute one tool; failures are returned as data, never raised."""
    try:
        if name == "recall_ontology":
            data = service.recall(**arguments)
        elif name == "expand":
            data = service.expand(arguments["concept"])
        elif name == "query_ontology":
            data = service.query(arguments["query"], arguments.get("cursor"))
        elif name == "invoke_action":
            data = service.invoke_action(
                arguments["concept"],
                arguments["action"],
                arguments["key"],
                arguments.get("args"),
                arguments.get("idempotency_key"),
            )
        elif name == "ontology_domains":
            data = service.domains()
        else:
            return {"ok": False, "error": {"code": "unknown_concept", "message": f"unknown tool {name!r}"}}
        return {"ok": True, "data": data}
    except OntodaError as exc:
        return {"ok": False, "error": {"code": exc.code, "message": exc.message, "hint": exc.hint}}
    except Exception as exc:  # noqa: BLE001 — the model should see failures as data
        logger.exception("tool %s failed", name)
        return {"ok": False, "error": {"code": "internal_error", "message": str(exc)[:200]}}


class DemoAgent:
    """A minimal pull-based agent loop over the five Ontoda tools."""

    def __init__(
        self,
        service: OntodaService,
        chat: ChatClient,
        max_turns: int = 8,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        self._service = service
        self._chat = chat
        self._max_turns = max_turns
        self._system_prompt = system_prompt

    def run(self, question: str) -> str:
        messages: list[dict] = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": question},
        ]
        for _ in range(self._max_turns):
            result = self._chat.complete(messages, TOOL_SPECS)
            if not result.tool_calls:
                return result.content or ""
            assistant = {"role": "assistant", "content": result.content}
            if result.tool_calls:
                assistant["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["function"]["name"],
                            "arguments": tc["function"]["arguments"],
                        },
                    }
                    for tc in result.tool_calls
                ]
            messages.append(assistant)
            for tc in result.tool_calls:
                name = tc["function"]["name"]
                try:
                    arguments = json.loads(tc["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    arguments = {}
                outcome = _run_tool(self._service, name, arguments)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps(outcome, ensure_ascii=False, default=str),
                    }
                )
        return "max turns reached without a final answer"
