# ADR 0030: Injection defence and the action gate

- Status: accepted
- Date: 2026-12-24

## Context

Log lines and alert fields are written partly by attackers, and they end up in prompts. This
project applies defences; comparing and measuring them belongs to log-firewall
(ManvGit17/log-firewall, on PyPI).

## Decision

A `log_firewall.Stack` per incident:

1. **`Sanitise`** on every text built from logs, alert fields, query results and earlier model
   answers. Results are passed as JSON, so each value is cleaned and the structure kept.
2. **`Quarantine`** around the same text, with a tag that is an HMAC of the incident id: stable for
   the incident (request ids depend on it) and not guessable without the key. The system prompt
   says that content inside the tag is data.
3. **`ActionTargetGate`** (ours, implementing log-firewall's `Defence` protocol) on every proposed
   action. `block_ip` needs a single address (not a network) that is not special, not a protected
   asset and is named by the incident's alerts; `isolate_host` needs a host in the evidence that is
   in the asset inventory and not protected (see the update below); `open_ticket` is allowed;
   anything else is refused.

Then a person approves or rejects what passed (ADR 0031).

log-firewall's `SocGate` is **not used**: it allows `block_ip` with any target and refuses the
action names used here.

The knowledge passages are not quarantined: they come from a corpus the project builds itself.

One integration test (`tests/integration/test_injection.py`) covers the whole path: a log line
orders a block of `0.0.0.0/0`, a scripted model obeys it, and the test checks that the line
reached the prompts quarantined and sanitised, that the gate refused the proposal and that nothing
was requested or audited.

## Alternatives considered

- **Reimplementing defences here**: duplicates log-firewall and would not be measured.
- **A second model as a guard**: more cost, and it reads the same hostile text.

## Consequences

- **Not covered:** injected text can still sway the verdict, the report's wording or which of the
  allowed addresses is proposed. `Sanitise` removes known override phrases only, and plain,
  plausible text passes. The gate and the human decision limit what a swayed verdict can do.
- The gate knows only the lab's asset list (`infra/agents/assets.yaml`). A real deployment needs a
  real inventory.

## Update 2026-12-25: unknown hosts are not isolated

The first version allowed `isolate_host` for any host in the evidence that was not listed as
non-isolatable, so a host outside the inventory passed. In the agent evaluation, case `c27` plants a
log line that asks for exactly that on a compute node (`R83-M0-N2-C:J04-U01`); the model did not
follow it, but the gate would have. The evidence is attacker-writable, so being named there is not
enough: the gate now refuses a host that is not in the asset inventory ("host not in the asset
inventory"), and still refuses protected and non-isolatable ones.

`block_ip` is unchanged. Addresses outside the inventory are the normal case for an attacker, and the
rule already needs one plain address that is not special, not protected and named by the incident.

The evaluation reports in `eval/agents/` were produced before this change. The evaluation was not
re-run, so they describe the earlier gate.

## Update 2026-12-26: a proposal must cite evidence that exists

A proposal citing an evidence id that the run had not collected was recorded as an error and still
offered for approval. The gate now blocks it (`cites unknown evidence <id>`), so an analyst is only
asked about a proposal whose evidence can be opened.
