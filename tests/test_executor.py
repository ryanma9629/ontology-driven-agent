"""Integration tests for the executor: CompiledQuery -> real PostgreSQL rows.

Requires the Chinook test database (README: Test environment). Tests skip
when the database is not reachable.
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from ontoda.query.dsl import Query
from ontoda.query.errors import QueryError
from ontoda.query.executor import QueryExecutor
from ontoda.query.rewrite import build_query
from ontoda.tbox.loader import load_tbox, parse_tbox


@pytest.fixture(scope="module")
def tbox():
    return load_tbox("examples/chinook.yaml")


@pytest.fixture(scope="module")
def executor(engine):
    return QueryExecutor(engine)


def test_chinook_yaml_is_valid(tbox) -> None:
    assert "Invoice" in tbox.object_types
    assert "Playlist" in tbox.object_types


def test_execute_invoice_page_is_truncated(executor, tbox) -> None:
    cq = build_query(tbox, Query(select="Invoice", limit=5))
    result = executor.execute(cq)
    assert len(result.items) == 5
    assert result.truncated is True  # 412 invoices exist
    assert result.next_cursor is not None
    first = result.items[0]
    assert first["invoice_id"] is not None
    assert "total" in first
    assert "billing_country" in first


def test_execute_not_truncated_when_exhausted(executor, tbox) -> None:
    cq = build_query(tbox, Query(select="Employee", limit=100))
    result = executor.execute(cq)
    assert len(result.items) == 8  # only 8 employees
    assert result.truncated is False
    assert result.next_cursor is None


def test_where_equality_filters_rows(executor, tbox) -> None:
    cq = build_query(tbox, Query(select="Customer", where={"country": "USA"}, limit=100))
    result = executor.execute(cq)
    assert len(result.items) > 0
    assert all(item["country"] == "USA" for item in result.items)


def test_where_link_path_joins_matches_direct_sql(executor, tbox, engine) -> None:
    cq = build_query(tbox, Query(select="Invoice", where={"customer.country": "USA"}, limit=10))
    result = executor.execute(cq)
    with engine.connect() as conn:
        expected = conn.execute(
            sa.text(
                "SELECT count(*) FROM invoice JOIN customer "
                "ON invoice.customer_id = customer.customer_id "
                "WHERE customer.country = 'USA'"
            )
        ).scalar_one()
    assert len(result.items) == min(10, expected)


def test_traverse_nests_linked_object(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Invoice",
            where={"invoice_id": 1},
            traverse=[{"link": "customer", "project": ["first_name", "last_name"]}],
        ),
    )
    result = executor.execute(cq)
    assert len(result.items) == 1
    customer = result.items[0]["customer"]
    assert isinstance(customer, dict)
    assert "first_name" in customer
    assert "last_name" in customer


def test_cursor_pagination_walks_all_pages(executor, tbox) -> None:
    page1 = executor.execute(build_query(tbox, Query(select="Customer", limit=10)))
    assert len(page1.items) == 10
    assert page1.truncated is True
    assert page1.items[0] != executor.execute(
        build_query(tbox, Query(select="Customer", limit=10)), cursor=page1.next_cursor
    ).items[0]

    cursor = page1.next_cursor
    pages = 1
    while cursor is not None:
        page = executor.execute(build_query(tbox, Query(select="Customer", limit=10)), cursor=cursor)
        cursor = page.next_cursor
        pages += 1
    assert pages == 6  # 59 customers, 10 per page


def test_invalid_cursor_rejected(executor, tbox) -> None:
    with pytest.raises(QueryError) as exc:
        executor.execute(build_query(tbox, Query(select="Customer", limit=10)), cursor="abc")
    assert exc.value.code == "validation_error"


def test_order_by_applied_in_database(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(select="Track", order_by=[{"property": "milliseconds", "direction": "desc"}], limit=3),
    )
    result = executor.execute(cq)
    durations = [item["milliseconds"] for item in result.items]
    assert durations == sorted(durations, reverse=True)
    assert durations[0] > 0


def test_many_to_many_filter_through_join_table(executor, tbox) -> None:
    # Every invoice_line references a track; filter invoices by a track property.
    cq = build_query(tbox, Query(select="Invoice", where={"lines.track.unit_price": 0.99}, limit=10))
    result = executor.execute(cq)
    assert len(result.items) > 0


def test_jsonpath_property_extraction(engine, executor) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text("CREATE TABLE IF NOT EXISTS ontoda_meta_demo (id INT PRIMARY KEY, meta JSONB NOT NULL)")
        )
        conn.execute(sa.text("TRUNCATE ontoda_meta_demo"))
        conn.execute(
            sa.text(
                "INSERT INTO ontoda_meta_demo VALUES (1, '{\"tier\": \"gold\"}'), (2, '{\"tier\": \"vip\"}')"
            )
        )
    mini = parse_tbox(
        {
            "object_types": {
                "Demo": {
                    "description": "jsonb demo",
                    "source": "ontoda_meta_demo",
                    "key": "id",
                    "properties": {"tier": {"type": "string", "source": "meta.tier"}},
                }
            }
        }
    )
    cq = build_query(mini, Query(select="Demo", where={"tier": "gold"}))
    result = executor.execute(cq)
    assert len(result.items) == 1
    assert result.items[0]["tier"] == "gold"


def test_self_referential_join_executes(executor, tbox) -> None:
    # Employee.reports_to is a self-link; the join must produce valid SQL
    # (regression: auto-named aliases rendered as bind-placeholder text).
    cq = build_query(
        tbox,
        Query(
            select="Employee",
            where={"reports_to.first_name": "Andrew"},
            project=["title", "last_name"],
        ),
    )
    result = executor.execute(cq)
    assert len(result.items) >= 1
    assert all(item["last_name"] for item in result.items)


def test_one_to_many_self_link_executes(executor, tbox) -> None:
    # Employee.direct_reports is the inverse (1:N) self-link
    cq = build_query(
        tbox,
        Query(
            select="Employee",
            where={"direct_reports.first_name": "Nancy"},
            project=["title"],
        ),
    )
    result = executor.execute(cq)
    assert len(result.items) >= 1


def test_aggregate_top_countries_by_spend(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Invoice",
            group_by=["customer.country"],
            aggregate=[{"function": "sum", "property": "total"}],
            order_by=[{"property": "sum_total", "direction": "desc"}],
            limit=3,
        ),
    )
    result = executor.execute(cq)
    assert [float(i["sum_total"]) for i in result.items] == pytest.approx(
        [523.06, 303.96, 195.10]
    )
    assert result.items[0]["customer.country"] == "USA"
    assert result.truncated is True  # 24 countries exist; limit 3 → more groups
    assert result.next_cursor is not None


def test_aggregate_having_filters_groups(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Invoice",
            group_by=["customer.country"],
            aggregate=[{"function": "sum", "property": "total"}],
            having={"sum_total": {"$gt": 200}},
            order_by=[{"property": "sum_total", "direction": "desc"}],
        ),
    )
    result = executor.execute(cq)
    assert [float(i["sum_total"]) for i in result.items] == pytest.approx([523.06, 303.96])


def test_aggregate_count_and_max(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Invoice",
            group_by=["customer.country"],
            aggregate=[{"function": "count"}, {"function": "max", "property": "total"}],
            order_by=[{"property": "count", "direction": "desc"}],
            limit=5,
        ),
    )
    result = executor.execute(cq)
    assert len(result.items) == 5
    first = result.items[0]
    assert "customer.country" in first and "count" in first and "max_total" in first
    assert int(first["count"]) > 0
    assert float(first["max_total"]) > 0
