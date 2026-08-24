"""The oda CLI."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

from ...tbox.loader import TBoxError, load_tbox


def _run_validate(path: str, as_json: bool, strict: bool = False) -> int:
    try:
        tbox = load_tbox(path, strict=strict)
    except TBoxError as exc:
        if as_json:
            print(json.dumps({"ok": False, "errors": exc.errors or [str(exc)]}, indent=2))
        else:
            print(f"\u2717 {exc}", file=sys.stderr)
            for err in exc.errors or []:
                print(f"  - {err}", file=sys.stderr)
        return 1

    summary = {
        "object_types": len(tbox.object_types),
        "properties": sum(len(ot.properties) for ot in tbox.object_types.values()),
        "links": sum(len(ot.links) for ot in tbox.object_types.values()),
        "actions": sum(len(ot.actions) for ot in tbox.object_types.values()),
    }
    if as_json:
        print(json.dumps({"ok": True, "strict": strict, "summary": summary, "warnings": tbox.warnings}, indent=2))
    else:
        print(f"\u2713 {path}: valid T-Box")
        if strict:
            print("  strict contract checks passed")
        print(
            f"  object types: {summary['object_types']}, properties: {summary['properties']}, "
            f"links: {summary['links']}, actions: {summary['actions']}"
        )
        for warning in tbox.warnings:
            print(f"  \u26a0 {warning}")
    return 0


def _run_tbox_lint(args: argparse.Namespace) -> int:
    """Run deterministic, non-blocking T-Box quality lint rules."""
    from ...tbox.lint import lint_tbox, summarize_findings

    tbox = load_tbox(args.path)
    findings = lint_tbox(tbox)
    summary = summarize_findings(findings)

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "summary": summary,
                    "findings": [finding.to_dict() for finding in findings],
                },
                indent=2,
            )
        )
    elif not findings:
        print(f"✓ {args.path}: no lint findings")
    else:
        count = len(findings)
        noun = "finding" if count == 1 else "findings"
        print(f"⚠ {args.path}: {count} lint {noun}")
        for finding in findings:
            print(f"  - [{finding.severity}] {finding.code} {finding.path}: {finding.message}")
            print(f"    hint: {finding.hint}")

    if args.fail_on == "warning" and findings:
        return 1
    return 0


def _run_docs(args: argparse.Namespace) -> int:
    """Synchronize or verify generated agent-facing tool contracts."""
    from ..rest.contracts import check_artifacts, sync_artifacts

    root = args.root.resolve()
    if args.docs_command == "sync":
        for path in sync_artifacts(root):
            print(path.relative_to(root))
        return 0
    stale = check_artifacts(root)
    if not stale:
        print("✓ generated agent tool contracts are current")
        return 0
    for path in stale:
        print(f"✗ stale generated artifact: {path}", file=sys.stderr)
    print("run `oda docs sync` to regenerate them", file=sys.stderr)
    return 1


def _add_service_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        default=None,
        help="path to the oda.config.yaml (env ODA_CONFIG; default: ./oda.config.yaml)",
    )
    parser.add_argument(
        "--tbox",
        default=None,
        help="path to the T-Box YAML (env ODA_TBOX; default: oda.yaml)",
    )
    parser.add_argument(
        "--abox",
        default=None,
        help="A-Box PostgreSQL DSN (env ODA_ABOX; required for service commands)",
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="deprecated alias for --abox (env ODA_DSN)",
    )
    parser.add_argument(
        "--allow-write-actions",
        action="store_true",
        default=os.environ.get("ODA_ALLOW_WRITE_ACTIONS") == "1",
        help="permit write actions without approval (dangerous; default: off)",
    )
    parser.add_argument(
        "--embedding-model",
        default=None,
        help="embedding model name (env ODA_EMBEDDING_MODEL)",
    )
    parser.add_argument(
        "--embedding-base-url",
        default=None,
        help="OpenAI-compatible embeddings base URL (env ODA_EMBEDDING_BASE_URL)",
    )
    parser.add_argument(
        "--embedding-api-key",
        default=None,
        help="embeddings API key (env ODA_EMBEDDING_API_KEY; never commit)",
    )


def _add_abox_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        default=None,
        help="path to the oda.config.yaml (env ODA_CONFIG; default: ./oda.config.yaml)",
    )
    parser.add_argument(
        "--abox",
        default=None,
        help="A-Box PostgreSQL DSN (env ODA_ABOX)",
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="deprecated alias for --abox (env ODA_DSN)",
    )


def _load_config(args: argparse.Namespace):
    """Load the central config once per command and cache it on args."""
    from ...runtime.config import load_config

    if getattr(args, "_config_obj", None) is None:
        args._config_obj = load_config(getattr(args, "config", None))
    return args._config_obj


def _require_dsn(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    config = _load_config(args)
    if not (
        getattr(args, "abox", None)
        or getattr(args, "dsn", None)
        or config.effective_abox
        or os.environ.get("ODA_ABOX")
        or os.environ.get("ODA_DSN")
    ):
        parser.error("--abox is required (or set ODA_ABOX / config abox)")


def _resolve_abox(args: argparse.Namespace) -> str:
    config = _load_config(args)
    dsn = (
        getattr(args, "abox", None)
        or getattr(args, "dsn", None)
        or config.effective_abox
        or os.environ.get("ODA_ABOX")
        or os.environ.get("ODA_DSN")
    )
    if not dsn:
        raise SystemExit("error: --abox is required (or set ODA_ABOX / config abox)")
    return dsn


def _resolve_tbox(args: argparse.Namespace) -> str:
    config = _load_config(args)
    return (
        getattr(args, "tbox", None)
        or config.tbox
        or os.environ.get("ODA_TBOX")
        or "oda.yaml"
    )


def _make_service(args: argparse.Namespace):
    from ...application.service import OdaService
    from ...context.recall.factory import embedder_from_env

    config = _load_config(args)
    tbox = _resolve_tbox(args)
    dsn = _resolve_abox(args)
    embedder = embedder_from_env(
        model=args.embedding_model,
        base_url=args.embedding_base_url,
        api_key=args.embedding_api_key,
        config=config,
    )
    return OdaService.from_config(
        tbox,
        dsn,
        allow_write_actions=args.allow_write_actions,
        embedder=embedder,
        statement_timeout_ms=config.engine.statement_timeout_ms,
    )


def _run_serve(args: argparse.Namespace) -> int:
    import uvicorn

    _require_dsn(args, _SERVE_PARSER)
    from ...runtime.tenants import TenantRegistry
    from ..rest.app import create_app

    tenants_path = os.environ.get("ODA_TENANTS")
    if tenants_path:
        registry = TenantRegistry.from_tenants_file(tenants_path)
        print(f"\u2713 {len(registry._factories)} tenant(s) from {tenants_path}")
    else:
        api_key = args.api_key or os.environ.get("ODA_API_KEY", "dev")
        registry = TenantRegistry.single(
            args.tbox,
            _resolve_abox(args),
            api_key=api_key,
            allow_write_actions=args.allow_write_actions,
        )
        print(f"\u2713 single tenant, API key: {api_key!r}")

    from ...runtime.tracing import init_tracing

    if os.environ.get("ODA_OTEL_ENDPOINT"):
        init_tracing("oda", use_console=False)
        print(f"\u2713 OpenTelemetry traces -> {os.environ['ODA_OTEL_ENDPOINT']}")

    app = create_app(registry)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _mcp_client_config(args: argparse.Namespace) -> dict:
    """Return a portable stdio MCP client config for the current service inputs."""
    command_args = ["--directory", str(Path.cwd().resolve()), "run", "oda", "mcp"]
    if getattr(args, "config", None):
        command_args.extend(["--config", args.config])
    command_args.extend(["--tbox", _resolve_tbox(args), "--abox", _resolve_abox(args)])
    if getattr(args, "allow_write_actions", False):
        command_args.append("--allow-write-actions")
    if getattr(args, "embedding_model", None):
        command_args.extend(["--embedding-model", args.embedding_model])
    if getattr(args, "embedding_base_url", None):
        command_args.extend(["--embedding-base-url", args.embedding_base_url])
    return {"mcpServers": {"oda": {"command": "uv", "args": command_args}}}


def _format_readiness_checks(readiness: dict) -> str:
    checks = readiness.get("checks") or {}
    if not checks:
        return "no checks returned"
    return ", ".join(f"{name}={status}" for name, status in checks.items())


def _run_mcp_smoke_test(args: argparse.Namespace) -> int:
    _require_dsn(args, _MCP_PARSER)
    from ..rest.contracts import TOOL_CONTRACTS

    print("MCP client config:")
    print(json.dumps(_mcp_client_config(args), indent=2))
    print()

    tool_names = [contract.name for contract in TOOL_CONTRACTS if contract.mcp_exposed]
    print(f"Tools: {len(tool_names)} tools")
    print(", ".join(tool_names))
    print()

    try:
        service = _make_service(args)
        readiness = service.readiness()
    except Exception as exc:
        print(f"✗ readiness: failed to initialize service: {exc}", file=sys.stderr)
        return 1

    if not readiness.get("ok"):
        print(f"✗ readiness: {_format_readiness_checks(readiness)}", file=sys.stderr)
        return 1
    print(f"✓ readiness: {_format_readiness_checks(readiness)}")

    try:
        result = service.recall("music customer invoice", top_k=3)
    except Exception as exc:
        print(f"✗ recall_ontology smoke: {exc}", file=sys.stderr)
        return 1

    names = [str(card.get("name")) for card in result.get("cards", []) if card.get("name")]
    if not names:
        print("✗ recall_ontology smoke: no concept cards returned", file=sys.stderr)
        return 1
    print(f"✓ recall_ontology smoke: ok ({', '.join(names)})")
    print()
    print("Copy the MCP client config above into Claude Desktop, Cursor, pi, or another MCP-capable client.")
    return 0


def _run_mcp(args: argparse.Namespace) -> int:
    if args.print_config:
        if args.mcp_command == "smoke-test":
            _MCP_PARSER.error("--print-config cannot be combined with smoke-test")
        _require_dsn(args, _MCP_PARSER)
        print(json.dumps(_mcp_client_config(args), indent=2))
        return 0
    if args.mcp_command == "smoke-test":
        return _run_mcp_smoke_test(args)

    _require_dsn(args, _MCP_PARSER)
    from ..mcp import create_mcp

    service = _make_service(args)
    mcp = create_mcp(service, host=args.host, port=args.port)
    mcp.run(transport=args.transport)
    return 0


def _run_inspect_db(args: argparse.Namespace) -> int:
    """Inspect the physical A-Box source without generating a T-Box."""
    _require_dsn(args, _INSPECT_DB_PARSER)
    import sqlalchemy as sa

    from ...abox.inspection import inspect_database, render_inspection_text

    dsn = _resolve_abox(args)
    engine = sa.create_engine(dsn)
    try:
        report = inspect_database(
            engine,
            schemas=args.schema,
            include_views=args.include_views,
            sample_limit=args.sample_limit,
            profile_columns=not args.no_column_profile,
        )
    finally:
        engine.dispose()

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render_inspection_text(report), end="")
    return 0


def _run_drift_check(args: argparse.Namespace) -> int:
    _require_dsn(args, _DRIFT_PARSER)
    import sqlalchemy as sa

    from ...runtime.config import load_config
    from ...tbox.drift import check_mapping
    from ...tbox.loader import load_tbox

    config = load_config(args.config)
    tbox_path = args.tbox or config.tbox or os.environ.get("ODA_TBOX") or "oda.yaml"
    dsn = _resolve_abox(args)
    tbox = load_tbox(tbox_path)
    engine = sa.create_engine(dsn)
    try:
        issues = check_mapping(engine, tbox)
    finally:
        engine.dispose()
    if args.json:
        print(json.dumps({"ok": not issues, "issues": [i.__dict__ for i in issues]}, indent=2))
    elif issues:
        print(f"\u2717 {len(issues)} mapping issue(s) in {args.tbox}:", file=sys.stderr)
        for issue in issues:
            print(f"  - {issue.path}: {issue.message}", file=sys.stderr)
        return 1
    else:
        print(f"\u2713 {args.tbox}: mappings match the database")
    return 0


def _run_approvals(args: argparse.Namespace) -> int:
    _require_dsn(args, _APPROVALS_PARSER)
    import sqlalchemy as sa

    from ...abox.actions import store as actions

    dsn = _resolve_abox(args)
    engine = sa.create_engine(dsn)
    try:
        if args.approval_cmd == "list":
            for item in actions.list_approvals(engine, status=args.status):
                print(
                    f"#{item['id']} {item['status']:<8} {item['concept']}.{item['action']} "
                    f"key={item['instance_key']} args={json.dumps(item['args'], sort_keys=True)}"
                )
            return 0
        status = "approved" if args.approval_cmd == "approve" else "denied"
        if actions.set_approval_status(engine, args.id, status):
            print(f"\u2713 approval #{args.id} {status}")
            return 0
        print(f"\u2717 approval #{args.id} not found or already decided", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


def _run_index(args: argparse.Namespace) -> int:
    _require_dsn(args, _INDEX_PARSER)
    from ...context.recall.snapshots import register

    service = _make_service(args)
    service._ensure_indexed()
    register(service._engine, service.snapshot_hash)
    print(
        f"\u2713 indexed snapshot {service.snapshot_hash[:12]}\u2026 "
        f"({len(service.tbox.object_types)} object types)"
    )
    return 0


def _run_snapshots(args: argparse.Namespace) -> int:
    _require_dsn(args, _SNAPSHOTS_PARSER)
    import sqlalchemy as sa

    from ...context.recall.snapshots import gc_snapshots, list_snapshots

    dsn = _resolve_abox(args)
    engine = sa.create_engine(dsn)
    try:
        if args.snapshot_cmd == "list":
            snapshots = list_snapshots(engine)
            if not snapshots:
                print("(no snapshots indexed)")
            for s in snapshots:
                print(
                    f"{s['snapshot_hash'][:12]}\u2026  created={s['created_at']} "
                    f"last_indexed={s['last_indexed_at']}"
                )
            return 0
        if args.snapshot_cmd == "gc":
            removed = gc_snapshots(engine, older_than_days=args.older_than_days)
            print(f"\u2713 collected {removed} stale snapshot(s)")
            return 0
    finally:
        engine.dispose()
    return 2


def _run_eval_recall(args: argparse.Namespace) -> int:
    _require_dsn(args, _EVAL_PARSER)
    import yaml

    from ...context.recall.eval import evaluate

    with open(args.golden, encoding="utf-8") as handle:
        golden = yaml.safe_load(handle) or []
    service = _make_service(args)
    service._ensure_indexed()

    def recall_fn(query: str, top_k: int) -> list[dict]:
        return service.recall(query, top_k=top_k, threshold=args.threshold)["cards"]

    result = evaluate(golden, recall_fn, k=args.k)
    for item in result.queries:
        print(
            f"{item.query!r:28} p@{args.k}={item.precision_at_k:.2f} "
            f"r@{args.k}={item.recall_at_k:.2f} hits={item.hits}"
        )
    agg = result.aggregate()
    print(
        f"\nmean p@{args.k}={agg['mean_precision_at_k']:.2f}  "
        f"mean r@{args.k}={agg['mean_recall_at_k']:.2f}"
    )
    if args.min_precision is not None and agg["mean_precision_at_k"] < args.min_precision:
        print(
            f"\u2717 mean precision below gate {args.min_precision}",
            file=sys.stderr,
        )
        return 1
    if args.min_recall is not None and agg["mean_recall_at_k"] < args.min_recall:
        print(f"\u2717 mean recall below gate {args.min_recall}", file=sys.stderr)
        return 1
    return 0


def _chat_settings(args: argparse.Namespace):
    """Resolve chat config (args > env > config) shared by demo and web."""
    from dotenv import load_dotenv

    load_dotenv()
    config = _load_config(args)
    chat_base = (
        args.chat_base_url
        or os.environ.get("ODA_CHAT_BASE_URL")
        or config.chat.base_url
    )
    chat_model = (
        args.chat_model
        or os.environ.get("ODA_CHAT_MODEL")
        or config.chat.model
    )
    chat_key = args.chat_api_key or os.environ.get("ODA_CHAT_API_KEY") or config.chat.api_key
    chat_timeout = args.chat_timeout or float(
        os.environ.get("ODA_CHAT_TIMEOUT") or config.agent.chat_timeout
    )
    max_turns = args.max_turns or int(
        os.environ.get("ODA_MAX_TURNS") or config.agent.max_turns
    )
    return chat_base, chat_key, chat_model, chat_timeout, max_turns, config


def _require_chat(args: argparse.Namespace) -> int:
    chat_base, chat_key, chat_model, *_ = _chat_settings(args)
    if not chat_base:
        print("\u2717 ODA_CHAT_BASE_URL (or config chat.base_url) is not set", file=sys.stderr)
        return 1
    if not chat_model:
        print("\u2717 ODA_CHAT_MODEL (or config chat.model) is not set", file=sys.stderr)
        return 1
    if not chat_key:
        print("\u2717 ODA_CHAT_API_KEY (or config chat.api_key) is not set", file=sys.stderr)
        return 1
    return 0


def _run_web(args: argparse.Namespace) -> int:
    import uvicorn

    from dotenv import load_dotenv

    from ...agent import ChatClient
    from ...application.service import OdaService
    from ..web import create_web_app

    load_dotenv()

    # No dsn/chat required up front: the page resolves them. Resolve the
    # editable defaults now (env/config > hardcoded Chinook localhost).
    config = _load_config(args)
    defaults = {
        "tbox": (
            args.tbox or config.tbox or os.environ.get("ODA_TBOX")
            or "examples/chinook/tbox.yaml"
        ),
        "abox": (
            args.abox or args.dsn or config.effective_abox
            or os.environ.get("ODA_ABOX") or os.environ.get("ODA_DSN")
            or "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
        ),
        "chat": {
            "model": args.chat_model or os.environ.get("ODA_CHAT_MODEL") or config.chat.model or "",
            "base_url": args.chat_base_url or os.environ.get("ODA_CHAT_BASE_URL") or config.chat.base_url or "",
            "api_key": args.chat_api_key or os.environ.get("ODA_CHAT_API_KEY") or config.chat.api_key or "",
        },
        "embedding": {
            "model": args.embedding_model or os.environ.get("ODA_EMBEDDING_MODEL") or config.embedding.model or "",
            "base_url": args.embedding_base_url or os.environ.get("ODA_EMBEDDING_BASE_URL") or config.embedding.base_url or "",
            "api_key": args.embedding_api_key or os.environ.get("ODA_EMBEDDING_API_KEY") or config.embedding.api_key or "",
        },
    }
    chat_timeout = args.chat_timeout or float(
        os.environ.get("ODA_CHAT_TIMEOUT") or config.agent.chat_timeout
    )

    def service_factory(tbox: str, abox: str, embedding_cfg: dict):
        from ...context.recall.factory import embedder_from_env

        embedder = embedder_from_env(
            model=embedding_cfg.get("model"),
            base_url=embedding_cfg.get("base_url"),
            api_key=embedding_cfg.get("api_key"),
        )
        return OdaService.from_config(
            tbox, abox, embedder=embedder, config=config
        )

    def chat_factory(chat_cfg: dict):
        return ChatClient(
            chat_cfg["base_url"], chat_cfg["api_key"], chat_cfg["model"],
            timeout=chat_timeout,
        )

    app = create_web_app(service_factory, chat_factory, defaults, agent_config=config.agent)

    class ShutdownAwareServer(uvicorn.Server):
        """Tell long-lived SSE responses to end before graceful shutdown."""

        def handle_exit(self, sig, frame) -> None:
            app.state.shutdown_requested.set()
            super().handle_exit(sig, frame)

    print(f"\u2713 oda demo --web at http://{args.host}:{args.port}")
    server = ShutdownAwareServer(uvicorn.Config(app, host=args.host, port=args.port))
    try:
        server.run()
    except KeyboardInterrupt:
        # Uvicorn re-raises its first captured SIGINT after a clean shutdown.
        pass
    return 0


def _run_demo(args: argparse.Namespace) -> int:
    # The REPL accepts its connection settings from the repository's .env.
    # Load it before validating the A-Box DSN, not only later in
    # _chat_settings(), so ODA_ABOX / legacy ODA_DSN are visible here too.
    from dotenv import load_dotenv

    load_dotenv()
    _require_dsn(args, _DEMO_PARSER)
    from ...agent import ChatClient, DemoAgent

    if _require_chat(args):
        return 1
    chat_base, chat_key, chat_model, chat_timeout, max_turns, config = _chat_settings(args)
    service = _make_service(args)
    trace = None
    if args.verbose:
        from ...agent import TracePrinter

        trace = TracePrinter()
    agent = DemoAgent(
        service,
        ChatClient(chat_base, chat_key, chat_model, timeout=chat_timeout),
        trace=trace,
        max_turns=max_turns,
    )
    print(f"\u2713 demo agent ready (model={chat_model}); tools: recall/expand/query/action/domains\n")

    if args.question:
        answer = agent.run(args.question)
        service.record_question(
            args.question, succeeded=agent.last_outcome == "answer",
            attempts=agent.last_attempts,
        )
        if agent.last_outcome == "clarify":
            print(f"\u26a0 clarification needed: {answer}")
            print("(start an interactive session to answer it)")
        else:
            print(answer)
            _print_checks(agent.last_checks)
            _print_grounding(agent.last_grounding)
        return 0

    from ...agent import Conversation

    def _make_conversation(trace_cb):
        return Conversation(
            service,
            ChatClient(chat_base, chat_key, chat_model, timeout=chat_timeout),
            trace=trace_cb,
            max_turns=max_turns,
            agent_config=config.agent,
        )

    conversation = _make_conversation(trace)
    print("Ask a question about the ontology ('quit' to exit; follow-ups keep context):")
    while True:
        try:
            question = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not question:
            continue
        if question.lower() in {"quit", "exit"}:
            break
        answer = conversation.ask(question)
        service.record_question(
            question, succeeded=conversation.last_outcome == "answer",
            attempts=conversation.last_attempts,
        )
        if conversation.last_outcome == "clarify":
            print(f"\u2753 {answer}")
        else:
            print(answer)
            _print_checks(conversation.last_checks)
            _print_grounding(conversation.last_grounding)
        print()
    return 0


def _run_demo_trace(args: argparse.Namespace) -> int:
    """Batch-run demo questions and write objective tool-failure traces."""
    from dotenv import load_dotenv

    from ...agent import ChatClient
    from ...agent.demo_trace import (
        load_trace_questions,
        run_demo_trace,
        summarize_records,
        write_jsonl,
    )

    load_dotenv()
    _require_dsn(args, _DEMO_TRACE_PARSER)
    if _require_chat(args):
        return 1

    chat_base, chat_key, chat_model, chat_timeout, max_turns, config = _chat_settings(args)
    service = _make_service(args)
    questions = load_trace_questions(args.questions)
    records = run_demo_trace(
        questions,
        service,
        ChatClient(chat_base, chat_key, chat_model, timeout=chat_timeout),
        max_turns=max_turns,
        agent_config=config.agent,
    )
    write_jsonl(args.jsonl, records)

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


def _print_checks(checks: list) -> None:
    """A plain-text self-check summary for the one-shot / line REPL paths."""
    if not checks:
        return
    by_status: dict[str, int] = {}
    for check in checks:
        by_status[check["status"]] = by_status.get(check["status"], 0) + 1
    summary = ", ".join(
        f"{by_status.get(s, 0)} {s}" for s in ("verified", "contradicted", "unverifiable")
        if by_status.get(s)
    )
    print(f"[self-check] {summary}")


def _print_grounding(grounding: dict) -> None:
    """A plain-text grounding summary for the one-shot / line REPL paths."""
    concepts = grounding.get("concepts") or []
    rows = grounding.get("rows")
    if rows is None and not concepts:
        return
    parts = []
    if concepts:
        parts.append(f"concepts: {', '.join(concepts)}")
    if rows is not None:
        row_text = f"query: {rows} rows"
        if grounding.get("truncated"):
            row_text += " (truncated)"
        parts.append(row_text)
    if grounding.get("refs"):
        parts.append(f"refs: {grounding['refs']}")
    print(f"[grounding] {' | '.join(parts)}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(argv) if argv is not None else sys.argv[1:]
    formatter = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(
        prog="oda",
        description=(
            "Oda ontology service tooling.\n\n"
            "Use Oda to validate ontology T-Boxes, inspect PostgreSQL A-Box sources, "
            "run REST/MCP services, and launch the reference demo agent."
        ),
        epilog="""Command groups:
  Service entrypoints:
    demo          run the reference agent as a Web UI or line REPL
    serve         expose ontology tools over REST
    mcp           expose ontology tools over MCP

  T-Box tools:
    validate      validate a T-Box YAML file
    tbox-lint     review T-Box ontology quality with non-blocking warnings
    docs          sync or check generated tool-contract docs
    index         build the semantic recall index for a T-Box
    snapshots     list or prune indexed T-Box snapshots
    eval-recall   evaluate ontology recall against a golden query set

  A-Box and mapping tools:
    inspect-db    inspect a PostgreSQL source before ontology authoring
    drift-check   compare T-Box mappings with the physical database schema

  Operations:
    approvals     review pending write-action approvals

