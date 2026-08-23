"""Reference demo agent (F1-B): a minimal pull-based agent loop.

The agent is deliberately agent-agnostic: it talks to any OpenAI-compatible
``/chat/completions`` endpoint and uses the five Oda tools as plain
function calls. It demonstrates the core interaction model — the model
pulls ontology content into its context via ``recall_ontology`` /
``query_ontology`` and only then answers.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

import httpx

from .errors import OdaError
from .api.contracts import demo_tool_specs
from .query.dsl import Query
from .config import DEFAULT_CONFIG, AgentConfig
from .service import OdaService
from pydantic import ValidationError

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
_QUERY_DSL_AGGREGATE_EXAMPLE = (
    '{"select": "Invoice", "group_by": ["customer.country"], '
    '"aggregate": [{"function": "sum", "property": "total"}], '
    '"having": {"sum_total": {"$gt": 100}}, '
    '"order_by": [{"property": "sum_total", "direction": "desc"}], "limit": 10}'
)
_QUERY_DSL_TOP_N_EXAMPLE = (
    '{"select": "InvoiceLine", '
    '"group_by": ["track.genre.name", "track.name"], '
    '"aggregate": [{"function": "sum", "property": "quantity", "alias": "sold"}], '
    '"top_n": {"partition_by": ["track.genre.name"], '
    '"order_by": [{"property": "sold", "direction": "desc"}], "per_group": 5}, '
    '"order_by": [{"property": "track.genre.name"}]}'
)

SYSTEM_PROMPT = (
    "You are an agent grounded in the Oda ontology service. The ontology "
    "describes the domain's object types, properties, links, and actions.\n\n"
    "Workflow:\n"
    "1. If the question needs domain concepts, call recall_ontology with a "
    "short query to discover the relevant object types (you get concept "
    "cards).\n"
    "2. Call expand to read a concept's full definition (properties, links, "
    "incoming links, actions, row count). If a question involves two concepts, "
    "call relate(concept_a, concept_b) to discover the join chain between them. "
    "To see what concepts exist in a domain, call list_concepts(domain). If you "
    "are not sure which concept has a certain field, call property_lookup(field) "
    "to find it. Before filtering or grouping by a property, call "
    "column_stats(concept, property) to understand its coverage and range, and "
    "call property_values to see its actual values and counts (never guess enum "
    "values). For analytical or "
    "multi-concept questions, prefer plan_query(intent, hints) to compile "
    "validated candidate queries, review them, then run with query_ontology "
    "rather than hand-writing DSL. Before reporting a key number in your final "
    "answer, call verify(query, claims) to confirm it against the data.\n"
    "3. If a request contains several sub-goals (e.g. look up, then compare, "
    "then act, or a conditional 'if X then Y'), decompose it yourself into "
    "ordered sub-goals — lookup / analysis / assertion / action / explanation — "
    "and work through them one at a time, using intermediate results for "
    "dependent or conditional steps.\n"
    "4. Call query_ontology to fetch actual instances; write precise filters. "
    "The query DSL supports filtering, sorting, pagination, one-level "
    "traverse, AND aggregation (group_by + sum/avg/count/min/max + having) — "
    "use group_by/aggregate for analytical questions like totals or "
    "rankings across rows. Always pass include_refs: true so every row you "
    "cite carries an attribution ref (row key + query fingerprint).\n"
    "5. For analytical questions not expressible in the DSL (e.g. custom "
    "joins or window functions), check whether an object type has a read "
    "action that computes the answer (expand the type to see its actions); "
    "invoke_action with a read action when available.\n"
    "6. invoke_action only for permissioned operations (write actions may be "
    "blocked by approval — report that to the user).\n"
    "7. If no action, view, or DSL query can answer, say so honestly and "
    "suggest adding a SQL view or read action — never fabricate numbers.\n"
    "8. If the user's intent is ambiguous — recall finds no strong match, "
    "plan_query has no candidates, or you cannot tell which concept or "
    "instance they mean — do NOT guess. Output exactly one line starting "
    "with [clarify] followed by a concise question, then stop. Your "
    "clarification will come back as a normal user message; then continue "
    "the task normally. Clarify at most twice per conversation.\n"
    "9. When a tool call fails (ok: false), retry ONCE with corrected "
    "arguments (fix the reported error_code — e.g. unknown_concept, "
    "validation_error, query_too_expensive). If it still fails, switch "
    "approach instead of repeating: simplify the query, drop filters, "
    "change the concept, or use a read action. Never call the same failing "
    "arguments twice in a row.\n"
    "Answer in the user's language using the T-Box names you found; never "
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
                    "threshold": {"type": "number", "description": "Semantic similarity threshold (default 0.4)."},
                    "token_budget": {"type": "integer", "description": "Result token budget (default 2000)."},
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
            "description": (
                "Fetch A-Box instances with a structured JSON query. "
                "IMPORTANT: project only accepts flat property names of the select "
                "type; for linked-object fields use traverse (e.g. "
                "{\"link\": \"customer\", \"project\": [\"first_name\"]}) — 1:N "
                "traverse returns a list. For date ranges use operators on the date "
                "property, e.g. \"invoice_date\": {\"$gte\": \"2023-01-01\", "
                "\"$lt\": \"2024-01-01\"} (dates as YYYY-MM-DD)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        **_QUERY_DSL_SCHEMA,
                        "description": (
                            "The query DSL object (see schema). Fetch example: "
                            + _QUERY_DSL_EXAMPLE
                            + ". Aggregation example: "
                            + _QUERY_DSL_AGGREGATE_EXAMPLE
                            + ". Top-N per group example: "
                            + _QUERY_DSL_TOP_N_EXAMPLE
                            + ". Median: "
                            + '{"function": "median", "property": "total"}' 
                        ),
                    },
                    "cursor": {"type": "string", "description": "Pagination cursor."},
                    "digest": {
                        "type": "boolean",
                        "description": "Include a summary (shape, preview, value distributions). Default true.",
                    },
                    "include_refs": {
                        "type": "boolean",
                        "description": (
                            "Attach answer-level attribution refs: each row gets "
                            "{row_key, fingerprint, schema_ver}; aggregation results "
                            "get a query-level ref. Use true when the answer will "
                            "cite exact rows. Default false."
                        ),
                    },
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
                    "dry_run": {
                        "type": "boolean",
                        "description": "Preview the effect without applying it: SQL "
                        "effects run inside a rolled-back transaction, HTTP effects "
                        "return the request that would be sent. Default false.",
                    },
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
    {
        "type": "function",
        "function": {
            "name": "property_values",
            "description": (
                "Distinct values of a property (with counts), or of all scalar "
                "properties when property is omitted. Use to discover the actual "
                "values before writing where/group_by filters (e.g. the list of "
                "genre names)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string"},
                    "property": {"type": "string", "description": "Optional property path (e.g. genre.name)."},
                    "limit": {"type": "integer"},
                },
                "required": ["concept"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sample",
            "description": (
                "Return a few real instances of a concept (default projection) "
                "to see the data shape and example values before writing a query."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string"},
                    "limit": {"type": "integer", "description": "Number of rows (default 5, max 20)."},
                },
                "required": ["concept"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "plan_query",
            "description": (
                "Compile a natural-language intent into validated candidate DSL "
                "queries. Provide the intent plus optional hints (concepts you "
                "already found, group_by property paths, aggregate measures). The "
                "result is 1-3 executable candidate queries to review, then run "
                "with query_ontology."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "intent": {"type": "string"},
                    "hints": {
                        "type": "object",
                        "description": "Optional anchors: {concepts, path, group_by, aggregate, filter, top_n, order_by, limit}.",
                    },
                },
                "required": ["intent"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify",
            "description": (
                "Re-run a query and check asserted claims against the result, "
                "so a reported number can be checked against the data. claims = "
                '[{path, op (=, !=, >, <, >=, <=, ~=), value, tolerance?, where?}].'
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "object"},
                    "claims": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["query", "claims"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "relate",
            "description": (
                "Find the link paths between two T-Box concepts (how to connect "
                "concept_a to concept_b through object types). Returns paths with "
                "per-hop instance counts. Use this to discover the join chain "
                "before writing a query."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "concept_a": {"type": "string"},
                    "concept_b": {"type": "string"},
                },
                "required": ["concept_a", "concept_b"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "property_lookup",
            "description": (
                "Reverse T-Box index: given a property name, return every object "
                "type that declares it (with its type and description). Use to "
                "answer 'which concept has the total field?' without expanding "
                "concepts one by one."
            ),
            "parameters": {
                "type": "object",
                "properties": {"property": {"type": "string"}},
                "required": ["property"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_concepts",
            "description": (
                "All object types (optionally within one domain), each with a "
                "one-line description. Complements ontology_domains: domains give "
                "the areas, this lists the concepts inside one."
            ),
            "parameters": {
                "type": "object",
                "properties": {"domain": {"type": "string", "description": "Optional domain filter."}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "column_stats",
            "description": (
                "Data-shape statistics for a concept's property (or all its direct "
                "properties when omitted): row count, non-null, distinct, null "
                "rate, and min/max/avg for numeric columns. Use before filtering "
                "or grouping to understand value coverage and ranges."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string"},
                    "property": {"type": "string", "description": "Optional property name; omit for all direct properties."},
                },
                "required": ["concept"],
            },
        },
    },
]

# Keep the exported name stable for existing OpenAI-compatible clients, but
# derive the actual function surface from the canonical tool-contract registry.
TOOL_SPECS = demo_tool_specs()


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


def _run_tool(service: OdaService, name: str, arguments: dict) -> dict:
    """Execute one tool; failures are returned as data, never raised."""
    try:
        if name == "recall_ontology":
            data = service.recall(**arguments)
        elif name == "expand":
            data = service.expand(arguments["concept"])
        elif name == "query_ontology":
            data = service.query(
                arguments["query"],
                arguments.get("cursor"),
                arguments.get("digest", True),
                arguments.get("include_refs", False),
            )
        elif name == "invoke_action":
            data = service.invoke_action(
                arguments["concept"],
                arguments["action"],
                arguments["key"],
                arguments.get("args"),
                arguments.get("idempotency_key"),
                arguments.get("approval_id"),
                dry_run=arguments.get("dry_run", False),
            )
        elif name == "ontology_domains":
            data = service.domains()
        elif name == "relate":
            data = service.relate(arguments["concept_a"], arguments["concept_b"])
        elif name == "property_lookup":
            data = service.property_lookup(arguments["property"])
        elif name == "list_concepts":
            data = service.list_concepts(arguments.get("domain"))
        elif name == "column_stats":
            data = service.column_stats(
                arguments["concept"], arguments.get("property")
            )
        elif name == "property_values":
            data = service.property_values(
                arguments["concept"], arguments.get("property"), arguments.get("limit", 50)
            )
        elif name == "sample":
            data = service.sample(arguments["concept"], arguments.get("limit", 5))
        elif name == "plan_query":
            data = service.plan_query(arguments["intent"], arguments.get("hints"))
        elif name == "verify":
            data = service.verify(arguments["query"], arguments["claims"])
        else:
            return {"ok": False, "error": {"code": "unknown_concept", "message": f"unknown tool {name!r}"}}
        return {"ok": True, "data": data}
    except OdaError as exc:
        return {"ok": False, "error": {"code": exc.code, "message": exc.message, "hint": exc.hint}}
    except ValidationError as exc:
        details = [
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors()
        ]
        return {"ok": False, "error": {"code": "validation_error", "message": "; ".join(details)}}
    except Exception as exc:  # noqa: BLE001 — the model should see failures as data
        logger.exception("tool %s failed", name)
        return {"ok": False, "error": {"code": "internal_error", "message": str(exc)[:200]}}


WIND_DOWN_PROMPT = (
    "You have no more tool calls available. Answer the original question now "
    "using the information already gathered; if something is missing, say so "
    "explicitly instead of guessing."
)


def _last_query_items(messages: list[dict]) -> list[dict]:
    """The items of the most recent successful query_ontology result.

    Walked backwards over the tool messages so the self-checker grounds the
    answer against the last data the model actually saw.
    """
    for message in reversed(messages):
        if message.get("role") != "tool":
            continue
        try:
            payload = json.loads(message["content"])
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        data = payload.get("data") if payload.get("ok") else None
        items = (data or {}).get("items")
        if isinstance(items, list):
            return items
    return []


def _last_grounding(messages: list[dict], checks: list[dict]) -> dict:
    """A user-facing summary of how the answer was produced.

    Walked backwards over the tool messages: the concepts recalled, the
    last query's row count/truncation, the number of rows carrying
    attribution refs, and the self-check verdicts.
    """
    grounding: dict = {
        "concepts": [],
        "rows": None,
        "truncated": False,
        "refs": 0,
    }
    for message in reversed(messages):
        if message.get("role") != "tool":
            continue
        try:
            payload = json.loads(message["content"])
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        data = payload.get("data") if payload.get("ok") else None
        if not isinstance(data, dict):
            continue
        cards = data.get("cards")
        if isinstance(cards, list) and cards:
            grounding["concepts"] = [c.get("name") for c in cards][:6]
        items = data.get("items")
        if isinstance(items, list):
            grounding["rows"] = len(items)
            grounding["truncated"] = bool(data.get("truncated"))
            grounding["refs"] = sum(
                1 for it in items if isinstance(it, dict) and "ref" in it
            )
    if checks:
        grounding["checks"] = {
            status: sum(1 for c in checks if c.get("status") == status)
            for status in ("verified", "contradicted", "unverifiable")
        }
    else:
        grounding["checks"] = None
    return grounding


def _complete_turn(
    service: OdaService,
    chat: ChatClient,
    messages: list[dict],
    max_turns: int,
    trace: Optional[Callable[[str, dict], None]] = None,
    outcome: Optional[dict] = None,
    attempts: Optional[list] = None,
    max_parallel_tools: Optional[int] = None,
) -> str:
    """Run the tool loop over *messages* until the model answers directly.

    When the turn budget is exhausted mid-loop, a final no-tool request
    forces an answer from the data already gathered instead of failing.
    ``outcome``/``attempts`` (when given) receive the turn's result kind and
    the tool-call trace, for feedback recording.
    """
    if max_parallel_tools is None:
        max_parallel_tools = DEFAULT_CONFIG.agent.max_parallel_tools

    for turn in range(max_turns):
        if trace is not None:
            trace(
                "chat_request",
                {
                    "message_count": len(messages),
                    "estimated_tokens": len(
                        json.dumps(messages, ensure_ascii=False, default=str)
                    )
                    // 4,
                    "messages": json.dumps(messages, ensure_ascii=False, default=str),
                },
            )
        try:
            result = chat.complete(messages, TOOL_SPECS)
        except OdaError as exc:
            # chat-level failures degrade to a message instead of crashing
            if outcome is not None:
                outcome["kind"] = "chat_error"
            return f"[chat error] {exc.message}"
        if not result.tool_calls:
            content = (result.content or "").strip()
            if content.startswith("[clarify]"):
                if outcome is not None:
                    outcome["kind"] = "clarify"
                return content[len("[clarify]"):].strip()
            if outcome is not None:
                outcome["kind"] = "answer"
            return result.content or ""
        if trace is not None:
            trace(
                "llm_tool_calls",
                {
                    "calls": [
                        {
                            "id": tc["id"],
                            "name": tc["function"]["name"],
                            "arguments": tc["function"]["arguments"],
                        }
                        for tc in result.tool_calls
                    ]
                },
            )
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
        # Parse the round's tool calls, then execute them — in parallel when
        # the model emitted several independent calls (it decided they are
        # independent by sending them in one round), serial otherwise.
        parsed = []
        for tc in result.tool_calls:
            name = tc["function"]["name"]
            try:
                arguments = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            parsed.append((tc["id"], name, arguments))

        if len(parsed) == 1:
            outcomes = [
                (call_id, name, args, _run_tool(service, name, args))
                for call_id, name, args in parsed
            ]
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(parsed), max_parallel_tools)
            ) as pool:
                future_map = {
                    pool.submit(_run_tool, service, name, args): (call_id, name, args)
                    for call_id, name, args in parsed
                }
                outcomes = []
                for future in concurrent.futures.as_completed(future_map):
                    call_id, name, args = future_map[future]
                    outcomes.append((call_id, name, args, future.result()))

        # Results join the history in the original tool_call order, each
        # attached to its own id.
        order = {call_id: i for i, (call_id, _, _) in enumerate(parsed)}
        outcomes.sort(key=lambda item: order[item[0]])

        for call_id, name, arguments, tool_outcome in outcomes:
            if attempts is not None:
                attempts.append(
                    {
                        "tool": name,
                        "arguments": arguments,
                        "ok": tool_outcome.get("ok"),
                        "error_code": (tool_outcome.get("error") or {}).get("code"),
                    }
                )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(tool_outcome, ensure_ascii=False, default=str),
                }
            )
        if turn == max_turns - 1:
            # budget exhausted: one final request without tools
            messages.append({"role": "user", "content": WIND_DOWN_PROMPT})
            try:
                final = chat.complete(messages, [])
            except OdaError as exc:
                if outcome is not None:
                    outcome["kind"] = "chat_error"
                return f"[chat error] {exc.message}"
            if outcome is not None:
                outcome["kind"] = "wound_down"
            return final.content or "[no answer produced]"
    if outcome is not None:
        outcome["kind"] = "exhausted"
    return "max turns reached without a final answer"


class DemoAgent:
    """A minimal pull-based agent loop over the five Oda tools.

    Each ``run`` call starts a fresh session (no memory between calls).
    Use ``Conversation`` for multi-turn dialogues.
    """

    def __init__(
        self,
        service: OdaService,
        chat: ChatClient,
        max_turns: Optional[int] = None,
        system_prompt: str = SYSTEM_PROMPT,
        trace: Optional[Callable[[str, dict], None]] = None,
        agent_config: Optional[AgentConfig] = None,
    ) -> None:
        agent_config = agent_config or DEFAULT_CONFIG.agent
        self._service = service
        self._chat = chat
        self._max_turns = max_turns if max_turns is not None else agent_config.max_turns
        self._max_parallel_tools = agent_config.max_parallel_tools
        self._system_prompt = system_prompt
        self._trace = trace
        self.last_outcome: str = ""
        self.last_attempts: list[dict] = []
        self.last_checks: list[dict] = []
        self.last_grounding: dict = {}
        if trace is not None:
            service.set_listener(trace)

    def run(self, question: str) -> str:
        messages: list[dict] = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": question},
        ]
        outcome: dict = {}
        attempts: list[dict] = []
        answer = _complete_turn(
            self._service, self._chat, messages, self._max_turns, self._trace,
            outcome=outcome, attempts=attempts,
            max_parallel_tools=self._max_parallel_tools,
        )
        self.last_outcome = outcome.get("kind", "unknown")
        self.last_attempts = attempts
        self.last_checks = self._self_check(answer, messages)
        self.last_grounding = _last_grounding(messages, self.last_checks)
        return answer

    @staticmethod
    def _self_check(answer: str, messages: list[dict]) -> list[dict]:
        from .self_check import check_answer

        items = _last_query_items(messages)
        return check_answer(answer, items) if items else []


class Conversation:
    """A multi-turn pull-based dialogue over the Oda tools.

    ``ask`` appends each question to the running history, so follow-ups
    can reference earlier answers (e.g. "and who is that customer?").
    """

    def __init__(
        self,
        service: OdaService,
        chat: ChatClient,
        max_turns: Optional[int] = None,
        system_prompt: str = SYSTEM_PROMPT,
        trace: Optional[Callable[[str, dict], None]] = None,
        agent_config: Optional[AgentConfig] = None,
    ) -> None:
        agent_config = agent_config or DEFAULT_CONFIG.agent
        self._service = service
        self._chat = chat
        self._max_turns = max_turns if max_turns is not None else agent_config.max_turns
        self._max_parallel_tools = agent_config.max_parallel_tools
        self._max_clarifications = agent_config.max_clarifications
        self._messages: list[dict] = [{"role": "system", "content": system_prompt}]
        self._trace = trace
        self.last_outcome: str = ""
        self.last_attempts: list[dict] = []
        self.last_checks: list[dict] = []
        self.last_grounding: dict = {}
        self._clarify_count: int = 0
        if trace is not None:
            service.set_listener(trace)

    def ask(self, question: str) -> str:
        self._messages.append({"role": "user", "content": question})
        outcome: dict = {}
        attempts: list[dict] = []
        answer = _complete_turn(
            self._service, self._chat, self._messages, self._max_turns, self._trace,
            outcome=outcome, attempts=attempts,
            max_parallel_tools=self._max_parallel_tools,
        )
        kind = outcome.get("kind", "unknown")
        if kind == "clarify":
            self._clarify_count += 1
            if self._clarify_count > self._max_clarifications:
                kind = "answer"  # capped: [clarify] output becomes the answer
            self._messages.append({"role": "assistant", "content": f"[clarify] {answer}"})
        else:
            self._messages.append({"role": "assistant", "content": answer})
        self.last_outcome = kind
        self.last_attempts = attempts
        self.last_checks = DemoAgent._self_check(answer, self._messages)
        self.last_grounding = _last_grounding(self._messages, self.last_checks)
        return answer


class TracePrinter:
    """Human-readable step trace (verbose mode), with detail levels.

    level 1: one line per step (tool calls, recalled cards, SQL, row counts).
    level 2: + full tool results and per-turn LLM message summaries.
    level 3: + raw LLM messages and SQL with literal values.
    Prints to stderr so stdout stays clean for the answer.
    """

    def __init__(self, level: int = 1, stream: Any = None) -> None:
        import sys

        self.level = max(0, level)
        self._stream = stream or sys.stderr
        self._n = 0

    def _line(self, text: str) -> None:
        self._stream.write(text + "\n")

    def __call__(self, kind: str, payload: dict) -> None:
        self._n += 1
        n = self._n
        if kind == "llm_tool_calls":
            for call in payload.get("calls", []):
                args = call.get("arguments", "") or ""
                self._line(f"\u2502 [{n}] \u2699\ufe0f tool call {call['name']}({args})")
        elif kind == "chat_request":
            self._line(
                f"\u2502 [{n}] \u2192 LLM: {payload.get('message_count')} messages"
                f" (~{payload.get('estimated_tokens')} tokens)"
            )
            if self.level >= 3:
                self._line(f"\u2502     \u2514\u2500 messages: {payload.get('messages')}")
        elif kind == "recall":
            cards = payload.get("cards", [])
            summary = ", ".join(f"{c['name']}({c['score']:.2f})" for c in cards)
            self._line(
                f"\u2502 [{n}] \U0001F3AF recall_ontology({payload.get('query')!r})\n"
                f"\u2502     \u2514\u2500 recalled {len(cards)} cards: {summary}"
            )
            if self.level >= 2 and cards:
                for c in cards:
                    self._line(
                        f"\u2502         - {c['name']}: {c.get('description', '')}"
                    )
        elif kind == "query":
            self._line(
                f"\u2502 [{n}] \U0001F4BE query_ontology(DSL: {json.dumps(payload.get('dsl'), ensure_ascii=False)})"
            )
            self._line(f"\u2502     \u2514\u2500 SQL: {payload.get('sql')}")
            if self.level >= 3:
                self._line(f"\u2502     \u2514\u2500 literal SQL: {payload.get('sql_literal')}")
            self._line(
                f"\u2502     \u2514\u2500 returned {payload.get('rows')} rows"
                + (" (truncated)" if payload.get("truncated") else "")
            )
            if self.level >= 2:
                for item in (payload.get("items") or [])[:5]:
                    self._line(f"\u2502         {json.dumps(item, ensure_ascii=False, default=str)}")
        elif kind == "expand":
            self._line(f"\u2502 [{n}] \U0001F4D6 expand({payload.get('concept')!r}) \u2192 definition")
        elif kind == "relate":
            self._line(
                f"\u2502 [{n}] \U0001F517 relate({payload.get('a')!r}, {payload.get('b')!r}) "
                f"\u2192 {payload.get('paths')} paths"
            )
        elif kind == "property_values":
            prop = payload.get("property") or "(all)"
            self._line(
                f"\u2502 [{n}] \U0001F4CB property_values({payload.get('concept')!r}, {prop!r}) "
                f"\u2192 {payload.get('values_count', payload.get('value_count', 0))} values"
            )
            if self.level >= 2:
                for v in (payload.get("values") or [])[:10]:
                    self._line(f"\u2502         {v.get('value')} = {v.get('count')}")
        elif kind == "sample":
            self._line(
                f"\u2502 [{n}] \U0001F50D sample({payload.get('concept')!r}) "
                f"\u2192 {payload.get('rows')} rows"
            )
            if self.level >= 2:
                for item in (payload.get("items") or [])[:3]:
                    self._line(f"\u2502         {json.dumps(item, ensure_ascii=False, default=str)}")
        elif kind == "action":
            result = payload.get("result", {})
            detail = (
                f"rows={result.get('rows')}"
                if result.get("rows") is not None
                else f"rowcount={result.get('rowcount')}"
            )
            self._line(
                f"\u2502 [{n}] \u26a1 invoke_action({payload.get('concept')}.{payload.get('action')} "
                f"key={payload.get('key')}) \u2192 {detail}"
            )
        self._stream.flush()
