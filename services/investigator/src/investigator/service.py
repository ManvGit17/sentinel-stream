"""agent-service: consume incidents, admit them, run the graph, resume it (docs/adr/0026, 0028).

Threads: the Kafka consumer (intake), the main loop (scheduler, the two watchers, metrics and
health) and a small pool that runs graphs. Postgres holds everything that must survive a restart;
the Redis queue is rebuilt from it at start.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from typing import Any

import redis
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from qdrant_client import QdrantClient
from rag.config import RagConfig
from rag.embed import RERANKERS, FastEmbedders, FastEmbedReranker
from rag.index import STRUCTURED
from rag.retrieve import Retriever
from sentinel_common.http import health, start_ops_server
from sentinel_common.kafka.consumer import BaseConsumer, Record
from sentinel_common.kafka.producer import JsonProducer, make_producer

from investigator import metrics
from investigator.admission import IncidentRow, Queue, Scheduler, Start, intake
from investigator.assets import load_assets
from investigator.clickhouse import ReadOnlyClickHouse, load_columns
from investigator.config import Config
from investigator.deps import Deps
from investigator.exchange_pg import PgExchange
from investigator.followup import THREAD_PREFIX, build_followup_graph
from investigator.followups import Followups
from investigator.graph import build_graph, pending_interrupts
from investigator.llm import ExchangeLLM, LLMClient, LLMResult, StateRef
from investigator.llm_scripted import ScriptedLLM
from investigator.prompts import PromptProvider
from investigator.report import build_report
from investigator.state import thread_id
from investigator.store import PgStore
from investigator.tracing import Tracer

log = logging.getLogger("investigator")

GROUP_ID = "agent-service"
TOPIC = "incidents.open"
ACTIONS_TOPIC = "actions.requested"
TICK_S = 1.0
WATCH_S = 2.0


def _given(value: Any) -> Callable[[], Any]:
    return lambda: value


def open_pool(dsn: str, *, size: int = 8, dicts: bool = False) -> ConnectionPool:
    """Autocommit connections; PostgresSaver also wants rows as dicts."""
    kwargs: dict[str, Any] = {"autocommit": True}
    if dicts:
        kwargs |= {"row_factory": dict_row, "prepare_threshold": 0}
    pool = ConnectionPool(dsn, min_size=1, max_size=size, kwargs=kwargs, open=True)
    pool.wait(timeout=30)
    return pool


class KafkaActions:
    """Publishes actions.requested and fails if the broker did not take the message."""

    def __init__(self, bootstrap: str) -> None:
        self._producer = JsonProducer(make_producer(bootstrap, "agent-service-executor"))
        self._lock = threading.Lock()

    def publish(self, incident_id: str, message: dict[str, Any]) -> None:
        with self._lock:
            self._producer.send(ACTIONS_TOPIC, incident_id, message)
            remaining = self._producer.flush(30)
            errors = self._producer.take_errors()
        if remaining or errors:
            raise RuntimeError(f"actions.requested not delivered: {errors[:3]}")


class Runner:
    """Runs and resumes graph threads, and keeps the incident's status in step."""

    def __init__(
        self,
        graph: Any,
        store: PgStore,
        queue: Queue,
        exchange: PgExchange,
        tracer: Tracer,
        prompts: PromptProvider,
    ) -> None:
        self.graph = graph
        self.store = store
        self.queue = queue
        self.exchange = exchange
        self.tracer = tracer
        self.prompts = prompts
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="run")
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def busy(self, thread: str) -> bool:
        with self._lock:
            return thread in self._busy

    def submit(self, row: IncidentRow, make_input: Callable[[], Any], degraded: bool) -> None:
        thread = thread_id(row.incident_id, row.revision)
        with self._lock:
            if thread in self._busy:
                return
            self._busy.add(thread)
        self._pool.submit(self._invoke, row, thread, make_input, degraded)

    def config(self, thread: str, callbacks: list[Any]) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": thread},
            "callbacks": callbacks,
            "run_name": "investigation",
        }

    def initial_state(self, row: IncidentRow, degraded: bool) -> dict[str, Any]:
        return {
            "incident": row.payload,
            "revision": row.revision,
            "degraded": degraded,
            "prompts": self.prompts.fetch(),
        }

    def _invoke(
        self, row: IncidentRow, thread: str, make_input: Callable[[], Any], degraded: bool
    ) -> None:
        extra = {"incident_id": row.incident_id}
        try:
            with self.tracer.run(
                thread,
                incident_id=row.incident_id,
                revision=row.revision,
                severity=row.payload["severity"],
                degraded=degraded,
            ) as callbacks:
                config = self.config(thread, callbacks)
                self.graph.invoke(make_input(), config, durability="sync")
            self.settle(row, thread, degraded)
        except Exception as error:
            log.exception("run failed", extra=extra)
            self.store.set_status(
                row.incident_id, row.revision, "failed", f"{type(error).__name__}: {error}"
            )
            metrics.RUNS.labels("failed").inc()
        finally:
            with self._lock:
                self._busy.discard(thread)
            self.tracer.flush()

    def settle(self, row: IncidentRow, thread: str, degraded: bool) -> None:
        """Set the status from where the graph stopped."""
        config = self.config(thread, [])
        interrupts = pending_interrupts(self.graph, config)
        kinds = {i.value.get("kind") for i in interrupts if isinstance(i.value, dict)}
        extra = {"incident_id": row.incident_id}
        if "llm_pending" in kinds:
            self.store.set_status(row.incident_id, row.revision, "waiting_llm")
            log.info("waiting for model answers", extra=extra)
            return
        self._record_trace(row, thread)
        if "approval" in kinds:
            self.store.set_status(row.incident_id, row.revision, "awaiting_approval")
            metrics.RUNS.labels("awaiting_approval").inc()
            log.info("awaiting an analyst's decision", extra=extra)
            return
        if self.graph.get_state(config).next:
            raise RuntimeError("the graph stopped before its end without an interrupt")
        outcome = "degraded" if degraded else "done"
        self.store.set_status(row.incident_id, row.revision, outcome)
        if not degraded:
            self.queue.cache_set(row.fingerprint, f"{row.incident_id}:{row.revision}")
        state = self.graph.get_state(config).values
        for proposal in state.get("gate_results", []):
            if not proposal["allowed"]:
                metrics.GATE_BLOCKS.labels(proposal["action_type"]).inc()
        metrics.RUNS.labels(outcome).inc()
        log.info("finished", extra={**extra, "outcome": outcome})

    def _record_trace(self, row: IncidentRow, thread: str) -> None:
        if trace_id := self.tracer.trace_id(thread):
            self.store.set_trace_id(row.incident_id, row.revision, trace_id)

    # ---- what wakes a paused thread

    def resume_answered(self) -> None:
        """Resume the runs whose model requests are all answered (or finally rejected)."""
        for row in self.store.with_status("waiting_llm"):
            thread = thread_id(row.incident_id, row.revision)
            if self.busy(thread) or any(r.open for r in self.exchange.thread_records(thread)):
                continue
            interrupts = pending_interrupts(self.graph, self.config(thread, []))
            self.store.set_status(row.incident_id, row.revision, "running")
            command: Command[Any] | None = None
            if interrupts:
                command = Command(resume={i.id: True for i in interrupts})
            snapshot = self.graph.get_state(self.config(thread, []))
            degraded = bool(snapshot.values.get("degraded", False))
            self.submit(row, _given(command), degraded)

    def resume_decided(self) -> None:
        for row in self.store.with_status("awaiting_approval"):
            thread = thread_id(row.incident_id, row.revision)
            if self.busy(thread):
                continue
            allowed = {
                str(p["proposal_id"])
                for p in self.store.proposals(row.incident_id, row.revision)
                if p["gate_allowed"]
            }
            decisions = [
                {
                    "proposal_id": str(d["proposal_id"]),
                    "decision": d["decision"],
                    "decided_by": d["analyst"],
                    "decided_at": d["decided_at"]
                    .astimezone(UTC)
                    .isoformat(timespec="milliseconds")
                    .replace("+00:00", "Z"),
                }
                for d in self.store.decisions(row.incident_id)
                if str(d["proposal_id"]) in allowed
            ]
            if not allowed or len(decisions) < len(allowed):
                continue
            interrupts = pending_interrupts(self.graph, self.config(thread, []))
            if not interrupts:
                continue
            resume: Command[Any] = Command(
                resume={i.id: {"decisions": decisions} for i in interrupts}
            )
            self.submit(row, _given(resume), False)

    def recover(self) -> None:
        """After a restart: continue the runs that were in the middle of a step."""
        for row in self.store.with_status("running"):
            thread = thread_id(row.incident_id, row.revision)
            snapshot = self.graph.get_state(self.config(thread, []))
            degraded = bool(snapshot.values.get("degraded", False))
            log.info("recovering a run", extra={"incident_id": row.incident_id})
            if pending_interrupts(self.graph, self.config(thread, [])):
                self.settle(row, thread, degraded)
            elif snapshot.values:
                self.submit(row, _given(None), degraded)
            else:
                self.submit(row, partial(self.initial_state, row, degraded), degraded)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)


