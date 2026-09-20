"""Stateless repair requirements shared by every ODA client surface."""

from __future__ import annotations

REPAIR_DIRECTIVES = {
    "fanout_aggregate_requires_preaggregation": (
        "Pre-aggregate by the root key in a CTE, aggregate a child measure, or use "
        "COUNT(DISTINCT root_key) before the to-many Link fan-out."
    ),
    "analytical_plan_required": (
        "For this cross-Model analysis, call find_entity_paths for the relevant Models, then "
        "get_modeled_sql_recipe with that exact public Link path before retrying the final evidence query."
    ),
    "semantic_from_required": (
        "Give the final SELECT a FROM semantic Model AS alias or CTE AS alias; scalar subqueries "
        "alone are not a valid query root."
    ),
    "physical_execution_failed": (
        "Use a simpler portable Modeled SQL expression or query shape, re-check public Models and "
        "Properties, and do not repeat the same physical execution path."
    ),
    "public_property_required": (
        "Re-read the referenced Model and use only declared public Properties. If the name is a Link, "
        "use it only as source.link = target_alias in query_abox, never as an inspectable Property."
    ),
    "canonical_link_required": (
        "Rewrite the relationship with one declared public Link predicate: "
        "source.link = target_alias. Re-read the source Model's Links if the role is uncertain."
    ),
    "relation_alias_required": "Give every Model and CTE an explicit AS alias before referencing it.",
    "projection_alias_required": "Give every SELECT projection an explicit AS output_label.",
    "wildcard_projection_unsupported": (
        "List each needed public Property explicitly; SELECT * is not supported by Modeled SQL."
    ),
    "parameter_binding_required": (
        "Pass every named :parameter in the separate parameters object, with no missing or surplus names."
    ),
    "semantic_type_alignment_required": (
        "Compare compatible semantic types; use a typed literal or explicit portable CAST when conversion is intended."
    ),
    "grouping_expression_required": (
        "Add each non-aggregate projected expression to GROUP BY, or project only direct qualified GROUP BY Properties."
    ),
    "portable_expression_required": (
        "Replace dialect-specific operators with an allowlisted portable expression; use CONCAT(...) instead of ||."
    ),
    "derived_relation_only": (
        "Stage Model results in a CTE or subquery, then join typed Derived Relations by compatible "
        "output columns; never join a Model directly to a Derived Relation."
    ),
    "expression_property_values_unsupported": (
        "Do not enumerate values for this expression Property; use inspect_abox with stats or sample instead."
    ),
    "schema_mapping_required": (
        "Do not retry an equivalent Link query. Preserve available evidence and re-check the ontology before "
        "choosing an independent route."
    ),
}


ANALYTICAL_QUERY_RECOVERY_CLASSES = frozenset(
    {
        "fanout_aggregate_requires_preaggregation",
        "public_property_required",
        "projection_alias_required",
        "parameter_binding_required",
    }
)


def repair_requirements(details: dict | None) -> dict | None:
    """Return policy only; clients own attempt counts and circuit state."""
    repair_class = (details or {}).get("repair_class")
    if not isinstance(repair_class, str) or repair_class not in REPAIR_DIRECTIVES:
        return None
    return {
        "class": repair_class,
        "max_equivalent_retries": 0 if repair_class == "schema_mapping_required" else 1,
        "next_step": REPAIR_DIRECTIVES[repair_class],
    }
