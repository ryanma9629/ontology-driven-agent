"""Result digest shaping (SPEC §7: the ``digest`` on ``query_abox``).

Summarizes a query result so an agent can "see" its shape, a preview, and
the value distribution of low-cardinality columns — without re-reading raw
rows. The distribution reflects the returned page only (see the grilling
decision); full-distribution statistics belong to ``inspect_abox(mode="values")``.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

def build_digest(
    items: list[dict],
    truncated: bool,
    max_distinct: Optional[int] = None,
    max_values: Optional[int] = None,
) -> dict[str, Any]:
    """Return ``{shape, preview, distributions}`` for a result page."""
    from ..runtime.config import DEFAULT_CONFIG

    dc = DEFAULT_CONFIG.digest
    if max_distinct is None:
        max_distinct = dc.max_distinct
    if max_values is None:
        max_values = dc.max_values
    if not items:
        return {
            "shape": {"rows": 0, "columns": 0, "truncated": truncated},
            "preview": [],
            "distributions": {},
        }

    columns = list(items[0].keys())
    distributions: dict[str, list[dict]] = {}
    for key in columns:
        values = [item.get(key) for item in items]
        if any(isinstance(v, (dict, list)) for v in values):
            continue  # nested (traverse) values are not distributed
        counts = Counter(values)
        if 0 < len(counts) <= max_distinct and len(counts) < len(items):
            distributions[key] = [
                {"value": value, "count": count}
                for value, count in counts.most_common(max_values)
            ]

    return {
        "shape": {
            "rows": len(items),
            "columns": len(columns),
            "truncated": truncated,
        },
        "preview": items[:3],
        "distributions": distributions,
    }
