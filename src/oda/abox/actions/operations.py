"""Permissioned SQL and HTTP action operations."""

from __future__ import annotations

import os
import string
import threading
from typing import Any, Callable, Optional

import httpx
import sqlalchemy as sa

from ...errors import OdaError
from ...tbox.model import KeyDef, ObjectType, TBox
from . import store as action_store


def _action_key_params(ot: ObjectType, key: Any) -> dict[str, Any]:
    """Bind an instance identity to a SQL action without losing key parts."""
    parts = ot.key_parts
    is_v2_key = isinstance(ot.key, KeyDef)
    if len(parts) == 1:
        part = parts[0]
        if isinstance(key, dict):
            expected = {part}
            actual = set(key)
            if actual != expected:
                raise OdaError(
                    "validation_error",
                    f"key for {ot.description!r} must contain exactly {sorted(expected)!r}",
                )
            value = key[part]
        else:
            value = key
        params: dict[str, Any] = {"id": value}
        if is_v2_key:
            params[f"key_{part}"] = value
        return params

    if not isinstance(key, dict):
        raise OdaError(
            "validation_error",
            f"composite key for {ot.description!r} must be an object with parts {parts!r}",
        )
    expected = set(parts)
    actual = set(key)
    if actual != expected:
        raise OdaError(
            "validation_error",
            f"composite key for {ot.description!r} must contain exactly {parts!r}",
        )
    instance_key = {part: key[part] for part in parts}
    return {
        "id": instance_key,
        **{f"key_{part}": key[part] for part in parts},
    }


