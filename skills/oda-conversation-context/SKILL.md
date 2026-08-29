---
name: oda-conversation-context
description: Use when a follow-up question refers to prior ontology results with terms such as “these customers,” “that money,” “the above,” or “them.”
---

# Preserving Oda Conversation Context

Resolve a reference against the prior conversation before starting a new
search. Prefer the most recent compatible result, but preserve its scope:

- an entity set or identifier list;
- the filters, time window, and threshold that produced it;
- aggregation or ranking limits; and
- the relevant T-Box definitions and Rule interpretations.

Translate “these customers” or “those transactions” into the exact prior set
or filter, then carry that binding into the next `query_abox` Modeled SQL
statement. Keep a reference to the SQL and its evidence, not merely the prose
answer. When the prior result was truncated, sampled, ambiguous, or from a
different entity type, say so and ask for clarification or rerun a properly
scoped query.

Do not silently widen a prior cohort to the whole A-Box, substitute a related
but different cohort, or carry state into a new user session. A new question
that introduces a new population must establish that population explicitly.

Example: after identifying a manager's customers with large outflows, “where
did the money go?” analyzes transactions for that exact cohort, rather than
all customers' transactions.
