"""The investigator against real Postgres and ClickHouse.

Needs `make up PROFILE=core`, `make ch-migrate ch-agent-user` and `make pg-migrate pg-users`.
The investigator code runs as its own Postgres role; rows are removed as the owner.
"""

from __future__ import annotations

import uuid

import pytest
from investigator.clickhouse import QueryError, ReadOnlyClickHouse
from investigator.config import Config, load_environment
from investigator.exchange_pg import PgExchange
from investigator.graph import build_graph, pending_interrupts
from investigator.llm import ExchangeRecord, submit_answer
from investigator.service import open_pool
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from scripts import pg_users
from scripts.ch_migrate import read_env
from scripts.pg_migrate import psql
from tests.investigator import fakes

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def config() -> Config:
    load_environment()
    return Config.from_env()


def service_dsn() -> str:
    return pg_users.role_dsn(read_env(), "investigator_service")


def test_the_migrations_are_applied() -> None:
    applied = psql("SELECT name FROM investigator.schema_migrations;").split()
    assert "001_investigator.sql" in applied


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO raw_logs (host) VALUES ('x')",
        "DROP TABLE raw_logs",
        "SELECT * FROM system.users",
    ],
)
def test_the_read_only_user_refuses_on_its_own(config: Config, sql: str) -> None:
    with pytest.raises(QueryError, match="Code: 497"):
        ReadOnlyClickHouse(config).query(sql)


def test_the_exchange_round_trip(config: Config) -> None:
    owner = open_pool(config.postgres_dsn, size=1)
    pool = open_pool(service_dsn(), size=2)
    exchange = PgExchange(pool)
    key, thread = f"test-{uuid.uuid4().hex}", f"{uuid.uuid4()}:1"
    body = {"output_config": {"format": {"schema": {"type": "object", "required": ["a"]}}}}
    try:
        exchange.insert_pending(
            ExchangeRecord(key, "cheap", thread.split(":")[0], thread, "triage", body)
        )
        assert [r.request_id for r in exchange.thread_records(thread)] == [key]
        ok, _ = submit_answer(exchange, fakes.message(key, {}))
        record = exchange.get(key)
        assert not ok and record and record.open and record.reject_count == 1
        ok, reasons = submit_answer(exchange, fakes.message(key, {"a": 1}))
        record = exchange.get(key)
        assert ok, reasons
        assert record and record.status == "answered" and not record.open
        assert exchange.claim_usage(key) and not exchange.claim_usage(key)
    finally:
        with owner.connection() as conn:
            conn.execute("DELETE FROM investigator.llm_exchange WHERE request_id = %s", (key,))
        owner.close()
        pool.close()


def test_a_paused_run_is_resumed_by_a_new_graph_from_postgres(config: Config) -> None:
    owner = open_pool(config.postgres_dsn, size=1)
    pool = open_pool(service_dsn(), size=2)
    saver_pool = open_pool(service_dsn(), size=2, dicts=True)
    payload = fakes.incident(incident_id=str(uuid.uuid4()))
    thread = f"{payload['incident_id']}:1"
    config_ = {"configurable": {"thread_id": thread}}
    exchange = PgExchange(pool)
    saver = PostgresSaver(saver_pool)  # type: ignore[arg-type]
    saver.setup()
    try:
        first = build_graph(fakes.make_deps(fakes.exchange_llm(exchange)), saver)  # type: ignore[arg-type]
        first.invoke(fakes.initial_state(payload), config_, durability="sync")
        assert [i.value["kind"] for i in pending_interrupts(first, config_)] == ["llm_pending"]

        # As after a restart: new objects, only Postgres carries the run over.
        saver = PostgresSaver(saver_pool)  # type: ignore[arg-type]
        store = fakes.MemoryStore()
        second = build_graph(
            fakes.make_deps(fakes.exchange_llm(exchange), store=store),  # type: ignore[arg-type]
            saver,
        )
        for _ in range(10):
            interrupts = pending_interrupts(second, config_)
            if not interrupts or interrupts[0].value["kind"] == "approval":
                break
            for record in exchange.thread_records(thread):
                if record.open:
                    submit_answer(
                        exchange, fakes.message(record.request_id, fakes.ANSWERS[record.node])
                    )
            second.invoke(Command(resume={i.id: True for i in interrupts}), config_)
        assert [i.value["kind"] for i in pending_interrupts(second, config_)] == ["approval"]
        assert store.reports[payload["incident_id"], 1]["techniques"] == ["T1046"]
    finally:
        saver.delete_thread(thread)
        with owner.connection() as conn:
            conn.execute("DELETE FROM investigator.llm_exchange WHERE thread_id = %s", (thread,))
        saver_pool.close()
        pool.close()
        owner.close()
