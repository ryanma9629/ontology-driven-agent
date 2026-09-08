"""Trusted local Action administration, separate from public Agent tools."""

import argparse
import json
import os
import pwd
import time
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from ...abox.actions.contracts import ActionActor
from ...abox.actions.http import installed_http_adapters
from ...abox.actions.operations import ActionInvocationOperations
from ...abox.actions.policy import ActionPolicy
from ...abox.actions.store import InvocationStore
from ...context.recall import tbox_hash
from ...errors import OdaError
from ...tbox.loader import load_tbox


def invocation_uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Expected an invocation UUID; legacy numeric approval IDs cannot authorize new invocations"
        ) from exc


def _operations(args, engine, actor: ActionActor, *, adapters=None, tbox=None) -> ActionInvocationOperations:
    if tbox is None and getattr(args, "tbox", None):
        tbox = load_tbox(args.tbox)
    return ActionInvocationOperations(
        tbox=tbox,
        schema_ver=tbox_hash(tbox) if tbox is not None else "",
        tenant=actor.tenant_id,
        store=InvocationStore(engine),
        policy=ActionPolicy(
            reviewers={actor.principal_id},
            reconcilers={actor.principal_id},
        ),
        emit=lambda *_args, **_kwargs: None,
        http_adapters=adapters,
    )


def run_approvals(args, engine) -> int:
    # Local database access is the operator boundary. Do not accept --actor or
    # environment-provided usernames as proof of a review identity.
    actor = ActionActor(args.tenant, f"operator:{pwd.getpwuid(os.getuid()).pw_name}")
    try:
        operations = _operations(args, engine, actor)
        if args.approval_cmd == "list":
            print(json.dumps(operations.list_for_review(actor, status=args.status, limit=args.limit), indent=2))
            return 0
        print(json.dumps(operations.decide(actor, UUID(str(args.id)), args.approval_cmd), indent=2))
        return 0
    except OdaError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}))
        return 1
    except SQLAlchemyError:
        print(json.dumps({"ok": False, "error": {"code": "db_error", "message": "Action metadata is unavailable; check the connection and run oda actions migrate"}}))
        return 1


def run_http_reconciliation(args, engine) -> int:
    """Reconcile accepted HTTP Actions using local-operator authority only."""
    actor = ActionActor(args.tenant, f"operator:{pwd.getpwuid(os.getuid()).pw_name}")
    try:
        if args.watch and not 0 < args.interval <= 3600:
            raise OdaError("validation_error", "watch interval must be greater than zero and at most 3600 seconds")
        tbox = load_tbox(args.tbox)
        adapters = installed_http_adapters()
        operations = _operations(args, engine, actor, adapters=adapters, tbox=tbox)
        while True:
            report = operations.reconcile_http(actor, limit=args.limit)
            print(json.dumps(report, sort_keys=True))
            if not args.watch:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    except OdaError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}))
        return 1
    except SQLAlchemyError:
        print(json.dumps({"ok": False, "error": {"code": "db_error", "message": "Action metadata is unavailable; check the connection and run oda actions migrate"}}))
        return 1
