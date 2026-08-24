"""CLI surface regression tests."""

from pathlib import Path

import pytest

from oda.transport.cli.main import main


def test_demo_has_no_textual_tui_path() -> None:
    source = Path("src/oda/transport/cli/main.py").read_text(encoding="utf-8")
    dependencies = Path("pyproject.toml").read_text(encoding="utf-8")

    assert "OdaTUI" not in source
    assert "from .tui" not in source
    assert '"textual' not in dependencies
    assert not Path("src/oda/tui.py").exists()


def test_demo_rejects_removed_verbose_levels() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["demo", "-vv", "--help"])
    assert exc.value.code == 2


def test_demo_loads_dotenv_before_requiring_the_abox_dsn() -> None:
    source = Path("src/oda/transport/cli/main.py").read_text(encoding="utf-8")
    demo = source[source.index("def _run_demo"):]

    assert demo.index("load_dotenv()") < demo.index("_require_dsn(args, _DEMO_PARSER)")
