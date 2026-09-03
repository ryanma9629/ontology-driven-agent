"""Operator review uses durable UUID invocations, never legacy approvals."""

import json
from argparse import Namespace
from decimal import Decimal

import pytest


def test_operator_approval_never_executes(sql_case, tmp_path, capsys):
    import yaml
    from oda.application.service import OdaService
    from oda.abox.actions.policy import ActionPolicy
    from oda.transport.cli.actions import run_approvals

    case = sql_case
    policy = ActionPolicy({case.actor.principal_id: {"Track.increment_price": {"execute", "status"}}})
    service = OdaService(case.tbox, case.engine, tenant=case.actor.tenant_id,
                        action_actor=case.actor, action_policy=policy)
    pending = service.invoke_action(mode="execute", concept="Track", action="increment_price", key=1,
                                    args={"amount": "0.30"}, idempotency_key="cli-price")
    tbox_path = tmp_path / "tbox.yaml"
    tbox_path.write_text(yaml.safe_dump(case.tbox.model_dump(mode="json", by_alias=True, exclude_none=True)))
    args = Namespace(tenant=case.actor.tenant_id, approval_cmd="approve", id=pending["invocation_id"],
                     tbox=str(tbox_path))
    assert run_approvals(args, case.engine) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "ready"
    assert case.price() == Decimal("0.99")
    assert service.invoke_action(mode="execute", invocation_id=pending["invocation_id"])["status"] == "succeeded"


def test_cli_requires_explicit_tenant_and_rejects_legacy_numeric_id(capsys):
    from oda.transport.cli.main import main
    with pytest.raises(SystemExit) as exc:
        main(["approvals", "list"])
    assert exc.value.code == 2
    assert "--tenant" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        main(["approvals", "approve", "12", "--tenant", "tenant-a", "--tbox", "missing.yaml"])
    assert exc.value.code == 2
    assert "UUID" in capsys.readouterr().err
