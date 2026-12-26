# Demo

One command drives the whole pipeline from replayed traffic to a recorded decision. It uses the
**scripted** model backend ([ADR 0035](adr/0035-scripted-demo-backend.md)): the report and the
proposals come from fixed rules, not from a model, and the console says so. The measured time of
the last recorded run, step by step, is in [eval/demo/demo_run.md](../eval/demo/demo_run.md).

## Once

From an empty clone. You need Docker Desktop with about 6 GB for its VM, GNU make and
[uv](https://docs.astral.sh/uv/). The order matters: the scorers do not start until a model is
registered ([ADR 0014](adr/0014-model-loading-and-hot-reload.md)).

```
make env data rag-data ml-dryrun build
make up PROFILE=core,ml
make topics ch-migrate pg-migrate pg-users ch-agent-user ch-gateway-user gateway-users rag-index ml-standin
make up PROFILE=core,ml,app,agents,ui
```

1. Creates `.env`, downloads the datasets (about 390 MB) and the knowledge-base sources, trains the
   small stand-in models on the CPU and builds the images.
2. Starts Kafka, the databases and the model registry.
3. Creates the topics, tables and users, builds the knowledge base (this downloads the retrieval
   models, about 1.2 GB) and registers the stand-in models.
4. Starts the scorers, the correlator, the investigator, the gateway and the console.

If trained models are already registered and promoted, leave out `ml-dryrun` and `ml-standin`.
Later runs need only the last command: `make down` keeps the data.

## Run it

```
make demo                        # you approve in the console
make demo ARGS="--auto-approve"  # the script approves through the gateway
make agents-exchange             # afterwards: back to the exchange backend
```

The browser test (`make e2e`) drives the same run through the console. It needs two more steps once:

```
make console-install
npx --yes pnpm@12.30.1 --dir console exec playwright install chromium
```

## Walkthrough

1. **Start** `make demo`. It checks the containers, switches the investigator to the scripted
   backend, starts a replay of public datasets and scripted attack alerts. It stops at once, with
   the command to run, if both investigator run slots are taken, earlier incidents are still
   awaiting approval, a consumer group has no member, or ClickHouse is not ingesting.
2. **Dashboard** (<http://127.0.0.1:3100>): log in as `analyst`; the password is
   `GATEWAY_ANALYST_PASSWORD` in `.env`. The ticker shows alerts as they are scored, and the banner
   says the answers are scripted. Point out that the alerts of the attack scenario are synthetic.
3. **The incident** appears once the correlator has grouped the alerts. Its severity rises when the
   brute-force stage follows the port scan.
4. **Open it.** The timeline shows the alerts by label and the ATT&CK chips what was matched.
   The scripted attack alerts did not pass through a model and carry no features, so the features
   panel says that no explanation was stored. The agent steps are written when the investigation
   finishes, so they appear after you decide.
5. **The report** cites evidence ids. The proposals show what the action gate allowed and why it
   blocked anything else.
6. **Approve** both proposals. Actions run when all are decided. They are **simulated**: an audit
   row and a message on `actions.requested`, nothing else.
7. **Ask** a follow-up question in the chat, for example "which other addresses did this source
   contact?".

## If it does not get there

- **A consumer group has no member.** The message names the group and what to restart. A service
  or ClickHouse can be healthy and still have left its group.
- **The incident stays `queued`.** Investigations left waiting for model answers from exchange mode
  hold the two run slots. `make agents-status` shows them; answer them (`make llm-round`,
  `make llm-submit`) first.
- **The incident page has no timeline and the query returns no rows.** ClickHouse's Kafka consumers
  have lost their partitions (`Can't get assignment` in its log). Restart it:
  `docker compose restart clickhouse`.
- **`make up` puts the agent service back on the exchange backend.** `make demo` switches it again.
