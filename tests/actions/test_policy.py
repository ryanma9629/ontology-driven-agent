"""Tests for trusted Action identities and mode grants."""

from __future__ import annotations

import pytest

from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.errors import OdaError


def test_policy_allows_only_the_granted_action_mode() -> None:
    policy = ActionPolicy(
        {
            "service-agent": {
                "Track.set_unit_price": {"preview"},
            }
        }
    )
    actor = ActionActor("tenant-a", "service-agent")

    policy.require(actor, "Track.set_unit_price", "preview")
    with pytest.raises(OdaError, match="not allowed"):
        policy.require(actor, "Track.set_unit_price", "execute")


def test_status_is_limited_to_the_invocation_owner() -> None:
    policy = ActionPolicy({"service-agent": {"Track.set_unit_price": {"status"}}})

    with pytest.raises(OdaError, match="owner"):
        policy.require(
            ActionActor("tenant-a", "service-agent"),
            "Track.set_unit_price",
            "status",
            owner_principal_id="another-principal",
        )
