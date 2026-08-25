"""Integration tests for the executor: CompiledQuery -> real PostgreSQL rows.

Requires the Chinook test database (README: Test environment). Tests skip
when the database is not reachable.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
import sqlalchemy as sa

from oda.abox.query.dsl import Query
from oda.abox.query.errors import QueryError
from oda.abox.backends.relational.executor import QueryExecutor
from oda.abox.backends.relational.compiler import build_query
from oda.tbox.loader import load_tbox, parse_tbox


@pytest.fixture(scope="module")
def tbox():
    return load_tbox("examples/chinook/tbox.yaml")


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


def test_response_budget_truncates_with_a_machine_readable_reason(executor, tbox) -> None:
    result = executor.execute(
        build_query(
            tbox,
            Query(select="Invoice", project=["billing_address"], limit=5),
            max_response_bytes=150,
        )
    )
    assert result.truncated is True
    assert "response_bytes" in result.truncation_reasons
    assert len(result.items) < 5


def test_deferred_traverse_budget_truncates_linked_rows(executor, tbox) -> None:
    result = executor.execute(
        build_query(
            tbox,
            Query(
                select="Invoice",
                where={"invoice_id": 1},
                traverse=[{"link": "lines", "project": ["quantity"]}],
            ),
            max_deferred_traverse_rows=1,
        )
    )
    assert len(result.items) == 1
    assert len(result.items[0]["lines"]) == 1
    assert result.truncated is True
    assert result.truncation_reasons == ["deferred_traverse_rows:lines"]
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
                "SELECT count(*) FROM chinook.invoice JOIN chinook.customer "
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


def test_derived_full_name_is_qualified_in_joined_aggregate(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Invoice",
            group_by=["customer.support_rep.full_name"],
            aggregate=[{"function": "sum", "property": "total", "alias": "revenue"}],
            order_by=[{"property": "revenue", "direction": "desc"}],
            limit=3,
        ),
    )

    result = executor.execute(cq)

    assert result.items == [
        {"customer.support_rep.full_name": "Jane Peacock", "revenue": Decimal("833.04")},
        {"customer.support_rep.full_name": "Margaret Park", "revenue": Decimal("775.40")},
        {"customer.support_rep.full_name": "Steve Johnson", "revenue": Decimal("720.16")},
    ]


def test_derived_full_name_is_qualified_in_self_join_traverse(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Employee",
            project=["employee_id", "full_name"],
            traverse=[{"link": "reports_to", "project": ["employee_id", "full_name"]}],
            limit=20,
        ),
    )

    result = executor.execute(cq)

    nancy = next(item for item in result.items if item["full_name"] == "Nancy Edwards")
    assert nancy["reports_to"]["full_name"] == "Andrew Adams"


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


def test_null_filter_matches_direct_sql(executor, tbox, engine) -> None:
    result = executor.execute(
        build_query(
            tbox,
            Query(
                select="Customer",
                where={"company": {"$not_null": True}},
                aggregate=[{"function": "count"}],
            ),
        )
    )
    with engine.connect() as conn:
        expected = conn.execute(sa.text("SELECT count(*) FROM chinook.customer WHERE company IS NOT NULL")).scalar_one()
    assert result.items == [{"count": expected}]


def test_relationship_empty_filter_matches_direct_sql(executor, tbox, engine) -> None:
    result = executor.execute(
        build_query(
            tbox,
            Query(
                select="Track",
                where={"invoice_lines": {"$empty": True}},
                aggregate=[{"function": "count"}],
            ),
        )
    )
    with engine.connect() as conn:
        expected = conn.execute(
            sa.text(
                "SELECT count(*) FROM chinook.track t "
                "WHERE NOT EXISTS (SELECT 1 FROM chinook.invoice_line il WHERE t.track_id = il.track_id)"
            )
        ).scalar_one()
    assert result.items == [{"count": expected}]


def test_date_bucket_aggregate_matches_direct_sql(executor, tbox, engine) -> None:
    result = executor.execute(
        build_query(
            tbox,
            Query(
                select="Invoice",
                group_by=[
                    {
                        "date_bucket": {
                            "property": "invoice_date",
                            "grain": "year",
                            "alias": "invoice_year",
                        }
                    }
                ],
                aggregate=[{"function": "sum", "property": "total", "alias": "revenue"}],
                order_by=[{"property": "invoice_year"}],
                limit=10,
            ),
        )
    )
    with engine.connect() as conn:
        expected = conn.execute(
            sa.text(
                "SELECT date_trunc('year', invoice_date) AS invoice_year, sum(total) AS revenue "
                "FROM chinook.invoice GROUP BY 1 ORDER BY 1 LIMIT 10"
            )
        ).all()

    assert result.items == [
        {"invoice_year": invoice_year, "revenue": revenue}
        for invoice_year, revenue in expected
    ]


def test_jsonpath_property_extraction(engine, executor) -> None:
    with engine.begin() as conn:
        conn.execute(
            sa.text("CREATE TABLE IF NOT EXISTS oda_meta_demo (id INT PRIMARY KEY, meta JSONB NOT NULL)")
        )
        conn.execute(sa.text("TRUNCATE oda_meta_demo"))
        conn.execute(
            sa.text(
                "INSERT INTO oda_meta_demo VALUES (1, '{\"tier\": \"gold\"}'), (2, '{\"tier\": \"vip\"}')"
            )
        )
    mini = parse_tbox(
        {
            "object_types": {
                "Demo": {
                    "description": "jsonb demo",
                    "source": "oda_meta_demo",
                    "key": "id",
                    "properties": {
                        "tier": {
                            "type": "string",
                            "source": "meta.tier",
                            "description": "Customer tier in JSON metadata.",
                        }
                    },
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


def test_aggregate_distinct_customers_per_country(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Invoice",
            group_by=["customer.country"],
            aggregate=[{"function": "count", "property": "customer.email", "distinct": True}],
            order_by=[{"property": "count_customer_email", "direction": "desc"}],
            limit=1,
        ),
    )
    result = executor.execute(cq)
    assert result.items[0]["customer.country"] == "USA"
    assert int(result.items[0]["count_customer_email"]) == 13  # 13 distinct USA customers


def test_traverse_one_to_many_returns_lists(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Customer",
            where={"customer_id": 1},
            traverse=[{"link": "invoices", "project": ["total", "billing_country"]}],
        ),
    )
    result = executor.execute(cq)
    assert len(result.items) == 1
    invoices = result.items[0]["invoices"]
    assert isinstance(invoices, list)
    assert len(invoices) > 0
    assert "total" in invoices[0] and "billing_country" in invoices[0]
    assert "customer_id" in result.items[0]  # key stays visible in projection


def test_traverse_many_to_many_returns_lists(executor, tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Playlist",
            where={"playlist_id": 1},
            traverse=[{"link": "tracks", "project": ["name"]}],
        ),
    )
    result = executor.execute(cq)
    assert len(result.items) == 1
    tracks = result.items[0]["tracks"]
    assert isinstance(tracks, list)
    assert len(tracks) > 0
    assert all("name" in t for t in tracks)


def test_traverse_lists_respect_pagination(executor, tbox) -> None:
    # limit applies to base objects; each item carries its full linked list
    cq = build_query(
        tbox,
        Query(
            select="Customer",
            limit=3,
            traverse=[{"link": "invoices", "project": ["total"]}],
        ),
    )
    result = executor.execute(cq)
    assert len(result.items) == 3
    assert all("invoices" in item for item in result.items)
    assert result.truncated is True  # more customers exist


def test_aggregate_median_cross_checked(executor, tbox, engine) -> None:
    cq = build_query(
        tbox,
        Query(select="Invoice", aggregate=[{"function": "median", "property": "total"}]),
    )
    result = executor.execute(cq)
    got = float(result.items[0]["median_total"])
    with engine.connect() as conn:
        expected = conn.execute(
            sa.text("SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY total) FROM chinook.invoice")
        ).scalar_one()
    assert got == pytest.approx(float(expected))


def test_top_n_tracks_per_genre(executor, tbox, engine) -> None:
    from collections import Counter

    cq = build_query(
        tbox,
        Query(
            select="InvoiceLine",
            group_by=["track.genre.name", "track.name"],
            aggregate=[{"function": "sum", "property": "quantity", "alias": "sold"}],
            top_n={
                "partition_by": ["track.genre.name"],
                "order_by": [{"property": "sold", "direction": "desc"}],
                "per_group": 5,
            },
            order_by=[{"property": "track.genre.name"}],
        ),
    )
    result = executor.execute(cq)
    per_genre = Counter(i["track.genre.name"] for i in result.items)
    assert per_genre and all(count <= 5 for count in per_genre.values())
    # each genre's rows are ranked by sold quantity descending
    rock = [i for i in result.items if i["track.genre.name"] == "Rock"]
    assert rock
    sold = [float(i["sold"]) for i in rock]
    assert sold == sorted(sold, reverse=True)
    # cross-check against raw SQL: total rows equals the raw top-5-per-genre
    with engine.connect() as conn:
        raw_total = conn.execute(
            sa.text(
                """
                SELECT count(*) FROM (
                    SELECT genre.name, track.name,
                           SUM(invoice_line.quantity) AS sold,
                           ROW_NUMBER() OVER (
                               PARTITION BY genre.name
                               ORDER BY SUM(invoice_line.quantity) DESC
                           ) AS rn
                    FROM chinook.invoice_line
                    JOIN chinook.track ON invoice_line.track_id = track.track_id
                    JOIN chinook.genre ON track.genre_id = genre.genre_id
                    GROUP BY genre.name, track.name
                ) t WHERE rn <= 5
                """
            )
        ).scalar_one()
    # walk all pages (100-row cap) and compare the full result to raw SQL
    all_items = list(result.items)
    cursor = result.next_cursor
    while cursor is not None:
        page = executor.execute(cq, cursor=cursor)
        all_items.extend(page.items)
        cursor = page.next_cursor
    assert len(all_items) == raw_total
