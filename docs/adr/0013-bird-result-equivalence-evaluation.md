# Evaluate BIRD through result equivalence

BIRD Mini-Dev financial evaluation compares the normalized rows returned by Oda's final, complete evidence query with the rows returned by the matching pinned BIRD gold SQL, rather than comparing SQL text. This recognizes equivalent query formulations while preserving a reproducible oracle; gold SQL and BIRD evidence remain outside the Agent prompt.

## Consequences

Each case is preflighted and classified before scoring. Unscorable gold queries, out-of-scope ontology questions, ambiguous unordered Top-N queries, and truncated results are reported as coverage exclusions rather than Agent failures. Reports retain phase-specific failures and compact result fingerprints, not full benchmark result sets by default.
