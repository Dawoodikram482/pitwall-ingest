# 8. Debriefs are stored by the ingest service and written by the agent

> **Update (PW-28):** the compose stack and the n8n workflows moved to the hub,
> [agent-avenger/deploy](https://github.com/Dawoodikram482/agent-avenger/tree/main/deploy), which
> runs them from released images on an always-on VM. The decision stands; only where the stack
> lives changed.


- **Status:** Accepted
- **Date:** 2026-12-24

## Context

PW-19 writes a Markdown debrief of every race, triggered by the n8n workflow that loads the
race (ADR 7), and keeps it as a draft for review: one per race, even when the request comes
twice (a retried webhook, a request by hand during a tick). The text comes from the
strategist in `pitwall-agent`, which answers questions with the MCP data tools and checks its
numbers. Writing one takes minutes and can fail (free-tier model limits).

Three places could keep the debriefs: the agent, n8n, or the ingest service.

## Decision

- **The ingest service keeps them**, in a `debriefs` table (migration 0004) with the state
  `writing`, `draft` or `failed`, the Markdown, the grounding result and how it was written.
  It already owns the schema, the migrations and the writer login; the agent stays stateless
  and only ever reads the data, through the read-only login of the MCP server.
- **One per race is decided by a claim.** `POST /debriefs` inserts or locks the race's row in
  one transaction and answers `go` true only when there is nothing yet, the last attempt
  failed, a claim was abandoned (still `writing` after 30 minutes), or `force` is given. A
  draft is never overwritten by a late failure.
- **The agent writes, n8n carries.** The agent's `race.debrief` skill (pitwall-agent 0.6.0)
  takes the race and returns the Markdown and the check per section through the agent-core
  contract (`POST /v1/run`). The n8n workflow claims, calls the agent, stores the draft or the
  failure, and sends the ready or failure message. n8n still holds no state.
- **The webhook answers at once**, so the post-session loads workflow never waits minutes for
  the writing.
- **The agent and the MCP server join the compose stack**, built from their clones next to
  this repo, so `docker compose up` is the whole Pit Wall on one laptop.

## Consequences

- The debriefs live next to the data they describe, and the review step (PW-20) and the
  publishing (PW-21) only need this service's API.
- The agent can be called by anything that speaks the contract; it does not know about the
  debriefs table.
- A failed debrief needs a new request (by hand or by the next workflow run); nothing retries
  it on a timer. The failure alert says how.
- The compose stack now needs the sibling clones; CI checks the stack with empty stand-in
  folders, and the agent's model keys stay in its own `.env`.
