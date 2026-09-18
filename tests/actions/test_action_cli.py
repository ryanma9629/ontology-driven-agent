"""Local Action administration is inspection-only."""

import pytest


def test_cli_requires_explicit_tenant_and_has_no_approval_command(capsys):
    from oda.transport.cli.main import main
    with pytest.raises(SystemExit) as exc:
        main(["approvals", "list"])
    assert exc.value.code == 2
    assert "--tenant" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        main(["approvals", "approve", "12", "--tenant", "tenant-a"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
