# Demo run

Written by `scripts/demo.py`. Reports and answers in this run came from the
**scripted demo backend (fixed rules, not a model)**, and the alerts behind the incident
are the synthetic scenario s1. It times the pipeline and the console API, not a model.

- Command: `make demo ARGS="--auto-approve --record"`
- Started: 2026-12-26T13:41:29+00:00
- Result: every step succeeded
- Total: 190.3 s (target: under 180 s: not met)
- Other incidents queued at the start: 0
- Incidents waiting for model answers at the start: 0
- Incident: cb7a24a9-392f-5923-b06a-38d42677cdc4
- Proposals approved by the script: 2
- Decisions: block_ip approved by analyst (simulated), open_ticket approved by analyst (simulated)
- actions.requested key: cb7a24a9-392f-5923-b06a-38d42677cdc4

| Step | Seconds | Ended at (s) |
| --- | --- | --- |
| check the stack | 20.1 | 20.1 |
| switch the agent service to the scripted backend | 14.2 | 34.3 |
| correlator raises the scenario's incident | 151.8 | 186.0 |
| investigation reaches approval | 3.2 | 189.2 |
| decision and simulated execution | 1.1 | 190.3 |
