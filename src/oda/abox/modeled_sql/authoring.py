"""Public Modeled SQL authoring contexts derived from one Semantic Catalog."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from ...errors import OdaError
from .catalog import SemanticCatalog, SemanticModel


_RECIPE_GUIDANCE: dict[str, tuple[str, tuple[str, ...]]] = {
    "row_lookup": (
        "Retrieve bounded rows by one or more public Properties.",
        ("Replace every <property> with a public Property from the root Model.",),
    ),
    "grouped_aggregate": (
        "Aggregate a numeric public measure by a public grouping Property.",
        (
            "Replace <measure_property> with a numeric public Property.",
            "After a to-many Link join, pre-aggregate the root grain in a CTE before aggregating a root measure.",
        ),
    ),
    "ranked_aggregate": (
        "Compute a grouped metric first, then rank the derived result.",
        (
            "Replace <measure_property> with a numeric public Property.",
            "Use a CTE before ranking when the metric crosses a to-many Link.",
        ),
    ),
    "multi_model_aggregate": (
        "Aggregate a public measure across one ordered public Link path.",
        (
            "Pass a non-empty ordered public link_path returned by find_entity_paths.",
            "Replace <group_property> and <measure_property> only with public Properties on Models in that path.",
            "Use the fanout scaffold when the measure belongs to the root Model and the path contains a to-many Link.",
        ),
    ),
    "segmented_aggregate": (
        "Identify bounded aggregate segments, then optionally drill into at most three returned segments.",
        (
            "Pass a non-empty ordered public link_path returned by find_entity_paths.",
            "Run identify_segments first and use only its returned segment values for drill_down_segments.",
            "Run drill_down_segments for at most three segment values; it is optional when the aggregate already answers the question.",
            "Use the fanout scaffold when the measure belongs to the root Model and the path contains a to-many Link.",
        ),
    ),
    "exists": (
        "Keep root rows that have at least one related row meeting a condition.",
        ("Replace <link> with one public Link and <RelatedModel> with its declared target Model.",),
    ),
    "not_exists": (
        "Keep root rows that have no related row meeting a condition.",
        ("Replace <link> with one public Link and <RelatedModel> with its declared target Model.",),
    ),
}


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

    def recipe(
        self, recipe: str, root_model: str, link_path: list[str] | None = None
    ) -> dict[str, Any]:
        """Render one supported public Modeled SQL authoring shape."""
        if recipe not in _RECIPE_GUIDANCE:
            raise OdaError(
                "validation_error",
                "recipe must be one of row_lookup, grouped_aggregate, ranked_aggregate, multi_model_aggregate, segmented_aggregate, exists, not_exists",
            )
        model = self._catalog.model(root_model)
        path_context = self._selected_link_path_context(model.name, link_path)
        if recipe in {"multi_model_aggregate", "segmented_aggregate"} and path_context is None:
            raise OdaError(
                "validation_error",
                f"{recipe} requires a non-empty ordered public link_path",
            )
        description, guidance = _RECIPE_GUIDANCE[recipe]
        result = {
            "recipe": recipe,
            "root_model": model.name,
            "description": description,
            "guidance": list(guidance),
            "query_context": self.model_context(model),
            "template": self._recipe_template(
                recipe, model.name, self.model_alias(model.name), path_context
            ),
            "evidence_requirements": self._evidence_requirements(recipe, model.name),
        }
        if path_context is not None:
            result["path_context"] = path_context
        if recipe == "segmented_aggregate":
            result["stages"] = self._segmented_aggregate_stages(path_context)
        return result

    def _selected_link_path_context(
        self, root_model: str, link_path: list[str] | None
    ) -> dict[str, Any] | None:
        if link_path is None:
            return None
        if not isinstance(link_path, list) or not link_path or any(
            not isinstance(link, str) or not link for link in link_path
        ):
            raise OdaError(
                "validation_error",
                "link_path must be a non-empty ordered list of public Link names",
            )
        current_model = self._catalog.model(root_model).name
        hops: list[dict[str, str]] = []
        fanout_links: list[str] = []
        for link in link_path:
            navigation = self._catalog.navigation(current_model, link)
            target_model = navigation.target_model
            hops.append(
                {
                    "from": current_model,
                    "link": navigation.name,
                    "to": target_model,
                    "targets_per_source": navigation.targets_per_source or "unknown",
                }
            )
            if navigation.targets_per_source in {"zero_or_many", "one_or_many"}:
                fanout_links.append(navigation.name)
            current_model = target_model
        context = {
            "links": list(link_path),
            "target_model": current_model,
            "hops": hops,
            **self.path_context(hops),
        }
        if fanout_links:
            root_alias = self.model_alias(root_model)
            context["fanout"] = {
                "root_to_many_links": fanout_links,
                "root_measure_preaggregation_required_when": (
                    f"when <measure_alias> is {root_alias}; pre-aggregate the root measure by a public root key before joining this path"
                ),
                "root_measure_preaggregation_template": self._root_measure_preaggregation_template(
                    root_model, root_alias, context
                ),
            }
        return context

    @staticmethod
    def _segmented_aggregate_stages(path_context: Mapping[str, Any]) -> list[dict[str, Any]]:
        from_and_joins = path_context["from_and_joins"]
        return [
            {
                "name": "identify_segments",
                "description": "Rank aggregate segments before deciding whether any segment needs more detail.",
                "template": ModeledSqlAuthoring._segmented_aggregate_template(from_and_joins),
                "max_result_rows": 10,
                "output_columns": ["segment_value", "metric"],
            },
            {
                "name": "drill_down_segments",
                "description": "Optionally inspect detail for only segment values returned by identify_segments.",
                "template": (
                    "SELECT <detail_alias>.<detail_property> AS detail_value,\n"
                    "       SUM(<measure_alias>.<measure_property>) AS metric\n"
                    f"{from_and_joins}\n"
                    "WHERE <group_alias>.<group_property> = :segment_value\n"
                    "GROUP BY <detail_alias>.<detail_property>\n"
                    "ORDER BY metric DESC\n"
                    "LIMIT 20"
                ),
                "max_segments": 3,
                "max_result_rows": 20,
                "requires": "Use one segment_value returned by identify_segments.",
            },
        ]

    @staticmethod
    def _segmented_aggregate_template(from_and_joins: str) -> str:
        return (
            "WITH segment_totals AS (\n"
            "  SELECT <group_alias>.<group_property> AS segment_value,\n"
            "         SUM(<measure_alias>.<measure_property>) AS metric\n"
            f"  {from_and_joins}\n"
            "  GROUP BY <group_alias>.<group_property>\n"
            ")\n"
            "SELECT segment_totals.segment_value AS segment_value,\n"
            "       segment_totals.metric AS metric\n"
            "FROM segment_totals AS segment_totals\n"
            "ORDER BY segment_totals.metric DESC\n"
            "LIMIT 10"
        )

    @staticmethod
    def _root_measure_preaggregation_template(
        root_model: str, root_alias: str, path_context: Mapping[str, Any]
    ) -> str:
        from_and_joins = path_context["from_and_joins"]
        return (
            "WITH root_measures AS (\n"
            f"  SELECT {root_alias}.<root_key_property> AS root_key,\n"
            f"         {root_alias}.<root_measure_property> AS root_measure\n"
            f"  FROM {root_model} AS {root_alias}\n"
            "),\n"
            "path_groups AS (\n"
            f"  SELECT DISTINCT {root_alias}.<root_key_property> AS root_key,\n"
            "         <group_alias>.<group_property> AS group_value\n"
            f"  {from_and_joins}\n"
            "),\n"
            "totals AS (\n"
            "  SELECT path_groups.group_value AS group_value, SUM(root_measures.root_measure) AS metric\n"
            "  FROM root_measures AS root_measures\n"
            "  JOIN path_groups AS path_groups ON root_measures.root_key = path_groups.root_key\n"
            "  GROUP BY path_groups.group_value\n"
            ")\n"
            "SELECT totals.group_value AS group_value, totals.metric AS metric\n"
            "FROM totals AS totals\n"
            "ORDER BY totals.metric DESC\n"
            "LIMIT 20"
        )

    @staticmethod
    def _recipe_template(
        recipe: str,
        root_model: str,
        root_alias: str,
        path_context: Mapping[str, Any] | None,
    ) -> str:
        if path_context is not None:
            from_and_joins = path_context["from_and_joins"]
            aliases = path_context["aliases"]
            path_aliases = path_context.get("path_aliases")
            node_aliases = (
                [entry["alias"] for entry in path_aliases]
                if isinstance(path_aliases, list)
                else [
                    aliases[path_context["hops"][0]["from"]],
                    *[aliases[hop["to"]] for hop in path_context["hops"]],
                ]
            )
            target_alias = node_aliases[-1]
            if recipe == "row_lookup":
                return (
                    f"SELECT {target_alias}.<property> AS value\n{from_and_joins}\n"
                    f"WHERE {target_alias}.<filter_property> = :filter_value\nORDER BY value\nLIMIT 20"
                )
            if recipe in {"grouped_aggregate", "ranked_aggregate"}:
                select = (
                    "SELECT <group_alias>.<group_property> AS group_value,\n"
                    "       SUM(<measure_alias>.<measure_property>) AS metric\n"
                    f"{from_and_joins}\nGROUP BY <group_alias>.<group_property>"
                )
                if recipe == "grouped_aggregate":
                    return f"{select}\nORDER BY metric DESC\nLIMIT 20"
                return (
                    "WITH totals AS (\n"
                    + "\n".join(f"  {line}" if line else line for line in select.splitlines())
                    + "\n)\nSELECT totals.group_value AS group_value, totals.metric AS metric\n"
                    "FROM totals AS totals\nORDER BY totals.metric DESC\nLIMIT 1"
                )
            if recipe == "multi_model_aggregate":
                return (
                    "SELECT <group_alias>.<group_property> AS group_value,\n"
                    "       SUM(<measure_alias>.<measure_property>) AS metric\n"
                    f"{from_and_joins}\n"
                    "GROUP BY <group_alias>.<group_property>\n"
                    "ORDER BY metric DESC\n"
                    "LIMIT 20"
                )
            if recipe == "segmented_aggregate":
                return ModeledSqlAuthoring._segmented_aggregate_template(from_and_joins)
            exists = "NOT EXISTS" if recipe == "not_exists" else "EXISTS"
            hops = path_context["hops"]
            first_hop = hops[0]
            inner_parts = [
                f"FROM {first_hop['to']} AS {node_aliases[1]}",
                *[
                    f"JOIN {hop['to']} AS {node_aliases[index + 1]} ON "
                    f"{node_aliases[index]}.{hop['link']} = {node_aliases[index + 1]}"
                    for index, hop in enumerate(hops[1:], 1)
                ],
            ]
            return (
                f"SELECT {root_alias}.<root_property> AS root_value\nFROM {root_model} AS {root_alias}\n"
                f"WHERE {exists} (\n  SELECT 1\n"
                + "\n".join(f"  {part}" for part in inner_parts)
                + f"\n  WHERE {root_alias}.{first_hop['link']} = {node_aliases[1]}"
                + f"\n    AND {target_alias}.<filter_property> = :filter_value\n)\nLIMIT 20"
            )
        if recipe == "row_lookup":
            return (
                f"SELECT {root_alias}.<property> AS value\nFROM {root_model} AS {root_alias}\n"
                f"WHERE {root_alias}.<filter_property> = :filter_value\n"
                f"ORDER BY {root_alias}.<property>\nLIMIT 20"
            )
        if recipe == "grouped_aggregate":
            return (
                "SELECT " + f"{root_alias}.<group_property> AS group_value,\n"
                f"       SUM({root_alias}.<measure_property>) AS metric\n"
                f"FROM {root_model} AS {root_alias}\nGROUP BY {root_alias}.<group_property>\n"
                "ORDER BY metric DESC\nLIMIT 20"
            )
        if recipe == "ranked_aggregate":
            return (
                "WITH totals AS (\n"
                f"  SELECT {root_alias}.<group_property> AS group_value,\n"
                f"         SUM({root_alias}.<measure_property>) AS metric\n"
                f"  FROM {root_model} AS {root_alias}\n"
                f"  GROUP BY {root_alias}.<group_property>\n"
                ")\nSELECT totals.group_value AS group_value, totals.metric AS metric\n"
                "FROM totals AS totals\nORDER BY totals.metric DESC\nLIMIT 1"
            )
        exists = "NOT EXISTS" if recipe == "not_exists" else "EXISTS"
        return (
            f"SELECT {root_alias}.<root_property> AS root_value\nFROM {root_model} AS {root_alias}\n"
            f"WHERE {exists} (\n  SELECT 1\n  FROM <RelatedModel> AS related\n"
            f"  WHERE {root_alias}.<link> = related\n"
            "    AND related.<filter_property> = :filter_value\n)\nLIMIT 20"
        )

    @staticmethod
    def _evidence_requirements(recipe: str, root_model: str) -> list[dict[str, Any]]:
        if recipe == "row_lookup":
            return [
                {
                    "reason": "Inspect sample rows or declared values only when the filter value is uncertain.",
                    "tool": "inspect_abox",
                    "mode_options": ["sample", "values"],
                    "concept": root_model,
                    "property": "<filter_property>",
                    "when": "when_filter_values_are_uncertain",
                    "required": False,
                }
            ]
        if recipe in {"multi_model_aggregate", "segmented_aggregate"}:
            return [
                {
                    "reason": "Confirm the aggregate measure's range, null coverage, and data shape on its selected path Model.",
                    "tool": "inspect_abox",
                    "mode": "stats",
                    "concept": "<measure_model>",
                    "property": "<measure_property>",
                    "required": True,
                },
                {
                    "reason": "Confirm the grouping Property's coverage and cardinality on its selected path Model.",
                    "tool": "inspect_abox",
                    "mode": "stats",
                    "concept": "<group_model>",
                    "property": "<group_property>",
                    "required": True,
                },
                {
                    "reason": "Confirm the public Link path and root grain before aggregating across related Models.",
                    "tool": "find_entity_paths",
                    "required": True,
                },
            ]
        if recipe in {"grouped_aggregate", "ranked_aggregate"}:
            return [
                {
                    "reason": "Confirm the aggregate measure's range, null coverage, and data shape.",
                    "tool": "inspect_abox",
                    "mode": "stats",
                    "concept": root_model,
                    "property": "<measure_property>",
                    "required": True,
                },
                {
                    "reason": "Confirm the grouping property's coverage and cardinality.",
                    "tool": "inspect_abox",
                    "mode": "stats",
                    "concept": root_model,
                    "property": "<group_property>",
                    "required": True,
                },
                {
                    "reason": "Confirm the public Link path and root grain before aggregating across a related Model.",
                    "tool": "find_entity_paths",
                    "when": "when_using_related_model",
                    "required": True,
                },
            ]
        return [
            {
                "reason": "Confirm the public Link and its declared target Model before writing the correlation.",
                "tool": "get_ontology_entity",
                "concept": root_model,
                "required": True,
            },
            {
                "reason": "Inspect the related filter Property before using a value whose shape is uncertain.",
                "tool": "inspect_abox",
                "mode": "stats",
                "concept": "<RelatedModel>",
                "property": "<filter_property>",
                "when": "when_related_filter_values_are_uncertain",
                "required": False,
            },
        ]
