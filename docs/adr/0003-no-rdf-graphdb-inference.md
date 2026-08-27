# No RDF triple store, GraphDB, SPARQL, or OWL inference

The T-Box stays in git (YAML as source of truth) plus PostgreSQL (pgvector for the served catalog); the A-Box stays in its existing PostgreSQL. We do not introduce an RDF triple store, an LPG graph database, SPARQL, or an OWL/DL reasoner.

## Why

The metamodel is a custom typed object model (Object Type / Property / Link / Action / Rule) with no OWL class constructors, so a DL reasoner has no class expressions to classify. The A-Box already lives in PostgreSQL and must not be materialized into a second store (see ADR-0001). "Inference" is reduced to an explicit, code-level subset: inverse-link navigation (always), transitive closure and subtyping propagation (on demand, via recursive CTE / UNION).

## Revisit when

- Classifying instances from complex definitions (e.g. "who counts as a VIP")
- Interoperability with external OWL/RDF ontologies
- Federating across heterogeneous sources beyond PostgreSQL
- Heavy multi-hop graph traversal that SQL joins cannot sustain
