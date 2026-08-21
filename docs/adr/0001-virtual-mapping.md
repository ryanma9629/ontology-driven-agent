# Virtual mapping over a platform-managed store

The ontology maps onto an existing PostgreSQL schema rather than owning its own tables: the T-Box binds to tables and columns, A-Box instances are existing rows, and no data is migrated. This was chosen because the real pain is querying an existing relational store through an ontology without moving the data; the cost is that the mapping must tolerate whatever the existing schema looks like.

## Considered Options

- **Platform-managed store**: ontology-driven-agent owns the schema and tables; instances live in tables it creates. Rejected because it forces data migration and duplicates the existing store.
- **Classical OBDA (RDF/OWL + R2RML/SPARQL)**: Rejected because actions are not a first-class RDF concept and the metamodel here is a custom typed object model, not RDF.
