# The Makefile only dispatches; logic lives in scripts/ and eval/ (works from PowerShell and Git Bash).
# PROFILE takes one profile or a comma-separated list: make up PROFILE=core,ops

PROFILE ?= core
export COMPOSE_PROFILES := $(PROFILE)
PY := uv run python

.PHONY: help env up down ps logs topics topics-verify topics-list lint fmt test test-integration \
	footprint config clean data ch-migrate replay replay-hour dlq-demo lag

help:
	@echo "make env | up PROFILE=core[,ops] | down | ps | topics | topics-list | data | ch-migrate | replay ARGS=... | replay-hour | dlq-demo | lag | test-integration | lint | fmt | test | footprint PROFILE=... | config | clean"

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
	uv run mypy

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
		--metrics-port 9101 --summary-out eval/ingest/replay_summary.json $(ARGS)

dlq-demo:
	uv run python -m sentinel_common.tools.dlq_demo

lag:
	$(PY) -m scripts.lag

footprint:
	$(PY) -m eval.footprint.measure --profiles $(PROFILE)

# Deletes the local data volumes (Kafka, Postgres, ClickHouse, Qdrant, Prometheus, Grafana).
clean:
	docker compose --profile "*" down -v
