# The Makefile only dispatches; logic lives in scripts/ and eval/ (works from PowerShell and Git Bash).
# PROFILE takes one profile or a comma-separated list: make up PROFILE=core,ops

PROFILE ?= core
export COMPOSE_PROFILES := $(PROFILE)
PY := uv run python
SUMMARY ?= eval/ingest/replay_summary.json
BUNDLES ?= ml/artifacts/_dryrun

.PHONY: help env up down ps logs topics topics-verify topics-list lint fmt test test-integration \
	footprint config clean data ch-migrate replay replay-hour dlq-demo lag \
	ml-sync ml-prepare ml-dryrun ml-notebooks-check kaggle-bundle ml-import ml-promote \
	eval-detection test-ml build ml-standin check-scoring reload-demo bench-scoring scorer-memory \
	correlator-test correlator-it correlator-fmt scenario check-correlation correlator-memory \
	rag-data rag-index rag-search rag-gold-review eval-rag eval-rag-judge test-rag-eval \
	pg-migrate pg-users ch-agent-user agent-prompts-push llm-round llm-submit llm-loop decide agents-status \
	burst check-burst check-agent-scenario check-trace \
	ch-gateway-user gateway-users gateway-dev console-install console-dev console-lint console-build \
	agents-exchange demo e2e \
	agent-cases-review eval-agents eval-agents-judge eval-agents-report agent-judge-review \
	agent-load agents-reset load eval-readme-check \
	k8s-tools k8s-up k8s-bridge k8s-images k8s-install k8s-status k8s-test k8s-scale-demo k8s-down helm-lint

help:
	@echo "make env | up PROFILE=core[,ops] | down | ps | topics | topics-list | data | ch-migrate | replay ARGS=... | replay-hour | dlq-demo | lag | ml-sync | ml-prepare | ml-dryrun | kaggle-bundle | ml-notebooks-check | ml-import BUNDLE=... | ml-promote MODEL=... VERSION=... | eval-detection | ml-standin | build | check-scoring | reload-demo | bench-scoring | scorer-memory | correlator-test | correlator-it | correlator-fmt | scenario ARGS=... | check-correlation ARGS=... | correlator-memory ARGS=... | rag-data | rag-index | rag-search Q=... | rag-gold-review ARGS=... | eval-rag | eval-rag-judge | test-rag-eval | pg-migrate | pg-users | ch-agent-user | agent-prompts-push | llm-round | llm-submit FILE=... | llm-loop | decide ARGS=... | agents-status | burst | check-burst | check-agent-scenario ARGS=... | check-trace ARGS=... | ch-gateway-user | gateway-users | gateway-dev | console-install | console-dev | console-lint | console-build | demo ARGS=... | e2e | agents-exchange | agent-cases-review ARGS=... | eval-agents ARGS=... | eval-agents-judge | eval-agents-report | agent-judge-review ARGS=... | agent-load ARGS=... | agents-reset | load ARGS=... | eval-readme-check | k8s-tools | k8s-up | k8s-bridge | k8s-images | k8s-install | k8s-status | k8s-test | k8s-scale-demo | k8s-down | helm-lint | test-ml | test-integration | lint | fmt | test | footprint PROFILE=... | config | clean"

env:
	$(PY) -m scripts.make_env

up: env
	docker compose up -d --wait --wait-timeout 240

down:
	docker compose --profile "*" down

ps:
	docker compose --profile "*" ps

logs:
	docker compose logs --tail 100

topics:
	$(PY) -m scripts.topics create

topics-verify:
	$(PY) -m scripts.topics verify

topics-list:
	$(PY) -m scripts.topics list

config:
	docker compose --profile "*" config --quiet

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run --group ml mypy

fmt:
	uv run ruff format .
	uv run ruff check --fix .

test:
	uv run pytest

test-integration:
	uv run pytest -m integration

# Downloads about 390 MB into data/raw/. -I: the script reads downloaded files.
data:
	uv run python -I scripts/fetch_data.py