class Service:
    def __init__(
        self,
        config: Config,
        runner: Runner,
        store: PgStore,
        queue: Queue,
        followups: Followups | None = None,
        forget: Callable[[str], None] | None = None,
    ) -> None:
        self.followups = followups
        self.forget = forget  # drops a thread's checkpoints, before a second full run
        self.config = config
        self.runner = runner
        self.store = store
        self.queue = queue
        self.scheduler = Scheduler(
            store,
            queue,
            max_active=config.max_active,
            budget_usd_per_hour=config.budget_usd_per_hour,
        )
        self.stop = threading.Event()

    def handle_batch(self, records: list[Record]) -> None:
        for record in records:
            outcome = intake(self.store, self.queue, record.value, datetime.now(UTC))
            if outcome == "revision_ignored":
                metrics.REVISION_IGNORED.inc()
            log.info(
                "incident %s",
                outcome,
                extra={"incident_id": record.value["incident_id"]},
            )

    def requeue(self) -> None:
        """Redis has no persistence here: put every queued incident back."""
        for row in self.store.with_status("queued"):
            self.queue.put(row.incident_id, row.enqueued_at, row.payload["severity"])

    def schedule(self) -> None:
        while not self.stop.is_set():
            start = self.scheduler.next(self.store.active_count(), datetime.now(UTC))
            if start is None:
                return
            self.begin(start)

    def begin(self, start: Start) -> None:
        row = start.row
        now = datetime.now(UTC)
        self.store.log_admission(start)
        metrics.QUEUE_WAIT.observe((now - row.enqueued_at).total_seconds())
        if (
            start.mode == "cached"
            and start.cached_from
            and self.serve_cached(row, start.cached_from)
        ):
            return
        metrics.CACHE_MISSES.inc()
        degraded = start.mode == "degraded"
        self.store.mark_started(row, degraded)
        self.runner.submit(row, partial(self.runner.initial_state, row, degraded), degraded)

    def handle_requeues(self) -> None:
        """A degraded incident an admin asked to be worked in full: queue it like a new one."""
        for request in self.store.pending_requeues():
            incident_id = str(request["incident_id"])
            rows = sorted(self.store.revisions(incident_id), key=lambda r: r.revision)
            latest = rows[-1] if rows else None
            if latest and latest.status == "degraded":
                now = datetime.now(UTC)
                if self.forget:
                    self.forget(thread_id(incident_id, latest.revision))
                self.store.requeue_for_full_run(incident_id, latest.revision, now)
                self.queue.put(incident_id, now, latest.payload["severity"])
                log.info("queued again for a full run", extra={"incident_id": incident_id})
            self.store.mark_requeue_handled(request["id"])

    def budget_exhausted(self, now: datetime) -> bool:
        return self.queue.spent(now) >= self.config.budget_usd_per_hour

    def serve_cached(self, row: IncidentRow, reference: str) -> bool:
        """Point this incident at the full report it repeats. No model call, no proposals."""
        incident_id, _, revision = reference.rpartition(":")
        original = self.store.get_report(incident_id, int(revision))
        if original is None:
            return False
        self.store.mark_started(row, False)
        report = build_report(
            {"incident": row.payload, "revision": row.revision, "degraded": False}
        )
        report |= {
            "verdict": original["verdict"],
            "report_md": f"Same pattern as incident {incident_id}; see its report.",
            "techniques": original["techniques"],
            "cached_from": reference,
        }
        self.store.save_report(report)
        self.store.set_status(row.incident_id, row.revision, "cached")
        metrics.CACHE_HITS.inc()
        metrics.RUNS.labels("cached").inc()
        log.info("served from the verdict cache", extra={"incident_id": row.incident_id})
        return True

    def gauges(self) -> None:
        now = datetime.now(UTC)
        metrics.QUEUE_DEPTH.set(self.queue.depth())
        metrics.ACTIVE.set(self.store.active_count())
        metrics.BUDGET_SPENT.set(self.queue.spent(now))
        metrics.LLM_PENDING.set(len(self.runner.exchange.open_records()))
        self._report_info(self.budget_exhausted(now))

    def _report_info(self, exhausted: bool) -> None:
        self.store.set_service_info(
            self.config.llm_backend,
            exhausted,
            scripted_delay_s=self.config.scripted_delay_s,
            scripted_cost=self.config.scripted_cost,
            scripted_cache=self.config.scripted_cache,
        )

    def run(self, consumer: BaseConsumer, redis_client: Any) -> None:
        thread = threading.Thread(target=consumer.run, name="intake", daemon=True)
        thread.start()
        self._report_info(self.budget_exhausted(datetime.now(UTC)))
        self.requeue()
        self.runner.recover()
        last_watch = 0.0
        while not self.stop.wait(TICK_S):
            try:
                self.store.ping()
                redis_client.ping()
                self.schedule()
                if time.monotonic() - last_watch >= WATCH_S:
                    last_watch = time.monotonic()
                    self.runner.resume_answered()
                    self.runner.resume_decided()
                    self.handle_requeues()
                    if self.followups:
                        self.followups.tick(self.budget_exhausted(datetime.now(UTC)))
                    self.gauges()
                health.ok = thread.is_alive()
            except Exception:
                health.ok = False
                log.exception("service loop failed")
        consumer.stop()
        thread.join(timeout=30)
        self.runner.shutdown()
        if self.followups:
            self.followups.shutdown()


