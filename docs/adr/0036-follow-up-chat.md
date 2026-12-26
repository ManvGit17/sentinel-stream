# ADR 0036: Follow-up questions

- Status: accepted
- Date: 2026-12-24

## Context

After reading a report an analyst has one more question. The answer should come from the same
knowledge base and event store, under the same guards.

## Decision

- **A small graph of its own** in the investigator, thread `followup:<id>`: retrieve (no model),
  a SQL plan, an answer with citations, finalize. Both model calls use the cheap role, so through
  the exchange a follow-up takes two rounds.
- The question goes into the **user** message only. Queries go through the SQL guard and the
  read-only user; results through the injection defences. It proposes no actions.
- **One follow-up at a time**, apart from the investigations' cap. It is refused when the hour's
  budget is spent; the gateway answers 429 on what the service last reported.
- A citation of evidence that does not exist is asked for once more, then removed and noted.

## Alternatives considered

- **A tool-calling chat loop**: open-ended cost and a much wider injection surface.
- **Answering in the gateway**: it would need model access, the retriever and the guards a second
  time.

## Consequences

- No conversation memory: each question stands alone.
- A follow-up waiting for a model round holds back the ones behind it.