class ActionOperations:
    """Owns action execution, approval, idempotency, and audit behavior."""

    def __init__(
        self,
        *,
        tbox: TBox,
        engine: sa.Engine,
        tenant: str,
        allow_write_actions: bool,
        http_client: Optional[httpx.Client],
        http_secrets: Optional[dict],
        init_lock: threading.Lock,
        emit: Callable[..., None],
    ) -> None:
        self.tbox = tbox
        self._engine = engine
        self._tenant = tenant
        self._allow_write_actions = allow_write_actions
        self._http_client = http_client
        self._http_secrets: dict = http_secrets or {}
        self._init_lock = init_lock
        self._emit = emit
        self._action_tables_ready = False

    def _ensure_tables(self) -> None:
        if not self._action_tables_ready:
            with self._init_lock:
                if not self._action_tables_ready:
                    action_store.ensure_tables(self._engine)
                    self._action_tables_ready = True

    def invoke(
        self,
        *,
        concept: str,
        action_name: str,
        key: Any,
        args: Optional[dict] = None,
        idempotency_key: Optional[str] = None,
        approval_id: Optional[int] = None,
        dry_run: bool = False,
    ) -> dict:
        ot = self.tbox.object_types.get(concept)
        if ot is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        action = ot.actions.get(action_name)
        if action is None:
            raise OdaError(
                "unknown_concept",
                f"action {action_name!r} not found on object type {concept!r}",
            )
        args = args or {}
        for pname, pdef in action.inputs.items():
            if pdef.required and pname not in args:
                raise OdaError(
                    "validation_error",
                    f"missing required input {pname!r} for action {action_name!r}",
                )
        params = {**_action_key_params(ot, key), **args}
        arg_hash = action_store.args_hash(args)
        is_http = action.effect == "http"
        is_write = action.http.write if is_http else action.sql.write

        if dry_run:
            return self._dry_run(concept, action_name, action, params, args)

        self._ensure_tables()

        if is_write and not self._allow_write_actions:
            if approval_id is None:
                pending = action_store.find_pending_approval(
                    self._engine,
                    tenant=self._tenant,
                    concept=concept,
                    action=action_name,
                    instance_key=key,
                    args_hash=arg_hash,
                )
                if pending is None:
                    approval_id = action_store.create_approval(
                        self._engine,
                        tenant=self._tenant,
                        concept=concept,
                        action=action_name,
                        instance_key=key,
                        args=args,
                    )
                else:
                    approval_id = pending["id"]
                raise OdaError(
                    "action_needs_approval",
                    f"write action {action_name!r} requires approval",
                    hint="approve it (e.g. `oda approvals approve`) and retry with "
                    "the approval id",
                    details={"approval_id": approval_id},
                )
            approval = action_store.get_approval(self._engine, approval_id)
            if approval is None:
                raise OdaError("not_found", f"unknown approval {approval_id!r}")
            if approval["status"] != "approved":
                raise OdaError(
                    "action_needs_approval",
                    f"approval {approval_id} is {approval['status']}, not approved",
                    details={"approval_id": approval_id},
                )
            if (
                approval["concept"] != concept
                or approval["action"] != action_name
                or approval["instance_key"] != str(key)
                or approval["args_hash"] != arg_hash
            ):
                raise OdaError(
                    "action_needs_approval",
                    f"approval {approval_id} does not match this invocation",
                    details={"approval_id": approval_id},
                )

        if not action.idempotent and idempotency_key:
            existing = action_store.idempotency_get(self._engine, idempotency_key)
            if existing is not None:
                return existing

        if is_http:
            result = self._execute_http(
                concept, action_name, action.http, key, args, arg_hash,
                idempotency_key,
            )
        else:
            result = self._execute_sql(
                concept, action_name, action.sql, params, arg_hash, idempotency_key
            )

        self._emit(
            "invoke_action",
            concept=concept,
            action=action_name,
            key=key,
            result={
                "rows": len(result.get("rows", [])),
                "rowcount": result.get("rowcount"),
            },
        )
        if not action.idempotent and idempotency_key:
            action_store.idempotency_put(self._engine, idempotency_key, result)
        return result

    def _execute_sql(
        self,
        concept: str,
        action_name: str,
        sql,
        params: dict,
        arg_hash: str,
        idempotency_key: Optional[str],
    ) -> dict:
        statement = sql.statement or sql.procedure
        summary = {"rows": "0", "rowcount": "0"}

        if sql.write:
            error: Optional[Exception] = None
            result = None
            with self._engine.begin() as conn:
                audit_id = action_store.audit_started(
                    conn,
                    tenant=self._tenant,
                    concept=concept,
                    action=action_name,
                    instance_key=params["id"],
                    args_hash=arg_hash,
                    idempotency_key=idempotency_key,
                )
                try:
                    with conn.begin_nested():
                        executed = conn.execute(sa.text(statement), params)
                        if executed.returns_rows:
                            rows = [
                                dict(zip(executed.keys(), row))
                                for row in executed.fetchall()
                            ]
                            result = {"rows": rows, "idempotency_key": idempotency_key}
                            summary["rows"] = str(len(rows))
                        else:
                            result = {
                                "rowcount": executed.rowcount,
                                "idempotency_key": idempotency_key,
                            }
                            summary["rowcount"] = str(executed.rowcount)
                    action_store.audit_finish(conn, audit_id, "ok", _summary_line(summary))
                except Exception as exc:  # noqa: BLE001 - audit then re-raise
                    action_store.audit_finish(
                        conn, audit_id, "error", f"{type(exc).__name__}"
                    )
                    error = exc
            if error is not None:
                raise error
            assert result is not None
            return result

        with self._engine.connect() as conn:
            executed = conn.execute(sa.text(statement), params)
            if executed.returns_rows:
                rows = [
                    dict(zip(executed.keys(), row)) for row in executed.fetchall()
                ]
                result = {"rows": rows, "idempotency_key": idempotency_key}
                summary["rows"] = str(len(rows))
            else:
                result = {"rowcount": executed.rowcount, "idempotency_key": idempotency_key}
                summary["rowcount"] = str(executed.rowcount)
        action_store.audit_best_effort(
            self._engine,
            tenant=self._tenant,
            concept=concept,
            action=action_name,
            instance_key=params["id"],
            args_hash=arg_hash,
            idempotency_key=idempotency_key,
            status="ok",
            detail=_summary_line(summary),
        )
        return result

    def _dry_run(
        self,
        concept: str,
        action_name: str,
        action,
        params: dict,
        args: dict,
    ) -> dict:
        """Preview an action without side effects."""
        if action.effect == "http":
            http = action.http
            headers = dict(http.headers or {})
            if http.auth is not None:
                headers[http.auth.header] = "<redacted>"
            return {
                "dry_run": True,
                "would_change": http.write,
                "request": {
                    "method": http.method.upper(),
                    "url": http.url,
                    "headers": headers,
                    "body": _render_body(http.body_template, args),
                },
            }
        sql = action.sql
        if not sql.write:
            return {
                "dry_run": True,
                "would_change": False,
                "note": "read action: preview equals execution (no side effects)",
            }
        statement = sql.statement or sql.procedure
        preview_rows: list = []
        summary = {"rows": "0", "rowcount": "0"}
        with self._engine.connect() as conn:
            trans = conn.begin()
            try:
                executed = conn.execute(sa.text(statement), params)
                if executed.returns_rows:
                    rows = [
                        dict(zip(executed.keys(), row))
                        for row in executed.fetchall()
                    ]
                    preview_rows = rows[:5]
                    summary["rows"] = str(len(rows))
                else:
                    summary["rowcount"] = str(executed.rowcount)
            finally:
                trans.rollback()
        return {
            "dry_run": True,
            "would_change": True,
            "rowcount": int(summary["rowcount"]),
            "preview_rows": preview_rows,
            "summary": summary,
        }

    def _execute_http(
        self,
        concept: str,
        action_name: str,
        http,
        key: Any,
        args: dict,
        arg_hash: str,
        idempotency_key: Optional[str],
    ) -> dict:
        url = http.url
        method = http.method.upper()
        headers = dict(http.headers or {})
        if http.auth is not None:
            headers[http.auth.header] = self._http_secret(http.auth)
        body = _render_body(http.body_template, args)

        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=http.timeout)
        try:
            try:
                response = client.request(method, url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                action_store.audit_best_effort(
                    self._engine,
                    tenant=self._tenant,
                    concept=concept,
                    action=action_name,
                    instance_key=key,
                    args_hash=arg_hash,
                    idempotency_key=idempotency_key,
                    status="error",
                    detail=f"{method} {url} -> {type(exc).__name__}",
                )
                raise OdaError(
                    "http_error",
                    f"http action {action_name!r} failed: {type(exc).__name__}",
                    hint="check the action url, the endpoint, and the network",
                ) from exc
        finally:
            if owns_client:
                client.close()

        detail = f"{method} {url} -> {response.status_code}"
        action_store.audit_best_effort(
            self._engine,
            tenant=self._tenant,
            concept=concept,
            action=action_name,
            instance_key=key,
            args_hash=arg_hash,
            idempotency_key=idempotency_key,
            status="ok" if response.status_code < 400 else "error",
            detail=detail,
        )
        if response.status_code >= 400:
            raise OdaError(
                "http_error",
                f"http action {action_name!r} returned {response.status_code}",
                hint=f"endpoint responded {response.status_code} for {method} {url}",
            )
        try:
            data = response.json()
        except ValueError:
            data = response.text
        return {
            "status": response.status_code,
            "body": data,
            "idempotency_key": idempotency_key,
        }

    def _http_secret(self, auth) -> str:
        """The auth header value: tenant-configured secret, env fallback."""
        configured = self._http_secrets.get(auth.header)
        if configured:
            return configured
        env = os.environ.get("ODA_HTTP_TOKEN")
        if env:
            return env
        raise OdaError(
            "validation_error",
            f"no secret configured for http header {auth.header!r}",
            hint="set it in tenants.yaml http_secrets or ODA_HTTP_TOKEN",
        )

    def list_approvals(self, status: Optional[str] = None) -> list[dict]:
        self._ensure_tables()
        return action_store.list_approvals(self._engine, status=status)

    def approve(self, approval_id: int) -> dict:
        self._ensure_tables()
        if not action_store.set_approval_status(
            self._engine, approval_id, "approved"
        ):
            raise OdaError("not_found", f"no pending approval {approval_id!r}")
        return {"approval_id": approval_id, "status": "approved"}

    def deny(self, approval_id: int) -> dict:
        self._ensure_tables()
        if not action_store.set_approval_status(self._engine, approval_id, "denied"):
            raise OdaError("not_found", f"no pending approval {approval_id!r}")
        return {"approval_id": approval_id, "status": "denied"}


def _summary_line(summary: dict) -> str:
    if summary["rows"] != "0":
        return f"rows={summary['rows']}"
    return f"rowcount={summary['rowcount']}"


def _render_body(template: Optional[str], args: dict) -> Any:
    """Render an HTTP request body from a ``$placeholder`` template."""
    if template is None:
        return args
    return string.Template(template).safe_substitute(
        {k: str(v) for k, v in args.items()}
    )
