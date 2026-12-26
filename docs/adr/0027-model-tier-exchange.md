# ADR 0027: The model tier runs through the exchange

- Status: accepted
- Date: 2026-12-24

## Context

The project uses no paid model API key. The RAG judge already records model calls as
Messages-API-shaped requests that Claude Code subagents answer (ADR 0025). The agent layer
uses the same arrangement.

## Decision

- A node builds the request an API call would carry (model, system, one user message, the answer
  schema). Its id is the sha256 of that body. The record format and the answer checks are shared
  with the judge (`sentinel_common/llm_exchange.py`); the investigator stores records in
  `investigator.llm_exchange`.
- With no stored answer, the node inserts the request and calls `interrupt()`. A Claude Code
  session answers pending requests in **rounds**: `make llm-round` writes batch files, one
  subagent per batch answers as the API would, `make llm-submit` checks each answer against its
  schema, and the service resumes the run.
- An answer that fails the check is asked for once more; a second failure fails the run.
- **Prompts are deterministic**: no timestamps, random values or unordered collections, lists are
  sorted, and the quarantine tag is derived from the incident id and a secret. Query errors are
  cut to their stable part before they enter a retry prompt.
- **Roles and models** are configuration: `cheap` (`claude-sonnet-5-6`; triage and SQL) and
  `strong` (`claude-opus-5-6`; analyst and responder).
- **Tokens and cost are estimates**: `ceil(characters / 4)` for the request and the answer, times
  notional list prices ($2 / $10 and $4 / $20 per million tokens, `AGENT_PRICE_*`). Subagents
  report no usage. Every report and metric calls these figures estimated.

## Alternatives considered

- **A paid API key**: not available to the project.
- **A local model**: 7 to 8 billion parameters need about 5 GB and do not fit next to `core` in a
  6 GB VM; a small one would write weak verdicts.
- **A process that launches Claude Code itself**: couples the service to a developer tool and
  hides the pause that a real queue of model calls has.

## Consequences

- The service is asynchronous: how long an investigation takes is set by how often rounds run,
  not by model speed. **No latency or capacity claim is made for the agent tier.**
- A subagent is not the HTTP API: it can answer several requests in one context, and it may not
  follow each one exactly as the API would.
- The requests hold attacker-writable text, so whatever answers them must treat their content as
  data. The defences of ADR 0030 are applied before a request is written.
- A live tier can be added later as another `LLMClient` that calls the official SDK with
  structured output and returns real usage. No code, dependency or key for it exists now.
