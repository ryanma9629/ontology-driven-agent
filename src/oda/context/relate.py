"""T-Box link-path search for the ``find_entity_paths`` tool."""

from __future__ import annotations

from typing import Any, Optional

from ..abox.modeled_sql.catalog import SemanticCatalog, compile_semantic_catalog
from ..errors import OdaError
from ..tbox.model import TBox

Node = str


def _adjacency(catalog: SemanticCatalog) -> dict[Node, list[dict[str, Any]]]:
    """Build the deterministic Object Type link graph."""
    adj: dict[Node, list[dict[str, Any]]] = {}

    def add(source: Node, target: Node, **extra: Any) -> None:
        adj.setdefault(source, []).append(
            {
                "edge_type": "link",
                "from": source,
                "from_kind": "object_type",
                "to": target,
                "to_kind": "object_type",
                **extra,
            }
        )
    for model in catalog.models:
        source = model.name
        adj.setdefault(source, [])
    for navigation in catalog.navigations:
        add(
            navigation.source_model,
            navigation.target_model,
            link=navigation.name,
            direction="backward" if navigation.is_inverse else "forward",
            cardinality=navigation.cardinality or navigation.targets_per_source,
        )
    return adj


def relate_paths(
    catalog: SemanticCatalog | TBox,
    start: str,
    goal: str,
    max_depth: Optional[int] = None,
    max_paths: Optional[int] = None,
    kind_start: str | None = None,
    kind_goal: str | None = None,
) -> list[list[dict[str, Any]]]:
    """Return up to ``max_paths`` simple Object Type link paths."""
    from ..runtime.config import DEFAULT_CONFIG

    rc = DEFAULT_CONFIG.relate
    if max_depth is None:
        max_depth = rc.max_path_depth
    if max_paths is None:
        max_paths = rc.max_paths
    if kind_start not in (None, "object_type") or kind_goal not in (None, "object_type"):
        raise OdaError("validation_error", "find_entity_paths supports object type concepts only")
    # Keep the pre-Modeled-SQL service entry point readable until Task 6 moves
    # it to a snapshot-pinned catalog. New callers must pass a catalog.
    if isinstance(catalog, TBox):
        catalog = compile_semantic_catalog(catalog, "unversioned")
    if start not in {model.name for model in catalog.models} or goal not in {
        model.name for model in catalog.models
    }:
        raise OdaError(
            "unknown_concept", "find_entity_paths supports known object type concepts only"
        )
    start_node: Node = start
    goal_node: Node = goal
    if start_node == goal_node:
        return []

    adj = _adjacency(catalog)
    results: list[list[dict[str, Any]]] = []

    def dfs(node: Node, hops: list[dict[str, Any]], visited: set[Node]) -> None:
        if len(results) >= max_paths:
            return
        if node == goal_node:
            results.append(list(hops))
            return
        if len(hops) >= max_depth:
            return
        for hop in adj.get(node, []):
            neighbor: Node = hop["to"]
            if neighbor in visited:
                continue
            visited.add(neighbor)
            dfs(neighbor, hops + [hop], visited)
            visited.remove(neighbor)

    dfs(start_node, [], {start_node})
    results.sort(key=len)
    return results[:max_paths]


def summarize(hops: list[dict[str, Any]]) -> tuple[list[str], str]:
    """The concept chain and a human-readable arrow summary of a path."""
    concepts = [hops[0]["from"]] + [hop["to"] for hop in hops]
    parts = [concepts[0]]
    for hop in hops:
        arrow = "->" if hop["direction"] == "forward" else "<-"
        parts.append(f"-[{hop.get('link', hop['edge_type'])}]-{arrow}")
        parts.append(hop["to"])
    return concepts, " ".join(parts)