def build_retriever(config: Config) -> Retriever:
    rag_config = RagConfig.from_env()
    reranker = FastEmbedReranker(RERANKERS["minilm"], rag_config)
    return Retriever(
        QdrantClient(url=config.qdrant_url, timeout=60),
        FastEmbedders(rag_config),
        STRUCTURED,
        reranker,
    )


def serve(config: Config) -> None:
    pool = open_pool(config.postgres_dsn)
    saver_pool = open_pool(config.postgres_dsn, dicts=True)
    checkpointer = PostgresSaver(saver_pool)  # type: ignore[arg-type]
    checkpointer.setup()
    store = PgStore(pool)
    exchange = PgExchange(pool)
    redis_client = redis.Redis.from_url(config.redis_url)
    scripted_mode = config.llm_backend == "scripted"
    queue = Queue(
        redis_client,
        verdict_cache=not scripted_mode or config.scripted_cache,
        cache_prefix="scripted:" if scripted_mode else "",
    )
    tracer = Tracer.from_env()

    def on_usage(result: LLMResult[Any], ref: StateRef, body: dict[str, Any], text: str) -> None:
        queue.add_spend(result.cost_usd, datetime.now(UTC))
        metrics.LLM_REQUESTS.labels(result.role, "answered").inc()
        metrics.TOKENS.labels(result.role, "input").inc(result.input_tokens)
        metrics.TOKENS.labels(result.role, "output").inc(result.output_tokens)
        tracer.generation(result, ref, body, text)

    llm: LLMClient
    if config.llm_backend == "scripted":
        log.warning("AGENT_LLM_BACKEND=scripted: answers come from fixed rules, not from a model")
        prices = {"cheap": config.price_cheap, "strong": config.price_strong}
        llm = scripted = ScriptedLLM(
            on_usage=on_usage,
            delay_s=config.scripted_delay_s,
            notional_prices=prices if config.scripted_cost == "notional" else None,
        )
    else:
        scripted = None
        llm = ExchangeLLM(
            exchange,
            {"cheap": config.model_cheap, "strong": config.model_strong},
            {"cheap": config.price_cheap, "strong": config.price_strong},
            on_usage,
        )
    metrics.LLM_BACKEND.labels(config.llm_backend).set(1)
    retriever = build_retriever(config)
    retriever.search("port scan", k=1)  # load the models now, not inside the first run
    deps = Deps(
        llm=llm,
        analytics=ReadOnlyClickHouse(config),
        columns=load_columns(config),
        knowledge=retriever,
        assets=load_assets(config.assets_path),
        quarantine_key=config.quarantine_key,
        store=store,
        publisher=KafkaActions(config.kafka_bootstrap),
    )
    graph = build_graph(deps, checkpointer)
    followup_graph = build_followup_graph(deps, store, checkpointer)
    if scripted:

        def state_of(thread: str) -> dict[str, Any]:
            target = followup_graph if thread.startswith(THREAD_PREFIX) else graph
            return dict(target.get_state({"configurable": {"thread_id": thread}}).values)

        scripted.state_of = state_of
    prompts = PromptProvider(config.prompts_dir, tracer.client)
    runner = Runner(graph, store, queue, exchange, tracer, prompts)
    followups = Followups(followup_graph, store, exchange, prompts)
    service = Service(config, runner, store, queue, followups, checkpointer.delete_thread)
    consumer = BaseConsumer(
        topic=TOPIC,
        group_id=GROUP_ID,
        contract=TOPIC,
        handle_batch=service.handle_batch,
        bootstrap=config.kafka_bootstrap,
        max_wait_s=0.5,
    )
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: service.stop.set())
    if config.metrics_port:
        start_ops_server(config.metrics_port)
    log.info("agent-service started", extra={"max_active": config.max_active})
    try:
        service.run(consumer, redis_client)
    finally:
        tracer.flush()
        saver_pool.close()
        pool.close()
