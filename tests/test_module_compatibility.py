"""Canonical module boundaries after the internal package migration."""

from __future__ import annotations

import importlib.util

import pytest


def _missing(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is None
    except ModuleNotFoundError as exc:
        # A removed parent package also proves this dotted module is absent.
        # Do not hide an unrelated missing dependency inside a present package.
        if exc.name and (module == exc.name or module.startswith(exc.name + ".")):
            return True
        raise


def test_canonical_application_agent_modules_are_importable() -> None:
    from oda.agent import ChatClient, Conversation, DemoAgent, TracePrinter
    from oda.agent.conversation import Conversation as ConversationModule
    from oda.agent.conversation import DemoAgent as DemoAgentModule
    from oda.agent.prompts import SYSTEM_PROMPT, TOOL_SPECS
    from oda.agent.tool_runner import _run_tool
    from oda.application.service import OdaService

    assert ChatClient.__module__ == "oda.agent.chat"
    assert TracePrinter.__module__ == "oda.agent.trace"
    assert (Conversation, DemoAgent) == (ConversationModule, DemoAgentModule)
    assert isinstance(SYSTEM_PROMPT, str)
    assert isinstance(TOOL_SPECS, list)
    assert callable(_run_tool)
    assert OdaService.__module__ == "oda.application.service"


def test_canonical_transport_runtime_modules_are_importable() -> None:
    from oda.runtime.config import load_config
    from oda.runtime.metrics import Metrics
    from oda.runtime.tenants import TenantRegistry
    from oda.runtime.tracing import init_tracing
    from oda.transport.cli.main import main
    from oda.transport.mcp import create_mcp
    from oda.transport.rest.app import create_app
    from oda.transport.rest.contracts import TOOL_CONTRACTS
    from oda.transport.rest.envelope import guard
    from oda.transport.web.app import create_web_app

    assert callable(create_app)
    assert callable(create_mcp)
    assert callable(create_web_app)
    assert callable(guard)
    assert callable(main)
    assert callable(load_config)
    assert Metrics.__module__ == "oda.runtime.metrics"
    assert TenantRegistry.__module__ == "oda.runtime.tenants"
    assert init_tracing.__module__ == "oda.runtime.tracing"
    assert TOOL_CONTRACTS


def test_canonical_abox_context_modules_are_importable() -> None:
    from oda.abox.backends import document, graph
    import oda.abox.actions as actions
    from oda.abox.actions.operations import ActionOperations
    from oda.abox.backends.document import BACKEND_FAMILY as document_family
    from oda.abox.backends.graph import BACKEND_FAMILY as graph_family
    from oda.abox.exploration import ExplorationOperations
    from oda.abox.modeled_sql.catalog import SemanticCatalog, compile_semantic_catalog
    from oda.abox.modeled_sql.execute import ModeledSqlExecutor, execute_modeled_sql
    from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
    from oda.context.recall import RecallIndex
    from oda.context.relate import relate_paths

    assert not hasattr(actions, "ensure_tables")
    assert ActionOperations.__module__ == "oda.abox.actions.operations"
    assert ExplorationOperations.__module__ == "oda.abox.exploration"
    assert SemanticCatalog.__module__ == "oda.abox.modeled_sql.catalog"
    assert ModeledSqlExecutor.__module__ == "oda.abox.modeled_sql.execute"
    assert callable(compile_semantic_catalog)
    assert callable(execute_modeled_sql)
    assert callable(parse_and_validate_modeled_sql)
    assert graph_family == "graph"
    assert document_family == "document"
    assert RecallIndex.__module__ == "oda.context.recall.index"
    assert relate_paths.__module__ == "oda.context.relate"
    assert "validated Modeled SQL" in (document.__doc__ or "")
    assert "validated Modeled SQL" in (graph.__doc__ or "")
    assert "DSL-to-" not in (document.__doc__ or "")
    assert "DSL-to-" not in (graph.__doc__ or "")


def test_canonical_support_modules_are_importable() -> None:
    from oda.application.feedback_store import report
    from oda.context.recall.eval import evaluate
    from oda.context.recall.snapshots import register
    from oda.tbox.drift import check_mapping

    assert report.__module__ == "oda.application.feedback_store"
    assert evaluate.__module__ == "oda.context.recall.eval"
    assert register.__module__ == "oda.context.recall.snapshots"
    assert check_mapping.__module__ == "oda.tbox.drift"


@pytest.mark.parametrize(
    "module",
    [
        "oda.abox." + "query.dsl",
        "oda.abox.backends.relational.compiler",
        "oda.abox.backends.relational.executor",
        "oda.context.plan",
        "oda.context.planning",
        "oda.application.workflows",
    ],
)
def test_dsl_runtime_modules_are_removed(module: str) -> None:
    assert _missing(module), f"{module} should not remain as a query runtime"


def test_legacy_facade_modules_are_removed() -> None:
    for module in (
        "oda.actions",
        "oda.admission",
        "oda.api",
        "oda.cli",
        "oda.config",
        "oda.demo",
        "oda.digest",
        "oda.metrics",
        "oda.plan",
        "oda.query",
        "oda.recall",
        "oda.relate",
        "oda.service",
        "oda.tenants",
        "oda.tracing",
        "oda.verify",
        "oda.web",
        "oda.application.actions",
        "oda.application.exploration",
        "oda.application.planning",
        "oda.agent.reference",
        "oda.drift",
        "oda.eval",
        "oda.feedback",
        "oda.self_check",
        "oda.snapshots",
        "oda.context.verify",
        "oda.agent.self_check",
        "oda.agent.objectives",
        "oda.agent.demo_trace",
        "oda.abox." + "query.rewrite",
        "oda.abox." + "query.executor",
    ):
        assert _missing(module), f"{module} should not remain as a legacy facade"
