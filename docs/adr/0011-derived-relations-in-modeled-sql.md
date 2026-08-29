# Derived Relations are constrained query results, not ontology Links

Status: accepted

Modeled SQL keeps canonical Links as the sole Model-to-Model navigation
mechanism. A CTE or subquery may produce a typed Derived Relation with explicit
output labels, and two Derived Relations may use INNER or LEFT equality joins
on compatible output columns. This admits analytical comparisons such as
normalized-email matching without pretending that coincident values establish
an Employee–Customer business Link; Model-to-Model and Model-to-Derived
ad-hoc joins, CROSS joins, raw expressions in `ON`, and inferred identity stay
forbidden.
