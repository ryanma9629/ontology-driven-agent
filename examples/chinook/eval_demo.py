"""Non-public Chinook demo trace helper.

This script is intentionally scoped to the Chinook example. It batch-runs the
reference demo agent, records objective tool-call failures, and writes one JSON
object per question. It does not judge final answer correctness.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from oda.agent import ChatClient, DemoAgent  # noqa: E402
from oda.application.service import OdaService  # noqa: E402
from oda.context.recall.factory import embedder_from_env  # noqa: E402
from oda.runtime.config import AgentConfig, load_config  # noqa: E402


QUESTION_SUITES = {
    "objective": "examples/chinook/demo_questions_objective.yaml",
    "analysis": "examples/chinook/demo_questions_analysis.yaml",
    "boundary": "examples/chinook/demo_questions_boundary.yaml",
}


@dataclass(frozen=True)
class TraceQuestion:
    id: str
    question: str


def load_trace_questions(path: str | Path) -> list[TraceQuestion]:
    """Load demo trace questions from a YAML file.

    Expected shape:
    ``{questions: [{id?: str, question: str}, ...]}``. Missing ids are assigned
    as q1, q2, ... in file order.
    """
    source = Path(path)
    raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    items = raw.get("questions") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("demo trace YAML must contain a questions list")
    questions: list[TraceQuestion] = []
    for index, item in enumerate(items, 1):
        if isinstance(item, str):
            question_id, question = f"q{index}", item
        elif isinstance(item, dict):
            question = item.get("question")
            question_id = item.get("id") or f"q{index}"
        else:
            raise ValueError(f"question #{index} must be a string or mapping")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(f"question #{index} must have a non-empty question")
        questions.append(TraceQuestion(str(question_id), question.strip()))
    return questions


def default_questions_path(suite: str = "objective") -> str:
    try:
        return QUESTION_SUITES[suite]
    except KeyError as exc:
        raise ValueError(f"unknown question suite: {suite}") from exc


def _coerce_questions(questions: Sequence[TraceQuestion | dict[str, Any]]) -> list[TraceQuestion]:
    coerced: list[TraceQuestion] = []
    for index, question in enumerate(questions, 1):
        if isinstance(question, TraceQuestion):
            coerced.append(question)
            continue
        coerced.append(TraceQuestion(str(question.get("id") or f"q{index}"), str(question["question"])))
    return coerced


def _failure_records(events: list[tuple[str, dict]]) -> list[dict]:
    started: dict[str, dict] = {}
    statuses: dict[str, dict] = {}
    failures: list[dict] = []

    for kind, payload in events:
        if kind == "tool_started":
            started[payload["call_id"]] = {
                "tool": payload.get("name"),
                "arguments": payload.get("arguments") or {},
            }
        elif kind == "trace_status":
            for tool in payload.get("tools") or []:
                statuses[tool.get("call_id")] = tool

    for kind, payload in events:
        if kind != "tool_finished":
            continue
        result = payload.get("result") or {}
        if result.get("ok") is not False:
            continue
        call_id = payload.get("call_id")
        error = result.get("error") or {}
        status = statuses.get(call_id, {}).get("status") or payload.get("failure_status") or "pending"
        start = started.get(call_id, {})
        failures.append(
            {
                "call_id": call_id,
                "tool": payload.get("name") or start.get("tool"),
                "arguments": start.get("arguments") or {},
                "error_code": error.get("code"),
                "message": error.get("message"),
                "hint": error.get("hint"),
                "status": status,
            }
        )
    return failures


def _record(
    question: TraceQuestion,
    answer: str,
    outcome: str,
    attempts: list[dict],
    events: list[tuple[str, dict]],
) -> dict:
    failures = _failure_records(events)
    return {
        "id": question.id,
        "question": question.question,
        "outcome": outcome,
        "answer": answer,
        "tool_calls": sum(1 for kind, _ in events if kind == "tool_started"),
        "failed_tool_calls": len(failures),
        "recovered_tool_calls": sum(1 for failure in failures if failure.get("status") == "recovered"),
        "fatal_tool_calls": sum(1 for failure in failures if failure.get("status") == "fatal"),
        "failures": failures,
        "attempts": attempts,
    }


def run_demo_trace(
    questions: Sequence[TraceQuestion | dict[str, Any]],
    service: OdaService,
    chat: ChatClient,
    *,
    max_turns: int | None = None,
    agent_config: AgentConfig | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[dict]:
    """Run each question through a fresh DemoAgent and collect objective trace data."""
    records: list[dict] = []
    items = _coerce_questions(questions)
    total = len(items)
    for index, question in enumerate(items, 1):
        if progress is not None:
            progress(f"→ [{index}/{total}] {question.id}: {question.question}")
        events: list[tuple[str, dict]] = []
        agent = DemoAgent(
            service,
            chat,
            max_turns=max_turns,
            agent_config=agent_config,
            trace=lambda kind, payload: events.append((kind, payload)),
        )
        answer = agent.run(question.question)
        record = _record(question, answer, agent.last_outcome, agent.last_attempts, events)
        records.append(record)
        if progress is not None:
            progress(
                f"  ✓ {question.id}: outcome={record['outcome']} "
                f"tool_calls={record['tool_calls']} failed={record['failed_tool_calls']}"
            )
    return records


def write_jsonl(path: str | Path, records: Iterable[dict]) -> None:
    """Write one JSON object per line."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def summarize_records(records: Sequence[dict]) -> dict:
    """Return aggregate counts for terminal display."""
    modes: dict[tuple[str, str], int] = {}
    for record in records:
        for failure in record.get("failures") or []:
            key = (str(failure.get("tool")), str(failure.get("error_code")))
            modes[key] = modes.get(key, 0) + 1
    return {
        "questions": len(records),
        "tool_calls": sum(int(record.get("tool_calls") or 0) for record in records),
        "failed_tool_calls": sum(int(record.get("failed_tool_calls") or 0) for record in records),
        "recovered_tool_calls": sum(int(record.get("recovered_tool_calls") or 0) for record in records),
        "fatal_tool_calls": sum(int(record.get("fatal_tool_calls") or 0) for record in records),
        "top_failure_modes": [
            {"tool": tool, "error_code": error_code, "count": count}
            for (tool, error_code), count in sorted(
                modes.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
            )
        ],
    }


