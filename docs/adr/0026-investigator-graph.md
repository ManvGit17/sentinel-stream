# ADR 0026: The investigator graph

- Status: accepted
- Date: 2026-12-24

## Context

An incident needs a short investigation: read it, collect evidence from the event store and the
knowledge base, judge it, propose actions, and wait for a person before anything is recorded as
done. A run pauses for model answers (ADR 0027) and for that person, so its state must survive
both a long wait and a restart.

## Decision

A LangGraph state graph in `services/investigator`:

```
START -> triage -> (degraded) ------------------------------------------> finalize
                -> [enricher, investigator, knowledge] -> analyst -> responder -> gate
                   gate -> approval (interrupt) -> executor -> finalize
                   gate -> finalize                  (nothing to approve)
```

- **Triage**, **investigator** (cheap model), **analyst** and **responder** (strong model) call a
  model and must answer in a Pydantic schema.
- **Enricher** and **knowledge** make no model call. Their questions are fixed (prior incidents,
  alert counts, the addresses in the incident's alerts, asset and address class; one knowledge
  search per technique and one for the labels), so a model would only add cost and variation.
- **State** is a typed dictionary. The three parallel branches write different keys or
  append-only lists with a reducer (lists concatenate, the evidence dictionary merges), so the
  order they finish in does not matter.
- **Evidence ids.** Every item has a stable id (`inc:<field>`, `enr:<n>`, `sql:<n>`,
  `kb:<doc_id>`). The analyst must cite them. A technique must appear in a cited knowledge
  passage's technique ids or in the incident itself, and a citation must name an existing id. A
  failing answer is asked for once more; if it still fails, the verdict is kept and the failing
  claims are listed in `unsupported_claims`.
- **Checkpointing** uses `PostgresSaver`, one thread per incident revision
  (`<incident_id>:<revision>`), with synchronous durability. After a restart the service
  continues the runs that were mid-step and resumes the paused ones when their answers arrive.
- The report row is written when the gate runs, so the person deciding can read it, and again
  when the run finishes.
- **No GeoIP and no KEV enrichment.** The lab's addresses are mostly private, so GeoIP would say
  nothing. KEV entries are reachable through the knowledge search; a flow alert names no CVE to
  look up directly.

## Alternatives considered

- **One agent that chooses its own tools in a loop**: the steps here are known, and a fixed graph
  is easier to test, to cost and to resume.
- **An in-memory checkpointer**: a restart would lose every paused investigation.
- **A model in the enricher**: see above.

## Consequences

- A node that paused runs again from its start when resumed. Its prompt must therefore be
  identical the second time, and everything it writes must be keyed (ADR 0027).
- `interrupt()` returns the stored resume values of a node's earlier pauses before it pauses
  again, so the model client loops until the answer is in the store.
- The triage answer's `investigate` flag is recorded but does not route: every incident that is
  not degraded gets the full path.
- A second rejected model answer fails the whole run.
