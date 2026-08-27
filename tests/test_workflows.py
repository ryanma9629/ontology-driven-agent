"""Application-level query workflow execution tests."""

from __future__ import annotations

import pytest

from oda.application.service import OdaService
from oda.application.workflows import QueryWorkflowExecutor
from oda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


def test_query_workflow_supports_in_binding_from_multiple_rows() -> None:
    class Runner:
        def __init__(self) -> None:
            self.queries: list[dict] = []

        def __call__(self, dsl, cursor=None, *, include_refs=True):
            self.queries.append(dsl)
            if len(self.queries) == 1:
                return {
                    "items": [
                        {"customer_id": "c1"},
                        {"customer_id": "c2"},
                    ],
                    "truncated": False,
                }
            return {"items": [{"country": "USA", "count": 2}], "truncated": False}

    runner = Runner()
    result = QueryWorkflowExecutor(runner).execute(
        [
            {"id": "customers", "dsl": {"select": "Customer"}},
            {
                "id": "invoices",
                "dsl": {"select": "Invoice"},
                "depends_on": ["customers"],
                "bindings": [
                    {
                        "from_step": "customers",
                        "from_path": "customer_id",
                        "to_filter": "customer.customer_id",
                        "mode": "in",
                    }
                ],
            },
        ]
    )

    assert result["ok"] is True
    assert runner.queries[1]["where"] == {
        "customer.customer_id": {"$in": ["c1", "c2"]}
    }


def test_query_workflow_supports_not_in_binding_from_multiple_rows() -> None:
    class Runner:
        def __init__(self) -> None:
            self.queries: list[dict] = []

        def __call__(self, dsl, cursor=None, *, include_refs=True):
            self.queries.append(dsl)
            if len(self.queries) == 1:
                return {
                    "items": [
                        {"customer_id": "c1"},
                        {"customer_id": "c2"},
                    ],
                    "truncated": False,
                }
            return {"items": [{"country": "USA", "count": 2}], "truncated": False}

    runner = Runner()
    result = QueryWorkflowExecutor(runner).execute(
        [
            {"id": "customers", "dsl": {"select": "Customer"}},
            {
                "id": "other_invoices",
                "dsl": {"select": "Invoice"},
                "depends_on": ["customers"],
                "bindings": [
                    {
                        "from_step": "customers",
                        "from_path": "customer_id",
                        "to_filter": "customer.customer_id",
                        "mode": "not_in",
                    }
                ],
            },
        ]
    )

    assert result["ok"] is True
    assert runner.queries[1]["where"] == {
        "customer.customer_id": {"$not_in": ["c1", "c2"]}
    }


def test_query_workflow_not_in_empty_source_keeps_target_query_unfiltered() -> None:
    class Runner:
        def __init__(self) -> None:
            self.queries: list[dict] = []

        def __call__(self, dsl, cursor=None, *, include_refs=True):
            self.queries.append(dsl)
            return {"items": [], "truncated": False}

    runner = Runner()
    result = QueryWorkflowExecutor(runner).execute(
        [
            {"id": "customers", "dsl": {"select": "Customer"}},
            {
                "id": "other_invoices",
                "dsl": {"select": "Invoice"},
                "depends_on": ["customers"],
                "bindings": [
                    {
                        "from_step": "customers",
                        "from_path": "customer_id",
                        "to_filter": "customer.customer_id",
                        "mode": "not_in",
                    }
                ],
            },
        ]
    )

    assert result["ok"] is True
    assert len(runner.queries) == 2
    assert "where" not in runner.queries[1]


def test_query_workflow_skips_in_binding_when_source_step_returns_no_rows() -> None:
    class Runner:
        def __init__(self) -> None:
            self.queries: list[dict] = []

        def __call__(self, dsl, cursor=None, *, include_refs=True):
            self.queries.append(dsl)
            return {"items": [], "truncated": False}

    runner = Runner()
    result = QueryWorkflowExecutor(runner).execute(
        [
            {"id": "decliners", "dsl": {"select": "CustomerBalanceSnapshot"}},
            {
                "id": "trx_by_direction",
                "dsl": {"select": "BankTransaction"},
                "depends_on": ["decliners"],
                "bindings": [
                    {
                        "from_step": "decliners",
                        "from_path": "customer_id",
                        "to_filter": "customer_id",
                        "mode": "in",
                    }
                ],
            },
        ]
    )

    assert result["ok"] is True
    assert len(runner.queries) == 1
    skipped = result["data"]["steps"][1]
    assert skipped["skipped"] is True
    assert skipped["items"] == []
    assert "decliners returned 0 rows" in skipped["skip_reason"]


