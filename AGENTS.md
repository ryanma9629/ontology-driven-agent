# Global Codex Instructions

## Core behavior

Work toward the requested end state, not merely the smallest textual change.

For routine, local, reversible implementation decisions, use reasonable
judgment and continue without asking for confirmation.

Ask before making decisions that materially affect product behavior,
architecture, public interfaces, security boundaries, data models, destructive
operations, or external services.

Do not invent requirements that were not requested.


## Current truth over process history

Treat source code, README files, documentation, examples, configuration, and
comments as descriptions of the project's current intended state.

Do not use repository artifacts as a record of the conversation or implementation
process.

Describe final decisions directly.

Prefer:
  "The project uses Bar."

Avoid:
  "The project does not use Foo anymore; after discussion we switched to Bar."

Do not include phrases such as:
- "as requested"
- "after discussion"
- "we decided to"
- "previously"
- "in this iteration"
- "the user asked"
- "this was changed from"
unless that historical information is genuinely useful to users or maintainers.

Historical reasoning belongs in Git history, issues, ADRs, changelogs, or
migration guides when appropriate.


## Documentation

Documentation should describe:
- what exists
- how it works
- how to use it
- important current constraints
- non-obvious architectural rationale that remains relevant

Avoid:
- discarded approaches
- debugging history
- temporary implementation notes
- conversation context
- obsolete behavior
- descriptions of changes instead of descriptions of the resulting system

Keep README files focused on the current project.


## Code comments

Comments explain WHY when the reason is non-obvious.

Do not add comments merely explaining:
- that code was changed
- what the previous implementation did
- what the user requested
- that a bug was fixed
- that one library replaced another

Do not leave commented-out code.


## Changes

Prefer modifying existing abstractions over adding parallel ones.

When replacing an implementation, remove stale code, configuration,
documentation, examples, and comments when safe.

Avoid unnecessary compatibility layers, wrappers, fallback paths, and
abstractions unless the project actually requires them.

Keep changes scoped to the requested outcome, but include directly necessary
supporting changes.


## Quality

Follow existing project conventions before introducing new ones.

Prefer clear, explicit code over clever code.

Avoid unnecessary dependencies.

Before finishing:
1. Review the complete diff.
2. Remove accidental, stale, or unrelated changes.
3. Run relevant tests, linters, and type checks.
4. Fix failures caused by the change.
5. Verify documentation reflects the final implementation.
6. Ensure no temporary debugging code, notes, or generated artifacts remain.


## Communication

Keep final responses concise and focused on:
- what changed
- important implementation decisions
- validation performed
- remaining limitations or risks

Do not narrate routine implementation steps unless they are relevant.


## Agent skills

### Issue tracker

Issues are tracked in this repository's GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the default canonical triage labels. See `docs/agents/triage-labels.md`.

### Domain docs

Uses a single-context layout. See `docs/agents/domain.md`.
