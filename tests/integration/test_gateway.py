"""The gateway against real Postgres, Redis and the investigator's tables.

Needs `make up PROFILE=core`, `make pg-migrate pg-users` and the gateway secrets in .env
(`make env`). It seeds users of its own and removes every row it wrote. The gateway and the
investigator code run as their own Postgres roles; rows are set up and removed as the owner.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
import redis.asyncio
from fastapi.testclient import TestClient
from gateway.app import Deps, create_app
from gateway.config import Config as GatewayConfig
from gateway.config import load_environment
from gateway.db import PgStore as GatewayStore
from gateway.stream import Broadcaster
from gateway.users import hash_password
from investigator.admission import IncidentRow
from investigator.config import Config
from investigator.exchange_pg import PgExchange
from investigator.graph import build_graph, pending_interrupts
from investigator.llm_scripted import ScriptedLLM
from investigator.service import Runner, open_pool
from investigator.store import PgStore
from langgraph.checkpoint.memory import InMemorySaver
from psycopg_pool import AsyncConnectionPool

from scripts import pg_users
from scripts.ch_migrate import read_env
from tests.investigator import fakes

pytestmark = pytest.mark.integration
PASSWORD = "integration-only-password"  # noqa: S105
HEADERS = {"X-Sentinel-Request": "1"}
BACKEND = (
    {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}
)  # psycopg's async mode cannot use the Windows proactor loop


class Env:
    def __init__(self) -> None:
        load_environment()
        self.gateway = GatewayConfig.from_env()
        self.pool = open_pool(Config.from_env().postgres_dsn, size=2)
        self.store = PgStore(self.pool)
        self.investigator_pool = open_pool(
            pg_users.role_dsn(read_env(), "investigator_service"), size=2
        )
        self.user = f"it-{uuid.uuid4().hex[:8]}"
        self.incidents: list[str] = []
        with self.pool.connection() as conn:
            conn.execute(
                "INSERT INTO gateway.users (username, password_hash, role) "
                "VALUES (%s, %s, 'analyst')",
                (self.user, hash_password(PASSWORD)),
            )

    def incident(self, status: str = "awaiting_approval", revision: int = 1) -> dict[str, Any]:
        payload = fakes.incident(incident_id=str(uuid.uuid4()), revision=revision)
        self.incidents.append(payload["incident_id"])
        self.add_revision(payload, revision, status)
        return payload

    def add_revision(self, payload: dict[str, Any], revision: int, status: str) -> None:
        row = IncidentRow(
            payload["incident_id"], revision, "queued", payload, "it", datetime.now(UTC)
        )
        self.store.insert_queued(row)
        self.store.set_status(row.incident_id, revision, status)

    def proposal(self, incident: str, *, allowed: bool = True) -> str:
        pid = str(uuid.uuid4())
        self.store.save_proposals(
            incident,
            1,
            [
                {
                    "proposal_id": pid,
                    "action_type": "open_ticket",
                    "target": incident,
                    "rationale": "test",
                    "evidence_id": "inc:severity",
                    "allowed": allowed,
                    "reason": "" if allowed else "blocked in a test",
                }
            ],
        )
        return pid

    def app(self) -> TestClient:
        pool = AsyncConnectionPool(
            pg_users.role_dsn(read_env(), "gateway_service"), min_size=1, max_size=2,
            kwargs={"autocommit": True}, open=False,
        )  # fmt: skip
        client = redis.asyncio.Redis.from_url(self.gateway.redis_url)

        async def open_() -> None:
            await pool.open(wait=True, timeout=30)

        async def close() -> None:
            await pool.close()
            await client.aclose()

        deps = Deps(
            store=GatewayStore(pool),
            redis=client,
            alerts=None,  # type: ignore[arg-type]
            broadcaster=Broadcaster(),
            jwt_secret=self.gateway.jwt_secret,
            open=open_,
            close=close,
        )
        return TestClient(create_app(deps), backend_options=BACKEND)

    def close(self) -> None:
        with self.pool.connection() as conn:
            for table in (
                "action_audit",
                "decisions",
                "proposals",
                "reports",
                "steps",
                "incidents",
            ):
                conn.execute(
                    f"DELETE FROM investigator.{table} WHERE incident_id = ANY(%s::uuid[])",  # noqa: S608
                    (self.incidents,),
                )
            conn.execute("DELETE FROM gateway.users WHERE username = %s", (self.user,))
        self.investigator_pool.close()
        self.pool.close()


@pytest.fixture
def env() -> Iterator[Env]:
    value = Env()
    try:
        yield value
    finally:
        value.close()


def login(client: TestClient, env: Env) -> None:
    response = client.post(
        "/auth/login", json={"username": env.user, "password": PASSWORD}, headers=HEADERS
    )
    assert response.status_code == 200, response.text


def decide(client: TestClient, incident: str, proposal: str) -> int:
    return client.post(
        f"/incidents/{incident}/decision",
        json={"proposal_id": proposal, "decision": "approved"},
        headers=HEADERS,
    ).status_code


def test_login_against_real_postgres_and_redis(env: Env) -> None:
    with env.app() as client:
        assert client.get("/me").status_code == 401
        login(client, env)
        assert client.get("/me").json() == {"username": env.user, "role": "analyst"}
        assert client.post("/auth/logout", headers=HEADERS).status_code == 204
        assert client.get("/me").status_code == 401


CASES = ["unknown", "blocked", "decided", "older revision", "not awaiting"]


def case(env: Env, name: str) -> tuple[str, str]:
    """An incident and a proposal that must be refused for the named reason."""
    incident = env.incident("done" if name == "not awaiting" else "awaiting_approval")
    iid = incident["incident_id"]
    proposal = env.proposal(iid, allowed=name != "blocked")
    if name == "unknown":
        proposal = str(uuid.uuid4())
    if name == "older revision":
        env.add_revision(incident | {"revision": 2}, 2, "queued")
    if name == "decided":
        env.store.add_decision(iid, proposal, "approved", "first")
    return iid, proposal


@pytest.mark.parametrize("name", CASES)
def test_the_gateway_and_the_store_refuse_the_same_decisions(env: Env, name: str) -> None:
    incident, proposal = case(env, name)
    with env.app() as client:
        login(client, env)
        assert decide(client, incident, proposal) == 409
    with pytest.raises(ValueError):
        env.store.add_decision(incident, proposal, "approved", "cli")


def test_a_decision_from_the_gateway_is_executed_by_the_investigator(env: Env) -> None:
    payload = fakes.incident(incident_id=str(uuid.uuid4()), revision=1)
    iid = payload["incident_id"]
    env.incidents.append(iid)
    env.add_revision(payload, 1, "running")
    llm = ScriptedLLM()
    deps = fakes.make_deps(llm)
    investigator = PgStore(env.investigator_pool)
    deps.store = investigator
    graph = build_graph(deps, InMemorySaver())
    llm.state_of = lambda thread: graph.get_state({"configurable": {"thread_id": thread}}).values
    config = {"configurable": {"thread_id": f"{iid}:1"}}
    graph.invoke(fakes.initial_state(payload), config)
    investigator.set_status(iid, 1, "awaiting_approval")
    proposals = [p["proposal_id"] for p in investigator.proposals(iid, 1) if p["gate_allowed"]]

    with env.app() as client:
        login(client, env)
        assert [decide(client, iid, str(p)) for p in proposals] == [200] * len(proposals)

    runner = Runner(
        graph, investigator, None, PgExchange(env.investigator_pool), _NoTrace(), None  # type: ignore[arg-type]
    )  # fmt: skip
    runner.queue = _NoCache()  # type: ignore[assignment]
    runner.resume_decided()
    runner.shutdown()
    assert not pending_interrupts(graph, config)
    audit = env.pool.connection
    with audit() as conn:
        rows = conn.execute(
            "SELECT decided_by, simulated FROM investigator.action_audit WHERE incident_id = %s",
            (iid,),
        ).fetchall()
    assert rows == [(env.user, True)] * len(proposals)
    assert len(deps.publisher.messages) == len(proposals)  # type: ignore[attr-defined]


class _NoTrace:
    def run(self, *args: Any, **kwargs: Any) -> Any:
        from contextlib import nullcontext

        return nullcontext([])

    def trace_id(self, thread: str) -> None:
        return None

    def flush(self) -> None:
        return None


class _NoCache:
    def cache_set(self, key: str, value: str) -> None:
        return None


def test_evaluation_rows_are_not_shown(env: Env) -> None:
    incident = env.incident("done")
    iid = incident["incident_id"]
    marked = PgStore(env.investigator_pool, eval_run="it-eval")
    marked.save_report(
        {
            "incident_id": iid,
            "revision": 1,
            "verdict": {"verdict": "malicious"},
            "report_md": "written by an evaluation run",
            "techniques": ["T1046"],
            "citations": [],
            "unsupported_claims": [],
            "models": {},
            "estimated_tokens": 1,
            "estimated_cost_usd": 0,
            "degraded": False,
            "cached_from": None,
            "langfuse_trace_id": None,
            "prompt_versions": {},
        }
    )
    with env.app() as client:
        login(client, env)
        detail = client.get(f"/incidents/{iid}").json()
    assert detail["report"] is None and detail["proposals"] == []
