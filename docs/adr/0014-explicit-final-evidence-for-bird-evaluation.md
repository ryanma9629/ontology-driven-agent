# 0014: Score explicit final evidence in BIRD result evaluation

## Status

Accepted

## Decision

BIRD result-equivalence evaluation scores the complete result of an Agent-designated, successfully executed final evidence query against the Gold result. The Agent identifies that execution by its tool call ID when ending the run. Exploratory executions are not substituted for missing final evidence. A value calculated only in the Agent's prose may be reported separately, but does not count toward the primary result-equivalence rate.

## Rationale

Selecting the last successful query can mistake an exploratory subresult for an answer; scoring prose-derived values as result equivalence would change the reproducible SQL-result oracle. An explicit final evidence reference keeps the primary metric auditable while allowing auxiliary assessment of multi-step answers.
