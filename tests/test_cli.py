"""CLI surface regression tests."""

import argparse
import importlib
import json
from pathlib import Path

import pytest

cli = importlib.import_module("oda.transport.cli.main")
main = cli.main


def test_demo_has_no_textual_tui_path() -> None:
    source = Path("src/oda/transport/cli/main.py").read_text(encoding="utf-8")
    dependencies = Path("pyproject.toml").read_text(encoding="utf-8")

    assert "OdaTUI" not in source
    assert "from .tui" not in source
    assert '"textual' not in dependencies
    assert not Path("src/oda/tui.py").exists()


def test_demo_accepts_two_verbose_levels(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["demo", "-vv", "--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "-v, --verbose" in help_text


def test_demo_rejects_more_than_two_verbose_levels() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["demo", "-vvv", "--help"])

    assert exc.value.code == 2


def test_demo_loads_dotenv_before_requiring_the_abox_dsn() -> None:
    source = Path("src/oda/transport/cli/main.py").read_text(encoding="utf-8")
    demo = source[source.index("def _run_demo"):]

    assert demo.index("load_dotenv()") < demo.index("_require_dsn(args, _DEMO_PARSER)")


def test_feedback_command_is_not_user_visible(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])

    assert exc.value.code == 0
    assert "feedback" not in capsys.readouterr().out


def test_feedback_command_is_rejected() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["feedback", "report"])

    assert exc.value.code == 2


