"""T-Box path search over Object Types and Rules for the ``find_entity_paths`` tool."""

from __future__ import annotations

from typing import Any, Optional

from ..context.recall.index import OntologyKind
from ..rules.introspection import RuleIntrospection
from ..tbox.model import TBox

Node = tuple[OntologyKind, str]


def _adjacency(tbox: TBox) -> dict[Node, list[dict[str, Any]]]:
    """Build the deterministic mixed discovery graph keyed by ``(kind, name)``."""
    adj: dict[Node, list[dict[str, Any]]] = {}

    def add(source: Node, target: Node, edge_type: str, **extra: Any) -> None:
        adj.setdefault(source, []).append(
            {
                "edge_type": edge_type,
                "from": source[1],
                "from_kind": source[0],
                "to": target[1],
                "to_kind": target[0],
                **extra,
            }
        )
    for name, ot in tbox.object_types.items():
        source = ("object_type", name)
        adj.setdefault(source, [])
        for link_name, link in ot.links.items():
            target = ("object_type", link.target)
            add(source, target, "link", link=link_name, direction="forward", cardinality=link.cardinality)
            add(target, source, "link", link=link_name, direction="backward", cardinality=link.cardinality)
    for name, rule in tbox.rules.items():
        source = ("rule", name)
        add(source, ("object_type", rule.subject), "subject", direction="forward")
        add(("object_type", rule.subject), source, "subject", direction="backward")
        for target_name in rule.uses.object_types:
            target = ("object_type", target_name)
            add(source, target, "uses_object", direction="forward")
            add(target, source, "uses_object", direction="backward")
        for target_name in rule.uses.rules:
            target = ("rule", target_name)
            add(source, target, "uses_rule", direction="forward")
            add(target, source, "uses_rule", direction="backward")
    return adj


def relate_paths(
    tbox: TBox,
    start: str,
    goal: str,
    max_depth: Optional[int] = None,
    max_paths: Optional[int] = None,
    kind_start: OntologyKind | None = None,
    kind_goal: OntologyKind | None = None,
) -> list[list[dict[str, Any]]]:
    """Return up to ``max_paths`` simple mixed-ontology paths from start to goal.

    Each path is ordered shortest-first and its nodes have both a name and kind.
    """
    from ..runtime.config import DEFAULT_CONFIG

    rc = DEFAULT_CONFIG.relate
    if max_depth is None:
        max_depth = rc.max_path_depth
    if max_paths is None:
        max_paths = rc.max_paths
    resolver = RuleIntrospection(tbox)
    resolved_start = resolver.resolve(start, kind_start)
    resolved_goal = resolver.resolve(goal, kind_goal)
    start_node: Node = (resolved_start.kind, resolved_start.name)
    goal_node: Node = (resolved_goal.kind, resolved_goal.name)
    if start_node == goal_node:
        return []

    adj = _adjacency(tbox)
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
            neighbor: Node = (hop["to_kind"], hop["to"])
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
