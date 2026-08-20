# ADR-0009: Sessions and user memory live outside the service boundary

- Status: accepted
- Date: 2026-08-20
- Supersedes: the earlier "session & memory" idea (direction A)

## Context

The product is an agent-agnostic ontology service (ADR-0008): any agent
consumes the tool contract over REST/MCP. We considered adding session
persistence, conversation history, and cross-session user memory to the
service ("direction A").

The question that settled it: **whose memory is it?** Conversation
history, session resumption, and user preferences serve one user's
dialogue experience — that is the agent's job. Agents have their own
memory systems (native context, user-profile layers) and decide what to
retain and what to send. A service-side store would duplicate that,
conflict with it, and couple the service to one conversational flow —
exactly what ADR-0008 excludes.

What the service already keeps is not user memory but **semantic-quality
memory**: recall feedback (→ alias suggestions), question outcomes (→
read-action / view suggestions), eval golden sets, and snapshot versions.
All of it serves a better T-Box and better recall, not a specific user.

## Decision

- **Sessions, conversation history, and user memory are NOT service
  capabilities.** The REST/MCP transports stay stateless per call;
  agents manage their own context.
- The reference demo agent's in-process `Conversation` is part of the
  reference agent, not a service feature.
- The service keeps and grows its semantic-quality memory: feedback
  loops (aliases, read-action suggestions) and failure-mode reporting
  (F2). No `X-Session-Id`, no user profiles, no session tables.

## Consequences

- Any agent gets stateless, composable tool calls; multi-turn context
  is the agent's concern (its native memory or an agent-side session
  layer).
- Service complexity stays bounded: no session TTL/GC, no cross-session
  state, no per-user data to secure.
- "Memory" work in the product funnel is redirected to recall/feedback
  quality (e.g. feedback-driven recall reranking) rather than dialogue
  state.
