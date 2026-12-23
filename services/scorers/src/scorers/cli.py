"""Entry points: `flow-scorer` and `log-scorer`."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path

import redis
from sentinel_common.http import health, start_ops_server
from sentinel_common.kafka.consumer import BaseConsumer
from sentinel_common.kafka.producer import JsonProducer, make_producer
from sentinel_common.logging import configure_logging

from scorers import flows, logs
from scorers.config import ScorerSettings
from scorers.dedupe import AlertDeduper
from scorers.registry import DirSource, MlflowSource, Source
from scorers.reloader import Member, ModelHolder, NoModelError
from scorers.service import FlowHandler, LogHandler, Publisher

log = logging.getLogger("scorer")


def make_source(settings: ScorerSettings, folders: dict[str, str | None]) -> Source:
    if settings.model_source == "dir":
        missing = [name for name, folder in folders.items() if not folder]
        if missing:
            raise SystemExit(f"MODEL_SOURCE=dir needs a folder for {missing}")
        return DirSource({name: Path(str(folder)) for name, folder in folders.items()})
    return MlflowSource(settings.tracking_uri)


def make_publisher(settings: ScorerSettings, scorer: str) -> Publisher:
    client = redis.Redis.from_url(
        settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5
    )
    producer = JsonProducer(
        make_producer(settings.base.kafka_bootstrap, settings.base.service_name, **{"linger.ms": 5})
    )
    return Publisher(producer, AlertDeduper(client, settings.dedupe_ttl_s, scorer), scorer)


def main_flow(env: Mapping[str, str] | None = None) -> int:
    settings = ScorerSettings.from_env(env)
    configure_logging(settings.base.service_name, settings.base.log_level)
    if settings.base.metrics_port:
        start_ops_server(settings.base.metrics_port)
    health.ok = False  # 503 until the models are loaded and the consumer runs
    clf_key, ae_key = settings.flow_clf_model, settings.flow_ae_model
    source = make_source(
        settings,
        {clf_key: str(settings.flow_clf_dir or ""), ae_key: str(settings.flow_ae_dir or "")},
    )

    def build(members: Mapping[str, Member]) -> flows.FlowModels:
        return flows.load_models(members, clf_key, ae_key, settings.ort_threads)

    holder = ModelHolder(
        [clf_key, ae_key],
        source,
        settings.alias,
        build,
        settings.cache_dir,
        settings.poll_s,
        persist=settings.model_source == "mlflow",
    )
    try:
        holder.start()
    except NoModelError as exc:
        log.error("%s", exc)
        return 1
    if settings.model_source == "mlflow":
        holder.start_polling()
    handler = FlowHandler(holder, make_publisher(settings, "flow"), settings.shap_max_per_batch)
    consumer = BaseConsumer(
        topic="raw.flows",
        group_id="flow-scorer",
        contract="raw.flows",
        handle_batch=handler,
        bootstrap=settings.base.kafka_bootstrap,
    )
    log.info("flow scorer ready", extra={"models": holder.versions})
    consumer.run()
    holder.stop()
    return 0


def main_log(env: Mapping[str, str] | None = None) -> int:
    settings = ScorerSettings.from_env(env)
    configure_logging(settings.base.service_name, settings.base.log_level)
    if settings.base.metrics_port:
        start_ops_server(settings.base.metrics_port)
    health.ok = False
    key = settings.log_clf_model
    source = make_source(settings, {key: str(settings.log_clf_dir or "")})

    def build(members: Mapping[str, Member]) -> logs.LogModel:
        # A new cache with every new model: a cached score belongs to one model version.
        cache = logs.TemplateCache(settings.log_cache_size) if settings.log_cache else None
        return logs.load_model(members, key, settings.log_model_file, settings.ort_threads, cache)

    holder = ModelHolder(
        [key],
        source,
        settings.alias,
        build,
        settings.cache_dir,
        settings.poll_s,
        persist=settings.model_source == "mlflow",
    )
    try:
        holder.start()
    except NoModelError as exc:
        log.error("%s", exc)
        return 1
    if settings.model_source == "mlflow":
        holder.start_polling()
    handler = LogHandler(holder, make_publisher(settings, "log"), settings.log_datasets)
    consumer = BaseConsumer(
        topic="raw.logs",
        group_id="log-scorer",
        contract="raw.logs",
        handle_batch=handler,
        bootstrap=settings.base.kafka_bootstrap,
    )
    log.info("log scorer ready", extra={"models": holder.versions})
    consumer.run()
    holder.stop()
    return 0