def test_web_command_is_not_user_visible(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "demo,web" not in help_text
    assert "\n  web " not in help_text


def test_web_command_is_rejected(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_run_web", lambda args: 99)

    with pytest.raises(SystemExit) as exc:
        main(["web"])

    assert exc.value.code == 2


def test_inspect_db_command_is_not_user_visible_or_accepted(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])

    assert exc.value.code == 0
    assert "inspect-db" not in capsys.readouterr().out

    with pytest.raises(SystemExit) as rejected:
        main(["inspect-db"])

    assert rejected.value.code == 2


def test_demo_help_exposes_cli_and_web_modes(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["demo", "--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "--cli" in help_text
    assert "--web" in help_text
    assert "--host" in help_text
    assert "--port" in help_text
    assert "{trace}" not in help_text
    assert "Demo subcommands" not in help_text
    assert "batch-run demo questions" not in help_text


def test_demo_trace_subcommand_is_rejected() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["demo", "trace", "examples/chinook/demo_questions.yaml"])

    assert exc.value.code == 2


def test_demo_defaults_to_web(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_run_web", lambda args: 41)
    monkeypatch.setattr(cli, "_run_demo", lambda args: 42)

    assert main(["demo"]) == 41


def test_demo_cli_mode_uses_repl_runner(monkeypatch) -> None:
    monkeypatch.setattr(cli, "_run_web", lambda args: 41)
    monkeypatch.setattr(cli, "_run_demo", lambda args: 42)

    assert main(["demo", "--cli"]) == 42


def test_demo_chat_key_does_not_fallback_to_embedding_key(monkeypatch) -> None:
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda: None)
    monkeypatch.delenv("ODA_CONFIG", raising=False)
    monkeypatch.delenv("ODA_CHAT_API_KEY", raising=False)
    monkeypatch.setenv("ODA_EMBEDDING_API_KEY", "embedding-key")
    monkeypatch.setenv("ODA_CHAT_MODEL", "chat-model")
    monkeypatch.setenv("ODA_CHAT_BASE_URL", "https://chat.example/v1")

    args = argparse.Namespace(
        config="/nonexistent.yaml",
        chat_api_key=None,
        chat_model=None,
        chat_base_url=None,
        chat_timeout=None,
        max_turns=None,
    )

    _, chat_key, _, _, _, _ = cli._chat_settings(args)
    assert chat_key is None


def test_validate_strict_passes_chinook_contract(capsys) -> None:
    code = main(["validate", "examples/chinook/tbox.yaml", "--strict"])

    assert code == 0
    output = capsys.readouterr().out
    assert "strict contract checks passed" in output


def test_mcp_print_config_outputs_copyable_client_json(capsys) -> None:
    code = main([
        "mcp",
        "--print-config",
        "--tbox",
        "examples/chinook/tbox.yaml",
        "--abox",
        "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook",
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    server = payload["mcpServers"]["oda"]
    assert server["command"] == "uv"
    assert server["args"] == [
        "--directory",
        str(Path.cwd().resolve()),
        "run",
        "oda",
        "mcp",
        "--tbox",
        "examples/chinook/tbox.yaml",
        "--abox",
        "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook",
    ]


def test_mcp_smoke_test_checks_service_and_lists_tools(monkeypatch, capsys) -> None:
    class FakeService:
        def readiness(self):
            return {"ok": True, "checks": {"tbox": "ok", "database": "ok", "pgvector": "ok"}}

        def recall(self, query, top_k=None, threshold=None):
            assert query == "music customer invoice"
            assert top_k == 3
            return {"cards": [{"name": "Customer"}, {"name": "Invoice"}]}

    monkeypatch.setattr(cli, "_make_service", lambda args: FakeService())

    code = main([
        "mcp",
        "smoke-test",
        "--tbox",
        "examples/chinook/tbox.yaml",
        "--abox",
        "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook",
    ])

    assert code == 0
    output = capsys.readouterr().out
    assert "MCP client config" in output
    assert "9 tools" in output
    assert "evaluate_rule" not in output
    assert "find_ontology_entities smoke: ok" in output
    assert "Customer, Invoice" in output
    assert "Claude Desktop, Cursor, pi" in output


def test_mcp_help_exposes_integration_helpers(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["mcp", "--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "--print-config" in help_text
    assert "smoke-test" in help_text
    assert "copyable MCP client configuration" in help_text


@pytest.mark.parametrize("command", ["serve", "mcp", "index", "eval-recall"])
def test_non_demo_service_commands_do_not_expose_chat_config(capsys, command) -> None:
    with pytest.raises(SystemExit) as exc:
        main([command, "--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "--chat-model" not in help_text
    assert "--chat-base-url" not in help_text
    assert "--chat-api-key" not in help_text
    assert "ODA_CHAT_MODEL" not in help_text


def test_service_help_keeps_abox_required_outside_web_demo(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["serve", "--help"])

    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "required for service commands" in help_text
    assert "default: 127.0.0.1:55433/chinook" not in help_text


def test_demo_help_marks_chat_and_agent_settings_as_demo_only(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["demo", "--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "demo-only chat model" in help_text
    assert "demo-only tool-loop turns" in help_text


def test_top_level_help_groups_commands_and_hides_development_markers(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for marker in ("SPEC", "ADR-", "F1-B", "§"):
        assert marker not in help_text
    for heading in (
        "Service entrypoints:",
        "T-Box tools:",
        "A-Box and mapping tools:",
        "Operations:",
    ):
        assert heading in help_text
    assert "tbox-lint" in help_text


def test_actions_migrate_applies_only_action_metadata_to_a_disposable_database(capsys) -> None:
    code = main(["actions", "migrate", "--abox", "sqlite+pysqlite:///:memory:"])

    assert code == 0
    assert "Action metadata migrations applied" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv, expected",
    [
        (
            ["tbox-lint", "--help"],
            [
                "Review a valid T-Box for deterministic ontology quality warnings",
                "--fail-on",
                "--json",
            ],
        ),
        (
            ["index", "--help"],
            [
                "Build or refresh the semantic recall index",
                "Use this after changing the T-Box",
            ],
        ),
        (
            ["snapshots", "--help"],
            [
                "Manage indexed T-Box snapshots",
                "list",
                "gc",
            ],
        ),
        (
            ["approvals", "--help"],
            [
                "Manage pending write-action approvals",
                "list",
                "approve",
                "deny",
            ],
        ),
        (
            ["actions", "reconcile", "--help"],
            [
                "--tenant",
                "--tbox",
                "--once",
                "--watch",
            ],
        ),
        (
            ["eval-recall", "--help"],
            [
                "Evaluate ontology recall against a golden query set",
                "--golden",
                "--min-recall",
            ],
        ),
        (
            ["snapshots", "list", "--help"],
            [
                "--abox",
                "--dsn",
            ],
        ),
        (
            ["approvals", "list", "--help"],
            [
                "--abox",
                "--dsn",
            ],
        ),
    ],
)
def test_subcommand_help_is_user_facing_and_specific(capsys, argv, expected) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)

    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for marker in ("SPEC", "ADR-", "F1-B", "§"):
        assert marker not in help_text
    for phrase in expected:
        assert phrase in help_text