def test_query_workflow_reports_empty_source_for_scalar_binding() -> None:
    def runner(dsl, cursor=None, *, include_refs=True):
        return {"items": [], "truncated": False}

    result = QueryWorkflowExecutor(runner).execute(
        [
            {"id": "winner", "dsl": {"select": "Album"}},
            {
                "id": "buyers",
                "dsl": {"select": "InvoiceLine"},
                "depends_on": ["winner"],
                "bindings": [
                    {
                        "from_step": "winner",
                        "from_path": "title",
                        "to_filter": "track.album.title",
                    }
                ],
            },
        ]
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "workflow_binding_empty_source"
    assert "winner returned 0 rows" in result["error"]["message"]


def test_query_workflow_reports_available_paths_when_binding_path_is_missing() -> None:
    def runner(dsl, cursor=None, *, include_refs=True):
        return {
            "items": [
                {"customer.customer_id": "c1", "aum_delta": -100}
            ],
            "truncated": False,
        }

    result = QueryWorkflowExecutor(runner).execute(
        [
            {"id": "decliners", "dsl": {"select": "CustomerBalanceSnapshot"}},
            {
                "id": "trx_by_direction",
                "dsl": {"select": "BankTransaction"},
                "depends_on": ["decliners"],
                "bindings": [
                    {
                        "from_step": "decliners",
                        "from_path": "customer_id",
                        "to_filter": "customer_id",
                        "mode": "in",
                    }
                ],
            },
        ]
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "workflow_binding_path_missing"
    assert result["error"]["details"]["available_paths"] == [
        "aum_delta",
        "customer.customer_id",
    ]


def test_query_workflow_binds_a_predecessor_result(service) -> None:
    result = QueryWorkflowExecutor(service.query).execute(
        [
            {
                "id": "winner",
                "dsl": {
                    "select": "InvoiceLine",
                    "group_by": ["track.album.title"],
                    "aggregate": [
                        {
                            "function": "sum",
                            "property": "quantity",
                            "alias": "sold",
                        }
                    ],
                    "order_by": [{"property": "sold", "direction": "desc"}],
                    "limit": 1,
                },
                "depends_on": [],
                "bindings": [],
            },
            {
                "id": "buyers",
                "dsl": {
                    "select": "InvoiceLine",
                    "group_by": ["invoice.customer.country"],
                    "aggregate": [
                        {
                            "function": "sum",
                            "property": "quantity",
                            "alias": "sold",
                        }
                    ],
                    "limit": 5,
                },
                "depends_on": ["winner"],
                "bindings": [
                    {
                        "from_step": "winner",
                        "from_path": "track.album.title",
                        "to_filter": "track.album.title",
                    }
                ],
            },
        ]
    )

    assert result["ok"] is True
    assert (
        result["data"]["steps"][1]["dsl"]["where"]["track.album.title"]
        == result["data"]["steps"][0]["items"][0]["track.album.title"]
    )


def test_query_workflow_rejects_non_object_binding(service) -> None:
    result = QueryWorkflowExecutor(service.query).execute(
        [
            {
                "id": "winner",
                "dsl": {
                    "select": "InvoiceLine",
                    "group_by": ["track.album.title"],
                    "aggregate": [
                        {
                            "function": "sum",
                            "property": "quantity",
                            "alias": "sold",
                        }
                    ],
                    "limit": 1,
                },
                "depends_on": [],
                "bindings": [],
            },
            {
                "id": "buyers",
                "dsl": {
                    "select": "InvoiceLine",
                    "group_by": ["invoice.customer.country"],
                    "aggregate": [
                        {
                            "function": "sum",
                            "property": "quantity",
                            "alias": "sold",
                        }
                    ],
                },
                "depends_on": ["winner"],
                "bindings": ["winner.track.album.title -> track.album.title"],
            },
        ]
    )

    assert result == {
        "ok": False,
        "error": {
            "code": "validation_error",
            "message": (
                "workflow step 'buyers': bindings must be objects with "
                "from_step, from_path, and to_filter"
            ),
        },
    }
