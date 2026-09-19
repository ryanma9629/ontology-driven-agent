"""Stateless error requirements are shared by public transports and agents."""

import pytest

from oda.agent.tool_runner import _run_tool
from oda.errors import OdaError
from oda.transport.rest.envelope import guard


@pytest.mark.parametrize(
    "repair_class",
    ["canonical_link_required", "schema_mapping_required", "analytical_plan_required"],
)
def test_public_and_demo_errors_share_stateless_requirements(repair_class):
    class Service:
        def query(self, *args, **kwargs):
            raise OdaError("validation_error", "bad query", details={
                "failure_stage": "semantic_validation", "repair_class": repair_class,
            })

    service = Service()

    @guard
    def query_abox():
        return service.query()

    public = query_abox()["error"]
    demo = _run_tool(service, "query_abox", {"sql": "SELECT 1"})["error"]
    assert public == demo
    assert public["repair"]["class"] == repair_class
    assert public["repair"]["max_equivalent_retries"] == (0 if repair_class == "schema_mapping_required" else 1)
    assert public["repair"]["next_step"]
    assert "attempt" not in public["repair"]
    assert "circuit" not in public["repair"]


def test_unknown_repair_class_has_no_invented_policy():
    @guard
    def operation():
        raise OdaError("validation_error", "unsupported", details={"repair_class": "future_class"})

    assert "repair" not in operation()["error"]


def test_successful_static_validation_does_not_clear_execution_circuit():
    from oda.agent.tool_runner import _RepairController

    controller = _RepairController()
    arguments = {"sql": "SELECT c.name AS name FROM Customer AS c"}
    for _ in range(2):
        controller.observe("query_abox", arguments, {
            "ok": False, "error": {"details": {"repair_class": "physical_execution_failed"}},
        })
    controller.observe("query_abox", {**arguments, "mode": "validate"}, {
        "ok": True, "data": {"mode": "validate", "valid": True},
    })
    assert controller.guard("query_abox", arguments) is not None
