"""Legacy Action entry points fail closed.

Real preview/write/read/approval/audit/idempotency tests now live in
tests/actions/ and use disposable databases, never the shared Chinook fixture.
HTTP execution is covered by its durable provider tests in ``tests/actions``.
"""

import pytest
import sqlalchemy as sa
from pydantic import ValidationError

from oda.application.service import OdaService
from oda.errors import OdaError
from oda.tbox.loader import load_tbox


@pytest.fixture
def service():
    engine = sa.create_engine("sqlite://")
    try:
        yield OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    finally:
        engine.dispose()


def test_blanket_write_bypass_is_retired(service):
    with pytest.raises(ValueError, match="retired"):
        OdaService(service.tbox, service._engine, allow_write_actions=True)


@pytest.mark.parametrize("legacy", [{"dry_run": True}, {"approval_id": 1}, {"actor": None}])
def test_legacy_fields_cannot_authorize_action(service, legacy):
    with pytest.raises(ValidationError):
        service.invoke_action(mode="execute", concept="Track", action="set_unit_price", key=1,
                              args={"unit_price": "1.29"}, idempotency_key="legacy", **legacy)


def test_no_implicit_read_or_write_action_grants(service):
    for concept, action in [("Customer", "lookup_invoices"), ("Track", "set_unit_price")]:
        with pytest.raises(OdaError) as exc:
            service.invoke_action(mode="preview", concept=concept, action=action, key=1)
        assert exc.value.code == "permission_denied"


def test_mode_is_required(service):
    with pytest.raises(ValidationError):
        service.invoke_action(concept="Track", action="set_unit_price", key=1)