ch-migrate:
	$(PY) -m scripts.ch_migrate

replay:
	uv run replayer $(ARGS)

# One hour of each dataset. Tuesday 12:00-13:00 UTC includes the FTP-Patator attack; the BGL hour
# (32,805 lines, both classes) and the OpenSSH hour are separate windows on the same replay clock.
# Speed 30 replays it in about 2 minutes, under the eps cap (see the dry run in eval/ingest/).
replay-hour:
	uv run replayer --flows data/raw/cicids2017/tuesday.csv --bgl data/raw/loghub/bgl/BGL.log \
		--ssh data/raw/loghub/ssh/SSH.log --flow-start 2017-07-04T12:00:00Z \
		--log-start 2005-06-14T00:00:00Z --ssh-start 2017-12-10T09:00:00Z \
		--duration 1h --speed 30 --eps-cap 2000 --jitter 0.05 --max-delay 30s --seed 7 \
		--metrics-port 9101 --summary-out $(SUMMARY) $(ARGS)

dlq-demo:
	uv run python -m sentinel_common.tools.dlq_demo

lag:
	$(PY) -m scripts.lag

footprint:
	$(PY) -m eval.footprint.measure --profiles $(PROFILE)

# Deletes the local data volumes (Kafka, Postgres, ClickHouse, Qdrant, Prometheus, Grafana, MLflow).
clean:
	docker compose --profile "*" down -v

# ---- models (docs/kaggle.md)
ML := uv run --group ml python -m

ml-sync:
	uv sync --group ml

# DRY_RUN=1 writes a small sample to data/processed/_dryrun instead.
ml-prepare:
	$(ML) sentinel_ml.flows.prepare
	$(ML) sentinel_ml.logs.prepare

ml-dryrun: export DRY_RUN := 1
ml-dryrun: export OUT_DIR := ml/artifacts/_dryrun
ml-dryrun: ml-prepare
	$(ML) sentinel_ml.flows.train
	$(ML) sentinel_ml.logs.train

kaggle-bundle:
	$(ML) sentinel_ml.kaggle.package

ml-notebooks-check:
	$(ML) scripts.notebooks_check

ml-import:
	$(ML) sentinel_ml.registry import $(BUNDLE)

ml-promote:
	$(ML) sentinel_ml.registry promote $(MODEL) $(VERSION)

eval-detection:
	$(ML) eval.detection.evaluate

test-ml:
	uv run --group ml pytest -m ml

# ---- scoring services (docs/architecture.md)
build:
	docker compose --profile app --profile agents --profile ui build

# Registers and promotes the dry-run bundles as stand-in models (needs PROFILE=ml up).
ml-standin:
	$(ML) sentinel_ml.registry import ml/artifacts/_dryrun/flow-clf --promote
	$(ML) sentinel_ml.registry import ml/artifacts/_dryrun/flow-ae --promote
	$(ML) sentinel_ml.registry import ml/artifacts/_dryrun/log-clf --promote

check-scoring:
	$(PY) -m eval.scoring.check_scoring --run-summary eval/scoring/replay_summary.json

reload-demo:
	$(ML) scripts.reload_demo

bench-scoring:
	$(PY) -m eval.scoring.bench --bundles $(BUNDLES)

scorer-memory: ml-sync
	$(ML) eval.scoring.model_memory build
	$(PY) -m eval.scoring.model_memory measure

# ---- correlator (Java, Gradle)
correlator-test:
	$(PY) -m scripts.gradle spotlessCheck test

correlator-it:
	$(PY) -m scripts.gradle integrationTest

correlator-fmt:
	$(PY) -m scripts.gradle spotlessApply

scenario:
	$(PY) -m eval.correlation.scenario $(ARGS)

check-correlation:
	$(PY) -m eval.correlation.check_correlation $(ARGS)

# Needs core,ml,app with agents and ui down; about 25 minutes (eval/correlation/memory.md).
correlator-memory:
	$(PY) -m eval.correlation.memory $(ARGS)