Run `oda <command> --help` for command-specific options.""",
        formatter_class=formatter,
    )
    sub = parser.add_subparsers(dest="command", required=True, title="Commands")

    pv = sub.add_parser(
        "validate",
        help="validate a T-Box YAML file",
        description="Validate a T-Box YAML file and print a compact model summary.",
        formatter_class=formatter,
    )
    pv.add_argument(
        "path",
        nargs="?",
        default="oda.yaml",
        help="path to the T-Box YAML (default: oda.yaml)",
    )
    pv.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    pv.add_argument(
        "--strict",
        action="store_true",
        help="also enforce production service-contract readiness checks",
    )

    plint = sub.add_parser(
        "tbox-lint",
        help="review T-Box ontology quality with non-blocking warnings",
        description=(
            "Review a valid T-Box for deterministic ontology quality warnings. "
            "This command does not call an LLM and does not judge subjective quality "
            "as a hard validation error."
        ),
        formatter_class=formatter,
    )
    plint.add_argument(
        "path",
        nargs="?",
        default="oda.yaml",
        help="path to the T-Box YAML (default: oda.yaml)",
    )
    plint.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    plint.add_argument(
        "--fail-on",
        choices=["none", "warning"],
        default="none",
        help="exit non-zero when findings reach this severity (default: none)",
    )

    pdocs = sub.add_parser(
        "docs",
        help="sync or check generated tool-contract docs",
        description=(
            "Synchronize or verify generated agent-facing tool contracts. "
            "Use `check` in CI and `sync` after changing tool schemas."
        ),
        formatter_class=formatter,
    )
    pdocs_sub = pdocs.add_subparsers(dest="docs_command", required=True)
    for docs_command in ("sync", "check"):
        pdocs_child = pdocs_sub.add_parser(
            docs_command,
            help=f"{docs_command} generated tool-contract artifacts",
            formatter_class=formatter,
        )
        pdocs_child.add_argument(
            "--root", type=Path, default=Path.cwd(),
            help="repository root containing docs/ (default: current directory)",
        )

    ps = sub.add_parser(
        "serve",
        help="run the REST API for ontology tools",
        description=(
            "Run the Oda REST API. Agents and applications can call the same "
            "ontology tool contracts over HTTP, with optional API-key tenancy."
        ),
        formatter_class=formatter,
    )
    _add_service_args(ps)
    ps.add_argument("--host", default="127.0.0.1", help="bind host (default: 127.0.0.1)")
    ps.add_argument("--port", type=int, default=8000, help="bind port (default: 8000)")
    ps.add_argument(
        "--api-key",
        default=None,
        help="single-tenant API key (env ODA_API_KEY; default 'dev'). "
        "Set ODA_TENANTS to a tenants YAML for multi-tenancy.",
    )

    pm = sub.add_parser(
        "mcp",
        help="run the MCP server for ontology tools",
        description=(
            "Run the Oda MCP server. Use stdio for local agent integration or "
            "streamable-http for networked MCP clients.\n\n"
            "Integration helpers:\n"
            "  oda mcp --print-config    print copyable MCP client configuration\n"
            "  oda mcp smoke-test        validate config, list tools, and run recall"
        ),
        formatter_class=formatter,
    )
    pm.add_argument(
        "mcp_command",
        nargs="?",
        choices=["smoke-test"],
        default=None,
        help="optional MCP helper command; omit it to run the server",
    )
    _add_service_args(pm)
    pm.add_argument(
        "--print-config",
        action="store_true",
        help="print copyable MCP client configuration and exit",
    )
    pm.add_argument("--host", default="127.0.0.1", help="bind host for streamable-http (default: 127.0.0.1)")
    pm.add_argument("--port", type=int, default=8001, help="bind port for streamable-http (default: 8001)")
    pm.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport (default: stdio)",
    )

    pidb = sub.add_parser(
        "inspect-db",
        help="inspect a PostgreSQL source before ontology authoring",
        description=(
            "Inspect the physical PostgreSQL A-Box source without generating a T-Box. "
            "The report includes tables, views, columns, keys, foreign keys, row counts, "
            "bounded column profiles, and source-role hints for human ontology design."
        ),
        formatter_class=formatter,
    )
    _add_abox_args(pidb)
    pidb.add_argument(
        "--schema",
        action="append",
        default=None,
        help="schema to inspect; repeat for multiple schemas (default: public if present)",
    )
    pidb.add_argument("--include-views", action="store_true", help="include views as inspectable relations")
    pidb.add_argument("--sample-limit", type=int, default=5, help="sample values per column, capped at 20")
    pidb.add_argument("--no-column-profile", action="store_true", help="skip null/distinct/sample column profiling")
    pidb.add_argument("--json", action="store_true", help="emit machine-readable JSON")

    pd = sub.add_parser(
        "drift-check",
        help="compare T-Box mappings with the physical database schema",
        description=(
            "Check whether object, property, and link bindings in the T-Box still match "
            "the connected PostgreSQL schema. Use this before deployment or after source "
            "database migrations."
        ),
        formatter_class=formatter,
    )
    _add_service_args(pd)
    pd.add_argument("--json", action="store_true", help="emit machine-readable JSON")

    pa = sub.add_parser(
        "approvals",
        help="manage pending write-action approvals",
        description=(
            "Manage pending write-action approvals. Reads do not need approval; "
            "write-action records can be listed, approved, or denied from this command."
        ),
        formatter_class=formatter,
    )
    _common = argparse.ArgumentParser(add_help=False)
    _add_abox_args(_common)
    pasub = pa.add_subparsers(dest="approval_cmd", required=True)
    pal = pasub.add_parser("list", parents=[_common], help="list approval records", formatter_class=formatter)
    pal.add_argument("--status", default=None, choices=["pending", "approved", "denied"], help="filter by approval status")
    pap = pasub.add_parser("approve", parents=[_common], help="approve a pending write action", formatter_class=formatter)
    pap.add_argument("id", type=int, help="approval id")
    pad = pasub.add_parser("deny", parents=[_common], help="deny a pending write action", formatter_class=formatter)
    pad.add_argument("id", type=int, help="approval id")

    pi = sub.add_parser(
        "index",
        help="build the semantic recall index for a T-Box",
        description=(
            "Build or refresh the semantic recall index for the selected T-Box.\n\n"
            "Use this after changing the T-Box, changing embedding settings, or before "
            "starting a deployment that should not pay indexing cost on first request."
        ),
        formatter_class=formatter,
    )
    _add_service_args(pi)

    psn = sub.add_parser(
        "snapshots",
        help="list or prune indexed T-Box snapshots",
        description=(
            "Manage indexed T-Box snapshots. Snapshots identify T-Box content versions "
            "used by the recall index."
        ),
        formatter_class=formatter,
    )
    psn_common = argparse.ArgumentParser(add_help=False)
    _add_abox_args(psn_common)
    psnsub = psn.add_subparsers(dest="snapshot_cmd", required=True)
    psn_list = psnsub.add_parser("list", parents=[psn_common], help="list indexed snapshots", formatter_class=formatter)
    psn_gc = psnsub.add_parser("gc", parents=[psn_common], help="prune old snapshots", formatter_class=formatter)
    psn_gc.add_argument("--older-than-days", type=int, default=30, help="prune snapshots older than this many days (default: 30)")

    pe = sub.add_parser(
        "eval-recall",
        help="evaluate ontology recall against a golden query set",
        description=(
            "Evaluate ontology recall against a golden query set. Each golden case maps "
            "a natural-language query to expected T-Box concept names, then reports "
            "precision@k and recall@k."
        ),
        formatter_class=formatter,
    )
    _add_service_args(pe)
    pe.add_argument("--golden", required=True, help="golden set YAML: [{query, expected: [...]}]")
    pe.add_argument("--k", type=int, default=3, help="top-k (default: 3)")
    pe.add_argument("--threshold", type=float, default=0.4, help="semantic threshold")
    pe.add_argument("--min-precision", type=float, default=None, help="CI gate: min mean precision@k")
    pe.add_argument("--min-recall", type=float, default=None, help="CI gate: min mean recall@k")

    def _add_chat_args(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--chat-model", default=None, help="demo-only chat model (env ODA_CHAT_MODEL)")
        parser.add_argument(
            "--chat-base-url",
            default=None,
            help="demo-only chat base URL (env ODA_CHAT_BASE_URL)",
        )
        parser.add_argument(
            "--chat-api-key",
            default=None,
            help="demo-only chat API key (env ODA_CHAT_API_KEY)",
        )
        parser.add_argument(
            "--chat-timeout", type=float, default=None,
            help="demo-only chat read timeout in seconds (env ODA_CHAT_TIMEOUT; default 300)",
        )
        parser.add_argument(
            "--max-turns", type=int, default=None,
            help="demo-only tool-loop turns per question (env ODA_MAX_TURNS; default 8)",
        )

    pdemo = sub.add_parser(
        "demo",
        help="run the reference demo agent",
        description=(
            "Run the reference demo agent. By default this starts the browser UI; "
            "use --cli for a terminal REPL or one-shot question."
        ),
        formatter_class=formatter,
    )
    _add_service_args(pdemo)
    pdemo.add_argument("--question", default=None, help="ask one question and exit")
    _add_chat_args(pdemo)
    pdemo.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="show compact agent lifecycle trace; use oda demo --web for expandable details",
    )
    demo_mode = pdemo.add_mutually_exclusive_group()
    demo_mode.add_argument(
        "--web",
        dest="demo_mode",
        action="store_const",
        const="web",
        default="web",
        help="run the browser UI (default)",
    )
    demo_mode.add_argument(
        "--cli",
        dest="demo_mode",
        action="store_const",
        const="cli",
        help="run the line REPL / one-shot CLI demo",
    )
    pdemo.add_argument("--host", default="127.0.0.1", help="web bind host (default 127.0.0.1)")
    pdemo.add_argument("--port", type=int, default=8002, help="web bind port (default 8002)")
    pdemo_sub = pdemo.add_subparsers(dest="demo_command", title="Demo subcommands")
    pdemo_trace = pdemo_sub.add_parser(
        "trace",
        help="batch-run demo questions and write tool-failure trace JSONL",
        description=(
            "Batch-run the reference demo agent against a YAML question file and "
            "write one JSON object per question. This command records objective "
            "tool-call failures and their recovered/fatal status; it does not judge "
            "answer correctness."
        ),
        formatter_class=formatter,
    )
    pdemo_trace.add_argument(
        "questions",
        help="YAML file with questions: {questions: [{id?, question}, ...]}",
    )
    _add_service_args(pdemo_trace)
    _add_chat_args(pdemo_trace)
    pdemo_trace.add_argument(
        "--jsonl",
        required=True,
        help="output JSONL path; one trace summary object per question",
    )

    if argv and argv[0] == "demo" and any(
        option.startswith("-v") and option not in {"-v", "--verbose"}
        for option in argv[1:]
    ):
        pdemo.error("-vv/-vvv are no longer supported; use -v or oda demo --web")
    args = parser.parse_args(argv)

    # stash the parsers so the run handlers can call parser.error on bad args
    global _SERVE_PARSER, _MCP_PARSER, _INSPECT_DB_PARSER, _DRIFT_PARSER, _APPROVALS_PARSER, _INDEX_PARSER
    global _SNAPSHOTS_PARSER, _EVAL_PARSER, _DEMO_PARSER, _DEMO_TRACE_PARSER
    _SERVE_PARSER = ps
    _MCP_PARSER = pm
    _INSPECT_DB_PARSER = pidb
    _DRIFT_PARSER = pd
    _APPROVALS_PARSER = pa
    _INDEX_PARSER = pi
    _SNAPSHOTS_PARSER = psn
    _EVAL_PARSER = pe
    _DEMO_PARSER = pdemo
    _DEMO_TRACE_PARSER = pdemo_trace

    if args.command == "validate":
        return _run_validate(args.path, args.json, strict=args.strict)
    if args.command == "tbox-lint":
        return _run_tbox_lint(args)
    if args.command == "docs":
        return _run_docs(args)
    try:
        if args.command == "serve":
            return _run_serve(args)
        if args.command == "mcp":
            return _run_mcp(args)
        if args.command == "inspect-db":
            return _run_inspect_db(args)
        if args.command == "drift-check":
            return _run_drift_check(args)
        if args.command == "approvals":
            return _run_approvals(args)
        if args.command == "index":
            return _run_index(args)
        if args.command == "snapshots":
            return _run_snapshots(args)
        if args.command == "eval-recall":
            return _run_eval_recall(args)
        if args.command == "demo":
            if getattr(args, "demo_command", None) == "trace":
                return _run_demo_trace(args)
            if args.demo_mode == "cli":
                return _run_demo(args)
            return _run_web(args)
    except (ValueError, TBoxError) as exc:
        print(f"\u2717 {exc}", file=sys.stderr)
        return 1
    return 2


_SERVE_PARSER: Optional[argparse.ArgumentParser] = None
_MCP_PARSER: Optional[argparse.ArgumentParser] = None
_INSPECT_DB_PARSER: Optional[argparse.ArgumentParser] = None
_DRIFT_PARSER: Optional[argparse.ArgumentParser] = None
_APPROVALS_PARSER: Optional[argparse.ArgumentParser] = None
_INDEX_PARSER: Optional[argparse.ArgumentParser] = None
_SNAPSHOTS_PARSER: Optional[argparse.ArgumentParser] = None
_EVAL_PARSER: Optional[argparse.ArgumentParser] = None
_DEMO_PARSER: Optional[argparse.ArgumentParser] = None
_DEMO_TRACE_PARSER: Optional[argparse.ArgumentParser] = None
