"""Application-level execution for planned Query workflows."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from ..errors import OdaError


class QueryRunner(Protocol):
    def __call__(
        self,
        query: dict[str, Any],
        cursor: str | None = None,
        *,
        include_refs: bool = True,
    ) -> dict[str, Any]: ...


class QueryWorkflowExecutor:
    """Execute validated query workflow steps in dependency order."""

    def __init__(self, query_runner: QueryRunner) -> None:
        self._query_runner = query_runner

    def execute(self, steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """Resolve predecessor bindings and execute each Query step."""
        completed: dict[str, dict[str, Any]] = {}
        rendered: list[dict[str, Any]] = []
        for step in steps:
            dsl = json.loads(json.dumps(step["dsl"]))
            skip_reason: str | None = None
            for binding in step.get("bindings") or []:
                if not isinstance(binding, Mapping):
                    return {
                        "ok": False,
                        "error": {
                            "code": "validation_error",
                            "message": (
                                f"workflow step {step['id']!r}: bindings must be "
                                "objects with from_step, from_path, and to_filter"
                            ),
                        },
                    }
                missing = [
                    field
                    for field in ("from_step", "from_path", "to_filter")
                    if field not in binding
                ]
                if missing:
                    return {
                        "ok": False,
                        "error": {
                            "code": "validation_error",
                            "message": (
                                f"workflow step {step['id']!r}: binding missing "
                                f"required field(s): {missing}"
                            ),
                        },
                    }
                source_step = binding["from_step"]
                from_path = binding["from_path"]
                source = completed.get(source_step, {}).get("items") or []
                mode = binding.get("mode", "scalar")
                if mode not in {"scalar", "in", "not_in"}:
                    return {
                        "ok": False,
                        "error": {
                            "code": "validation_error",
                            "message": (
                                f"workflow step {step['id']!r}: binding mode must be "
                                "'scalar', 'in', or 'not_in'"
                            ),
                        },
                    }
                if not source:
                    message = (
                        f"workflow step {step['id']!r}: source step {source_step} "
                        f"returned 0 rows; cannot bind {from_path!r}"
                    )
                    if mode == "in":
                        skip_reason = message
                        break
                    if mode == "not_in":
                        continue
                    return {
                        "ok": False,
                        "error": {
                            "code": "workflow_binding_empty_source",
                            "message": message,
                            "details": {
                                "step": step["id"],
                                "source_step": source_step,
                                "from_path": from_path,
                            },
                        },
                    }
                if from_path not in source[0]:
                    available_paths = sorted(source[0])
                    return {
                        "ok": False,
                        "error": {
                            "code": "workflow_binding_path_missing",
                            "message": (
                                f"workflow step {step['id']!r}: source step "
                                f"{source_step} does not expose {from_path!r}; "
                                f"available paths: {available_paths}"
                            ),
                            "details": {
                                "step": step["id"],
                                "source_step": source_step,
                                "from_path": from_path,
                                "available_paths": available_paths,
                            },
                        },
                    }
                if mode in {"in", "not_in"}:
                    values = [
                        row[from_path]
                        for row in source
                        if from_path in row and row[from_path] is not None
                    ]
                    if not values and mode == "in":
                        skip_reason = (
                            f"workflow step {step['id']!r}: source step "
                            f"{source_step} had no non-null values for "
                            f"{from_path!r}"
                        )
                        break
                    if values:
                        dsl.setdefault("where", {})[binding["to_filter"]] = {
                            "$in" if mode == "in" else "$not_in": values
                        }
                else:
                    dsl.setdefault("where", {})[binding["to_filter"]] = source[0][
                        from_path
                    ]
            if skip_reason is not None:
                skipped = {
                    "items": [],
                    "truncated": False,
                    "skipped": True,
                    "skip_reason": skip_reason,
                }
                completed[step["id"]] = skipped
                rendered.append({"id": step["id"], "dsl": dsl, **skipped})
                continue
            try:
                result = self._query_runner(dsl, include_refs=True)
            except OdaError as exc:
                return {
                    "ok": False,
                    "error": {
                        "code": exc.code,
                        "message": f"workflow step {step['id']!r}: {exc.message}",
                    },
                }
            completed[step["id"]] = result
            rendered.append(
                {
                    "id": step["id"],
                    "dsl": dsl,
                    "items": result["items"],
                    "truncated": result.get("truncated", False),
                }
            )
        return {"ok": True, "data": {"steps": rendered}}


__all__ = ["QueryRunner", "QueryWorkflowExecutor"]
