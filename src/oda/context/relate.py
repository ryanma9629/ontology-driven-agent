"""T-Box path search (SPEC §7: the ``relate`` tool).

Finds the shortest link chains between two Object Types by breadth-first
search over the link graph, navigating bidirectionally (a link's target is
reachable from both ends — the query engine already navigates both ways).
Returns hops so the model can write the corresponding DSL query; instance
data is NOT expanded here (ADR-0007).
"""

from __future__ import annotations

from typing import Any

from ..errors import OdaError
from ..tbox.model import TBox




def _adjacency(tbox: TBox) -> dict[str, list[tuple[str, str, str, str]]]:
    """node -> [(neighbor, link_name, direction, cardinality)]."""
    adj: dict[str, list[tuple[str, str, str, str]]] = {}
    for name, ot in tbox.object_types.items():
        adj.setdefault(name, [])
        for link_name, link in ot.links.items():
            adj[name].append((link.target, link_name, "forward", link.cardinality))
            adj.setdefault(link.target, []).append(
                (name, link_name, "backward", link.cardinality)
            )
    return adj


def relate_paths(
    tbox: TBox,
    start: str,
    goal: str,
    max_depth: Optional[int] = None,
    max_paths: Optional[int] = None,
) -> list[list[dict[str, Any]]]:
    """Return up to ``max_paths`` shortest simple link chains from start to goal.

    Each path is a list of hops ``{link, from, to, direction, cardinality}``,
    ordered shortest-first. ``direction`` is ``forward`` when the link is
    declared on ``from`` and ``backward`` when it is declared on ``to``.
    """
    from ..runtime.config import DEFAULT_CONFIG

    rc = DEFAULT_CONFIG.relate
    if max_depth is None:
        max_depth = rc.max_path_depth
    if max_paths is None:
        max_paths = rc.max_paths
    if start not in tbox.object_types:
        raise OdaError("unknown_concept", f"unknown object type {start!r}")
    if goal not in tbox.object_types:
        raise OdaError("unknown_concept", f"unknown object type {goal!r}")
    if start == goal:
        return []

    adj = _adjacency(tbox)
    results: list[list[dict[str, Any]]] = []

    def dfs(node: str, hops: list[dict[str, Any]], visited: set[str]) -> None:
        if len(results) >= max_paths:
            return
        if node == goal:
            results.append(list(hops))
            return
        if len(hops) >= max_depth:
            return
        for neighbor, link_name, direction, cardinality in adj.get(node, []):
            if neighbor in visited:
                continue
            visited.add(neighbor)
            dfs(
                neighbor,
                hops
                + [
                    {
                        "link": link_name,
                        "from": node,
                        "to": neighbor,
                        "direction": direction,
                        "cardinality": cardinality,
                    }
                ],
                visited,
            )
            visited.remove(neighbor)

    dfs(start, [], {start})
    results.sort(key=len)
    return results[:max_paths]


def summarize(hops: list[dict[str, Any]]) -> tuple[list[str], str]:
    """The concept chain and a human-readable arrow summary of a path."""
    concepts = [hops[0]["from"]] + [hop["to"] for hop in hops]
    parts = [concepts[0]]
    for hop in hops:
        arrow = "->" if hop["direction"] == "forward" else "<-"
        parts.append(f"-[{hop['link']}]-{arrow}")
        parts.append(hop["to"])
    return concepts, " ".join(parts)
