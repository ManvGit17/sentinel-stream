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
	eval-detection test-ml build ml-standin check-scoring reload-demo bench-scoring \
	correlator-test correlator-it correlator-fmt scenario check-correlation

help:
	@echo "make env | up PROFILE=core[,ops] | down | ps | topics | topics-list | data | ch-migrate | replay ARGS=... | replay-hour | dlq-demo | lag | ml-sync | ml-prepare | ml-dryrun | kaggle-bundle | ml-notebooks-check | ml-import BUNDLE=... | ml-promote MODEL=... VERSION=... | eval-detection | ml-standin | build | check-scoring | reload-demo | bench-scoring | correlator-test | correlator-it | correlator-fmt | scenario ARGS=... | check-correlation ARGS=... | test-ml | test-integration | lint | fmt | test | footprint PROFILE=... | config | clean"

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
	docker compose --profile app build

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
