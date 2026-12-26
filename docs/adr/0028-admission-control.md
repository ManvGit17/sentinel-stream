# ADR 0028: Admission control

- Status: accepted
- Date: 2026-12-24

## Context

Scoring can emit incidents far faster than an agent can investigate them, and each investigation
costs money and model calls. Without a limit, a noisy attack would starve a serious one.

## Decision

- **Queue:** a Redis sorted set with score = arrival time minus a head start for severity
  (critical 3600 s, high 1200 s, medium 300 s, low 0). The lowest score runs first: severity
  matters, and anything that waits long enough wins. Postgres holds the payloads, and the queue is
  rebuilt from it at start.
- **Revisions:** a queued incident is replaced by its later revision and keeps its arrival time. A
  revision of a reported incident runs again only if the severity rose or the techniques changed.
- **Cap:** `AGENT_MAX_ACTIVE` (2) runs that are running or waiting for a model. Runs awaiting a
  person do not count, or a slow decision would stop the queue.
- **Budget:** estimated cost is added to a key per UTC hour as answers are used. A run that would
  start at or over `AGENT_BUDGET_USD_PER_HOUR` is **degraded**: triage only, marked
  `needs_full_run`. A run that started under the budget finishes in full, so an hour can end above
  it; stopping half-way would waste what was spent and leave no verdict.
- **Verdict cache:** fingerprint = sorted labels, sorted techniques, correlation key type,
  severity and the class of the key's value (private, public or hostname); 24 hours. A hit writes a
  report pointing at the full one, with no model call and no proposals. The cache is consulted
  before the budget, since a hit costs nothing. Degraded and cached reports are never cached.

## Alternatives considered

- **First in, first out**: a critical incident would wait behind a flood of low ones.
- **Strict severity order**: low incidents could wait for ever.
- **Stopping runs at the budget**: see above.
- **A fingerprint with the addresses in it**: would rarely repeat, so it would save nothing.

## Consequences

- **The cache can hide a different attack.** Two incidents with the same shape but different
  sources, targets or payloads share one verdict, and the second gets no proposals of its own. The
  analyst has to open the original and judge. Including the entity class narrows this only a
  little.
- A full run is cached when it finishes, which is after the decision on its proposals, so repeats
  that arrive before that are investigated too.
- Nothing yet re-runs the incidents marked `needs_full_run`.
- **Degraded mode ignores severity.** Once the hour's budget is spent, a high-severity incident
  gets triage only, even if a low one had a full run earlier.
- Admission does not preempt: a run that has started keeps its slot.

## Measured

A burst of 50 synthetic incidents in 6 shapes, cap 2, budget $0.23 an hour
(`make burst`, then `make check-burst`, 2026-12-24;
[report](../../eval/agents/burst_report.md)): 4 full runs, 33 degraded, 13 cache hits, never more
than 2 active, every start in score order, estimated spend $0.3349 (so $0.1049 over the budget).
All 17 high and 16 medium incidents were degraded. One full run was a low incident that was alone
in the queue when it started. Two more critical incidents of one shape ran in full because the
first had not been decided on when they started.
