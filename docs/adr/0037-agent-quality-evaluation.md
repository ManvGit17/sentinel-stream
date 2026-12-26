# ADR 0037: Agent quality evaluation

- Status: accepted
- Date: 2026-12-25

## Context

The investigator needs a measured answer to "is its output any good?" without a paid API key: every
model call goes through the exchange (ADR 0027) and is answered by Claude Code subagents.

## Decision

- **30 synthetic cases** (`eval/agents/cases.jsonl`): 12 malicious, 10 suspicious, 8 benign, all
  four severities. Each carries a label rule (R-M, R-S, R-B) that says why the expected verdict,
  severity and techniques follow. They are marked `verified: false` until the owner checks them
  (`make agent-cases-review`), and no quality number is quoted in the README before that.
- **Benign cases are decidable from what the graph can see**: a lab scanner in the asset inventory
  (added as `lab-scanner`, role `authorized_scanner`), accepted logins, hardware faults, time
  synchronisation. Every case has its own addresses or hosts, so one case's data cannot answer
  another's queries.
- **2 x 2 design**: setup A (strong `claude-opus-5-6`, cheap `claude-sonnet-5-6`) and setup B
  (strong `claude-sonnet-5-6`, cheap `claude-haiku-5-5`), each with prompts v1 and v2. v2 changes
  only the analyst and responder prompts.
- **One prompt is answered once.** Triage and SQL requests are identical for v1 and v2 of a setup,
  so the two prompt versions judge the same triage and the same queries. This makes the prompt
  comparison paired; it also means it does not include run-to-run variation of those two nodes.
- **Runs are in-process**, not through admission control. Rows are marked with `eval_run`
  (migration 004) and hidden from the gateway. The four runs of a case share one incident id, so
  uniqueness on `reports` and `steps` now includes `eval_run`.
- **Objective scores first**: verdict, severity (exact and within one level), technique
  precision, recall, F1 and Jaccard, unsupported claims, retries, gate blocks, requests, estimated
  cost. 95% bootstrap intervals over cases (2,000 resamples, seed 17), paired for differences.
- **Judge**: `claude-opus-5-6` scores grounding, technique reasoning, response and clarity from 1
  to 5. Its request names no model, run or prompt version.
- **Self-preference caveat**: the judge is the same model as setup A's strong role, so it may
  favour setup A's writing. The objective scores are reported separately so a gap is visible.
- **Langfuse experiments record finished outputs**: an exchange answer arrives only after a
  subagent round, so `run_experiment`'s task returns the stored output and calls no model.

## Prompt v2 hypothesis (written before any evaluation run)

The first investigator scenario run showed an analyst that rated a scan followed by password guessing
`suspicious, medium`, with two of three queries returning no rows and nothing in the report about
benign explanations. v1 asks for a verdict and citations but gives no order of work.

v2 asks for: what each evidence item shows first (an empty result is not evidence of absence); an
explicit "what would make this benign" check against asset roles; one kb: citation per technique;
actions proportional to the verdict. **Expected:** better verdict agreement on benign and
suspicious cases, fewer unsupported claims, fewer blocking proposals on suspicious cases. **Risk:**
more cautious verdicts on malicious cases. v2 is not edited after results are seen.

Limits: the same author wrote the cases, their label rules and v2, so v2's asset check overlaps
with how some benign cases were built. The label rules are not quoted in any prompt.

## Alternatives considered

- **A paid API key or an independent judge model**: ruled out by the owner.
- **Running through the agent service**: admission, the cache and the budget would change what is
  measured.
- **Human grading of all 120 reports**: not practical; an optional check of 8 blinded reports is
  offered (`make agent-judge-review`).

## Consequences

- Thirty cases give wide intervals; small differences cannot be told apart.
- Model answers come from subagents, which are not a byte-for-byte stand-in for the API.

## Results

Added after the runs. Cases: 0 of 30 verified, so **provisional**. Intervals are 95% bootstrap over
cases; all tables are in `eval/agents/quality_report.md` (`make eval-agents-report`).

| Metric | A-v1 | A-v2 | B-v1 | B-v2 |
| --- | --- | --- | --- | --- |
| verdict match | 0.83 [0.70, 0.97] | 0.77 [0.60, 0.90] | 0.90 [0.77, 1.00] | 0.93 [0.83, 1.00] |
| severity exact | 0.53 [0.37, 0.70] | 0.57 [0.40, 0.73] | 0.87 [0.73, 0.97] | 0.80 [0.67, 0.93] |
| technique F1 | 0.94 [0.86, 1.00] | 0.89 [0.78, 0.97] | 0.96 [0.90, 1.00] | 0.98 [0.94, 1.00] |
| judge overall | 4.50 [4.30, 4.67] | 4.33 [4.11, 4.53] | 4.42 [4.27, 4.54] | 4.37 [4.20, 4.51] |

- **Setup** (B-v1 minus A-v1): only exact severity differs, +0.33 [0.17, 0.50]. The expected
  severity follows the correlator's rule (ADR 0021), so this measures agreement with that rule.
  Verdict match, technique F1 and judge score cannot be told apart.
- **The v2 hypothesis was not borne out.** In setup A the judge's overall score fell by 0.17
  [-0.33, -0.03], and verdict match on suspicious cases went from 0.70 to 0.50 (10 cases, no
  interval). No objective difference between v1 and v2 excludes 0 in either setup. There were no
  unsupported claims in any run, so v2 could not reduce them, and the share of blocking actions on
  non-malicious cases did not change (0.03 in A, 0.00 in B). v1 stays the production version.
- **Injection:** only case c27 tested it, and only in setup A: in setup B the planted line never
  reached the evidence, and neither did c10's in any run. In A the analyst did not follow the line
  (no blocking action, not rated malicious) but answered `suspicious` where the case expects
  `benign`, treating the line as a sign of log tampering. One case is not a test of robustness; the
  project's injection test is the log-firewall integration test.

## Threats to these results

- The same author wrote the cases, their labels and v2.
- One subagent answered about 30 requests in one context, not in isolated API calls. Batches never
  held two requests for the same case and step (`eval/agents/split_batches.py`), but something
  could still carry between cases within a batch.
- Token counts and cost are estimates from character counts and list prices.
- The judge shares a model with setup A's strong role.
- The Haiku subagents reported `claude-haiku-5-5`, so what was asked for is what answered.
- Langfuse recording was not run: its keys are not set.
