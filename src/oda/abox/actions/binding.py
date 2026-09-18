"""Integrity checks for service-owned approval records, not an authoring schema.

These hashes detect accidental rebinding, not malicious database administrators.
Only trusted service code may write the invocation ledger.
"""

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone

from .contracts import ActionInspection, InvocationRecord


def utc(value: datetime) -> datetime:
    # SQLite returns naive UTC values for timezone-aware columns.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def inspection_snapshot(inspection: ActionInspection) -> dict:
    # Normalize Decimal/datetime state once, before both hashing and persistence.
    return json.loads(json.dumps(asdict(inspection), default=str, allow_nan=False))


def approval_fingerprint(record: InvocationRecord) -> str:
    binding = {
        "invocation_id": str(record.invocation_id),
        "tenant_id": record.actor.tenant_id,
        "principal_id": record.actor.principal_id,
        "action": f"{record.concept}.{record.action_name}",
        "target_key": record.target_key,
        "args": record.args,
        "idempotency_key": record.idempotency_key,
        "request_fingerprint": record.request_fingerprint,
        "schema_ver": record.schema_ver,
        "execution_ver": record.execution_ver,
        "validation_contract": record.validation_contract,
        "inspection": record.inspection,
        "inspection_fingerprint": record.inspection_fingerprint,
        "inspected_at": utc(record.inspected_at).isoformat() if record.inspected_at else None,
        "expires_at": utc(record.expires_at).isoformat() if record.expires_at else None,
    }
    if record.execution_expires_at is not None:
        binding["execution_expires_at"] = utc(record.execution_expires_at).isoformat()
    return _hash(binding)


def has_valid_approval_binding(record: InvocationRecord) -> bool:
    return bool(
        record.inspection
        and record.inspection.get("allowed") is True
        and record.inspection_fingerprint
        and record.validation_contract is not None
        and record.inspected_at is not None
        and record.expires_at is not None
        and record.approval_fingerprint
        and record.approval_fingerprint == approval_fingerprint(record)
    )


def _hash(value: dict) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str, allow_nan=False,
    ).encode("utf-8")).hexdigest()
