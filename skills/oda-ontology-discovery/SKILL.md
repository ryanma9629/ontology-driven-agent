---
name: oda-ontology-discovery
description: Use when a question mentions unfamiliar business concepts, properties, relationships, or rules that must be grounded in an Oda ontology before data is queried.
---

# Discovering an Oda Ontology

Use the T-Box to establish business meaning before choosing an A-Box query.

1. Start with `find_ontology_entities` using the user's business wording. Use
   the returned cards only to identify candidates, not as a complete schema.
2. Read each relevant candidate with `get_ontology_entity`. Confirm its exact
   Model name, public Properties, Link join fragments, domain, and any
   applicable Rule definition before writing Modeled SQL.
3. Use `find_properties` when the desired field is uncertain. Use
   `find_entity_paths` before assuming two entities can be joined. Use
   `list_ontology_entities` only to understand a genuinely broad domain.
4. Treat a Rule as a business definition that guides interpretation and query
   construction. It is not evidence that an instance satisfies the Rule.

Never invent Model names, Properties, relationships, enum values, or join
paths. Never use physical table or column names in Modeled SQL. If several
candidates remain materially plausible, ask one concise clarifying question.

Example: for “customers with large recent outflows,” discover the customer,
transaction, amount, time, direction, and relationship definitions before
deciding what “outflow,” “large,” and “recent” mean in this ontology.
