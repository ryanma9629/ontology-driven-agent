"""Trusted local Action administration, separate from public Agent tools."""

import argparse
import json
import os
import pwd
import time
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from ...abox.actions.contracts import ActionActor
from ...abox.actions.http import HttpReconciler, installed_http_adapters
from ...abox.actions.operations import to_public_result
from ...abox.actions.policy import ActionPolicy, ApprovalService
from ...abox.actions.store import InvocationStore
from ...abox.actions.validation import resolve_action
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


def run_approvals(args, engine) -> int:
    # Local database access is the operator boundary. Do not accept --actor or
    # environment-provided usernames as proof of a review identity.
    actor = ActionActor(args.tenant, f"operator:{pwd.getpwuid(os.getuid()).pw_name}")
    store = InvocationStore(engine)
    try:
        if args.approval_cmd == "list":
            records = store.list_for_review(actor.tenant_id, status=args.status, limit=args.limit)
            print(json.dumps([
                {**to_public_result(record, mode="status").model_dump(mode="json"),
                 "requester": record.actor.principal_id, "args": record.args}
                for record in records
            ], indent=2))
            return 0
        tbox = load_tbox(args.tbox)
        version = tbox_hash(tbox)
        approval = ApprovalService(ActionPolicy(reviewers={actor.principal_id}), store,
                                   resolve_current=lambda tenant, concept, action: resolve_action(tbox, version, concept, action))
        record = approval.decide(actor, UUID(str(args.id)), args.approval_cmd)
        print(to_public_result(record, mode="status").model_dump_json(indent=2))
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
        version = tbox_hash(tbox)
        adapters = installed_http_adapters()

        def resolve_current(tenant: str, concept: str, action: str):
            action_def = tbox.object_types.get(concept)
            action_def = action_def.actions.get(action) if action_def is not None else None
            adapter = adapters.get(f"{concept}.{action}")
            adapter_version = (
                adapter.version if adapter is not None else "http-unconfigured-v1"
            ) if action_def is not None and action_def.effect == "http" else "builtin-v1"
            return resolve_action(tbox, version, concept, action, adapter_version=adapter_version)

        reconciler = HttpReconciler(
            engine,
            InvocationStore(engine),
            ActionPolicy(reconcilers={actor.principal_id}),
            resolve_current=resolve_current,
            adapters=adapters,
        )
        while True:
            report = reconciler.run_once(actor, limit=args.limit)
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