# ---- knowledge base (RAG)
rag-data:
	uv run python -I scripts/fetch_data.py --only rag

rag-index:
	$(PY) -m rag.cli index $(ARGS)

rag-search:
	$(PY) -m rag.cli search "$(Q)" $(ARGS)

rag-gold-review:
	$(PY) -m eval.rag.review_gold $(ARGS)

eval-rag:
	$(PY) -m eval.rag.run_eval $(ARGS)

eval-rag-judge:
	uv run --group rag-eval python -m eval.rag.judge_ragas $(ARGS)

test-rag-eval:
	uv run --group rag-eval pytest -m rag_eval

# ---- investigator (agent layer)
pg-migrate:
	$(PY) -m scripts.pg_migrate

pg-users:
	$(PY) -m scripts.pg_users

ch-agent-user:
	$(PY) -m scripts.ch_agent_user

agent-prompts-push:
	$(PY) -m investigator.cli push-prompts

llm-round:
	$(PY) -m investigator.cli llm-batches $(ARGS)

llm-submit:
	$(PY) -m investigator.cli llm-submit $(FILE)

llm-loop:
	$(PY) -m investigator.cli status

decide:
	$(PY) -m investigator.cli decide $(ARGS)

agents-status:
	$(PY) -m investigator.cli status

burst:
	$(PY) -m eval.agents.burst $(ARGS)

check-burst:
	$(PY) -m eval.agents.check_burst $(ARGS)

check-agent-scenario:
	$(PY) -m eval.agents.check_scenario $(ARGS)

check-trace:
	$(PY) -m eval.agents.check_trace $(ARGS)

# ---- gateway and console
PNPM := npx --yes pnpm@12.30.1 --dir console

ch-gateway-user:
	$(PY) -m scripts.ch_agent_user --user gateway

gateway-users:
	$(PY) -m gateway.cli gateway-users

gateway-dev:
	$(PY) -m gateway.cli gateway --reload

console-install:
	$(PNPM) install --frozen-lockfile

console-dev:
	$(PNPM) dev

console-lint:
	$(PNPM) run check

console-build:
	$(PNPM) build

agents-exchange:
	$(PY) -m scripts.demo --restore-exchange

demo:
	$(PY) -m scripts.demo $(ARGS)

e2e:
	$(PY) -m scripts.e2e $(ARGS)

agent-cases-review:
	$(PY) -m eval.agents.review_cases $(ARGS)

eval-agents:
	$(PY) -m eval.agents.run_quality $(ARGS)

eval-agents-judge:
	$(PY) -m eval.agents.judge $(ARGS)

eval-agents-report:
	$(PY) -m eval.agents.quality_report $(ARGS)

agent-judge-review:
	$(PY) -m eval.agents.review_judge $(ARGS)

agent-load:
	$(PY) -m eval.agents.run_agent_load $(ARGS)

# Close every unfinished investigation as failed (nothing is deleted); run with agents up.
agents-reset:
	$(PY) -m eval.agents.run_agent_load --reset-only

load:
	$(PY) -m eval.load.run_load $(ARGS)

eval-readme-check:
	$(PY) -m eval.readme_check $(ARGS)

# ---- Kubernetes (kind, KEDA; docs/adr/0042). Needs `make up PROFILE=core,ml,ops`.
# -I: the script reads downloaded files.
k8s-tools:
	uv run python -I scripts/k8s_tools.py

k8s-up:
	$(PY) -m scripts.k8s up

k8s-bridge:
	$(PY) -m scripts.k8s bridge

k8s-images:
	$(PY) -m scripts.k8s load-images

k8s-install:
	$(PY) -m scripts.k8s install

k8s-status:
	$(PY) -m scripts.k8s status

k8s-test:
	$(PY) -m scripts.k8s test

k8s-scale-demo:
	$(PY) -m eval.k8s.scale_demo $(ARGS)

k8s-down:
	$(PY) -m scripts.k8s down

helm-lint:
	$(PY) -m scripts.k8s lint
