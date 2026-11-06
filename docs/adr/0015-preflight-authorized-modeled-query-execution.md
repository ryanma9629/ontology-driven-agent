# 0015: Execute preflighted Modeled SQL by service authorization

## Status

Accepted

## Decision

The reference Agent executes a validated Modeled SQL query using a short-lived service-issued `preflight_id`. The authorization binds the validated query, parameters, T-Box schema version, calling principal, and row and byte budgets. Execution by ID cannot change those inputs. The service retains the existing raw `query_abox` execution interface for other clients while this path is evaluated.

After successful preflight, the reference Agent reserves an opportunity to execute the authorized query. A backend execution failure may be retried once with the same valid authorization; an invalid or mismatched authorization requires a new preflight. If no final execution succeeds, the Agent may explain partial findings, but the BIRD evaluator records final evidence as incomplete. Reports distinguish authorization rejection from backend execution failure.

## Rationale

Repeating SQL and schema-version arguments after preflight permits drift between validation and execution. A service-held authorization makes the exact validated request authoritative and gives the evaluator an unambiguous execution state without changing the query contract for all clients at once.
