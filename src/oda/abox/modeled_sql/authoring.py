"""Public Modeled SQL authoring contexts derived from one Semantic Catalog."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .catalog import SemanticCatalog, SemanticModel


class ModeledSqlAuthoring:
    """Render stable public Link syntax for one snapshot-pinned Semantic Catalog."""

    def __init__(self, catalog: SemanticCatalog) -> None:
        self._catalog = catalog

    @staticmethod
    def model_alias(model_name: str) -> str:
        """Return a deterministic alias based only on a public Model name."""
        return re.sub(r"(?<!^)(?=[A-Z])", "_", model_name).lower()

    def model_context(self, model: SemanticModel) -> dict[str, Any]:
        """Render public one-hop Link guidance for one Semantic Model."""
        root_alias = self.model_alias(model.name)

        def related_alias(model_name: str) -> str:
            alias = self.model_alias(model_name)
            return f"{alias}_related" if alias == root_alias else alias

        outgoing = []
        for navigation in sorted(
            (item for item in self._catalog.navigations if item.source_model == model.name),
            key=lambda item: (item.name, item.target_model),
        ):
            target_alias = related_alias(navigation.target_model)
            outgoing.append(
                {
                    "link": navigation.name,
                    "target": navigation.target_model,
                    "join": (
                        f"JOIN {navigation.target_model} AS {target_alias} "
                        f"ON {root_alias}.{navigation.name} = {target_alias}"
                    ),
                }
            )

        incoming = []
        for navigation in sorted(
            (item for item in self._catalog.navigations if item.target_model == model.name),
            key=lambda item: (item.source_model, item.name),
        ):
            source_alias = related_alias(navigation.source_model)
            incoming.append(
                {
                    "from": navigation.source_model,
                    "link": navigation.name,
                    "join": (
                        f"JOIN {navigation.source_model} AS {source_alias} "
                        f"ON {source_alias}.{navigation.name} = {root_alias}"
                    ),
                }
            )

        return {
            "from": f"FROM {model.name} AS {root_alias}",
            "outgoing_links": outgoing,
            "incoming_links": incoming,
        }

    def path_context(self, hops: Sequence[Mapping[str, str]]) -> dict[str, Any]:
        """Render an ordered public Link path already selected by a caller."""
        start = hops[0]["from"]
        models = [start, *[hop["to"] for hop in hops]]
        occurrences: dict[str, int] = {}
        node_aliases: list[str] = []
        for model in models:
            base = self.model_alias(model)
            occurrences[model] = occurrences.get(model, 0) + 1
            node_aliases.append(base if occurrences[model] == 1 else f"{base}_{occurrences[model]}")

        aliases = {
            model: alias
            for model, alias in zip(models, node_aliases)
            if occurrences[model] == 1
        }
        parts = [f"FROM {start} AS {node_aliases[0]}"]
        for index, hop in enumerate(hops):
            parts.append(
                f"JOIN {hop['to']} AS {node_aliases[index + 1]} "
                f"ON {node_aliases[index]}.{hop['link']} = {node_aliases[index + 1]}"
            )
        context: dict[str, Any] = {"from_and_joins": " ".join(parts), "aliases": aliases}
        if len(aliases) != len(models):
            context["path_aliases"] = [
                {"path_index": index, "model": model, "alias": alias}
                for index, (model, alias) in enumerate(zip(models, node_aliases))
            ]
        return context
