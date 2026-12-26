# ADR 0035: A scripted backend for the demo

- Status: accepted
- Date: 2026-12-24

## Context

Model calls go through the exchange (ADR 0027): an investigation waits until someone answers its
requests, so it cannot finish unattended in a 3-minute demo or an end-to-end test.

## Decision

- `AGENT_LLM_BACKEND=scripted` answers with **fixed rules over the graph state. No model.** The
  default stays `exchange`; only `make demo` and `make e2e` switch, and `make agents-exchange`
  switches back.
- The answers pass the same schemas, SQL guard and action gate. No exchange rows are written, the
  recorded cost is 0, and the recorded model is `scripted-demo`.
- **Labelled everywhere**: every report and follow-up answer says it was scripted, the console
  shows a banner, and the demo record says so.
- **The verdict cache is off**: scripted runs neither read nor write it, so a repeated demo gets a
  fresh run with proposals to approve, and scripted text is never served later in exchange mode.
  The agent-tier load test can turn it on (`AGENT_SCRIPTED_CACHE=on`); its entries then live under
  a `scripted:` prefix that exchange mode never reads (ADR 0038).
- The demo and the end-to-end test decide **every** allowed proposal, because the investigator
  carries out nothing until all of them are decided.
- The service writes its backend to `investigator.service_info`, which `/meta` reports.

## Alternatives considered

- **A paid API key**: ruled out by the project's owner.
- **A small local model**: does not fit in memory next to the stack (ADR 0001).
- **Recorded answers**: the request bodies change with every run's addresses and ids.

## Consequences

- The demo shows the pipeline, the guards and the approval, and **says nothing about the quality of
  any model**. No agent-quality number may come from this mode.
