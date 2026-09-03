"""Run the durable Action lifecycle against Chinook without changing business data.

The script intentionally exercises only Customer.lookup_invoices, a read
Action. It writes durable invocation metadata in the service-owned ``oda``
schema but never changes a Chinook business table.
"""

from __future__ import annotations

import argparse
import json
from typing import Sequence
from uuid import uuid4

from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.abox.actions.store import migrate_action_metadata
from oda.application.service import OdaService
from oda.context.recall import HashEmbedder


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a non-mutating Chinook Action lifecycle demo.")
    parser.add_argument(
        "--abox",
        required=True,
        help="Chinook PostgreSQL DSN; only the service-owned oda schema is written.",
    )
    parser.add_argument("--tbox", default="examples/chinook/tbox.yaml", help="Chinook T-Box path")
    parser.add_argument("--tenant", default="chinook-demo", help="ledger tenant (default: chinook-demo)")
    parser.add_argument("--customer-id", type=int, default=1, help="Customer key to inspect (default: 1)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    actor = ActionActor(args.tenant, "chinook-action-demo")
    policy = ActionPolicy(
        {
            actor.principal_id: {
                "Customer.lookup_invoices": {"preview", "execute", "status"},
                "Customer.update_email": {"preview"},
                "Playlist.add_track": {"preview"},
                "Playlist.rename": {"preview"},
                "Track.bump_price": {"preview"},
                "Track.rename": {"preview"},
                "Track.set_unit_price": {"preview"},
            }
        }
    )
    service = OdaService.from_config(
        args.tbox,
        args.abox,
        tenant=args.tenant,
        embedder=HashEmbedder(),
        action_actor=actor,
        action_policy=policy,
    )
    try:
        migrate_action_metadata(service._engine)
        write_previews = [
            service.invoke_action(
                mode="preview", concept=concept, action=action, key=key, args=action_args,
                idempotency_key=f"chinook-action-demo-{uuid4()}",
            )
            for concept, action, key, action_args in (
                ("Track", "rename", 1, {"name": "Action demo track"}),
                ("Track", "set_unit_price", 1, {"unit_price": "0.99"}),
                ("Track", "bump_price", 1, {"delta": "0.01"}),
                ("Playlist", "rename", 1, {"name": "Action demo playlist"}),
                ("Playlist", "add_track", 1, {"track_id": 1}),
                ("Customer", "update_email", args.customer_id, {"email": "action-demo@example.test"}),
            )
        ]
        preview = service.invoke_action(
            mode="preview",
            concept="Customer",
            action="lookup_invoices",
            key=args.customer_id,
        )
        execution = service.invoke_action(mode="execute", invocation_id=preview["invocation_id"])
    finally:
        service._engine.dispose()

    print(json.dumps({"write_previews": write_previews, "preview": preview, "execution": execution}, indent=2, ensure_ascii=False))
    return 0 if all(item["status"] == "prepared" for item in write_previews) and execution["status"] == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