def _resolve_abox(args: argparse.Namespace, config) -> str:
    dsn = args.abox or args.dsn or config.effective_abox or os.environ.get("ODA_ABOX") or os.environ.get("ODA_DSN")
    if not dsn:
        raise ValueError("--abox is required (or set ODA_ABOX / config abox)")
    return dsn


def _resolve_tbox(args: argparse.Namespace, config) -> str:
    return args.tbox or config.tbox or os.environ.get("ODA_TBOX") or "examples/chinook/tbox.yaml"


def _chat_settings(args: argparse.Namespace, config):
    chat_base = args.chat_base_url or os.environ.get("ODA_CHAT_BASE_URL") or config.chat.base_url
    chat_model = args.chat_model or os.environ.get("ODA_CHAT_MODEL") or config.chat.model
    chat_key = args.chat_api_key or os.environ.get("ODA_CHAT_API_KEY") or config.chat.api_key
    chat_timeout = args.chat_timeout or float(os.environ.get("ODA_CHAT_TIMEOUT") or config.agent.chat_timeout)
    max_turns = args.max_turns or int(os.environ.get("ODA_MAX_TURNS") or config.agent.max_turns)
    if not chat_base:
        raise ValueError("ODA_CHAT_BASE_URL (or config chat.base_url) is not set")
    if not chat_model:
        raise ValueError("ODA_CHAT_MODEL (or config chat.model) is not set")
    if not chat_key:
        raise ValueError("ODA_CHAT_API_KEY (or config chat.api_key) is not set")
    return chat_base, chat_key, chat_model, chat_timeout, max_turns


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="examples/chinook/eval-demo.sh",
        description=(
            "Run Chinook demo questions and write tool-failure trace JSONL. "
            "This example helper records tool failures only; it does not judge answer correctness."
        ),
    )
    parser.add_argument(
        "--suite",
        choices=sorted(QUESTION_SUITES),
        default="objective",
        help="built-in Chinook question suite (default: objective)",
    )
    parser.add_argument(
        "--questions",
        default=None,
        help="custom YAML question file; overrides --suite",
    )
    parser.add_argument(
        "--jsonl",
        default="runs/chinook-demo-trace.jsonl",
        help="output JSONL path (default: runs/chinook-demo-trace.jsonl)",
    )
    parser.add_argument("--config", default=None, help="path to oda.config.yaml (env ODA_CONFIG)")
    parser.add_argument("--tbox", default=None, help="path to Chinook T-Box YAML (default: examples/chinook/tbox.yaml)")
    parser.add_argument("--abox", default=None, help="A-Box PostgreSQL DSN (env ODA_ABOX)")
    parser.add_argument("--dsn", default=None, help="deprecated alias for --abox (env ODA_DSN)")
    parser.add_argument(
        "--allow-write-actions",
        action="store_true",
        default=os.environ.get("ODA_ALLOW_WRITE_ACTIONS") == "1",
        help="permit write actions without approval (dangerous; default: off)",
    )
    parser.add_argument("--embedding-model", default=None, help="embedding model name (env ODA_EMBEDDING_MODEL)")
    parser.add_argument(
        "--embedding-base-url",
        default=None,
        help="OpenAI-compatible embeddings base URL (env ODA_EMBEDDING_BASE_URL)",
    )
    parser.add_argument("--embedding-api-key", default=None, help="embeddings API key (env ODA_EMBEDDING_API_KEY)")
    parser.add_argument("--chat-model", default=None, help="chat model (env ODA_CHAT_MODEL)")
    parser.add_argument("--chat-base-url", default=None, help="chat base URL (env ODA_CHAT_BASE_URL)")
    parser.add_argument("--chat-api-key", default=None, help="chat API key (env ODA_CHAT_API_KEY)")
    parser.add_argument("--chat-timeout", type=float, default=None, help="chat read timeout seconds")
    parser.add_argument("--max-turns", type=int, default=None, help="tool-loop turns per question")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv()
        args = build_parser().parse_args(argv)
        config = load_config(args.config)
        dsn = _resolve_abox(args, config)
        tbox = _resolve_tbox(args, config)
        chat_base, chat_key, chat_model, chat_timeout, max_turns = _chat_settings(args, config)
        embedder = embedder_from_env(
            model=args.embedding_model,
            base_url=args.embedding_base_url,
            api_key=args.embedding_api_key,
            config=config,
        )
        service = OdaService.from_config(
            tbox,
            dsn,
            allow_write_actions=args.allow_write_actions,
            embedder=embedder,
            statement_timeout_ms=config.engine.statement_timeout_ms,
        )
        questions_path = args.questions or default_questions_path(args.suite)
        questions = load_trace_questions(questions_path)
        print("Chinook demo trace run")
        print(f"suite: {args.suite}" + (" (custom questions override)" if args.questions else ""))
        print(f"questions: {questions_path} ({len(questions)} items)")
        print(f"tbox: {tbox}")
        print(f"jsonl: {args.jsonl}")
        print(f"chat model: {chat_model}")
        print("")
        records = run_demo_trace(
            questions,
            service,
            ChatClient(chat_base, chat_key, chat_model, timeout=chat_timeout),
            max_turns=max_turns,
            agent_config=config.agent,
            progress=print,
        )
        write_jsonl(args.jsonl, records)
    except ValueError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1

    summary = summarize_records(records)
    print(f"✓ wrote {summary['questions']} trace record(s) to {args.jsonl}")
    print(
        f"tool calls: {summary['tool_calls']}  "
        f"failed: {summary['failed_tool_calls']}  "
        f"recovered: {summary['recovered_tool_calls']}  "
        f"fatal: {summary['fatal_tool_calls']}"
    )
    if summary["top_failure_modes"]:
        print("top failures:")
        for item in summary["top_failure_modes"][:10]:
            print(f"  - {item['tool']} {item['error_code']}: {item['count']}")
    else:
        print("top failures: none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
