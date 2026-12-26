"""The HTTP API (docs/adr/0032). The gateway records decisions; it executes nothing."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import version
from typing import Annotated, Any, Protocol, cast

import redis.asyncio
from clickhouse_connect.driver.exceptions import ClickHouseError
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from psycopg_pool import AsyncConnectionPool

from gateway import metrics, schemas
from gateway.auth import (
    CSRF_HEADER,
    LoginLimiter,
    Session,
    Sessions,
    admin_only,
    any_user,
    current,
)
from gateway.ch import Alerts, ClickHouseAlerts
from gateway.config import Config, load_environment
from gateway.db import IncidentFilter, NotFound, PgStore, Refused, Row, Store
from gateway.stream import Broadcaster, Live
from gateway.users import Busy, HashSlots, authenticate

log = logging.getLogger("gateway")

SESSION_CHECK_S = 10.0
User = Annotated[Session, Depends(any_user)]
Admin = Annotated[Session, Depends(admin_only)]


class Source(Protocol):
    async def start(self) -> None: ...
    def alive(self) -> bool: ...
    async def stop(self) -> None: ...


@dataclass
class Deps:
    store: Store
    redis: Any  # redis.asyncio.Redis
    alerts: Alerts
    broadcaster: Broadcaster
    jwt_secret: str
    cookie_secure: bool = False
    docs: bool = False  # /docs and /openapi.json (GATEWAY_DOCS)
    langfuse_host: str = ""
    langfuse_project_id: str = ""
    live: Source | None = None
    open: Callable[[], Awaitable[None]] | None = None
    close: Callable[[], Awaitable[None]] | None = None


def encode_cursor(last_seen: datetime, incident_id: str) -> str:
    return base64.urlsafe_b64encode(f"{last_seen.isoformat()}|{incident_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        seen, _, incident_id = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
        return datetime.fromisoformat(seen), str(uuid.UUID(incident_id))
    except (ValueError, binascii.Error) as error:
        raise HTTPException(422, "not a cursor of this API") from error


def summary(row: Row) -> schemas.IncidentSummary:
    payload = row["payload"]
    verdict = row.get("verdict")
    return schemas.IncidentSummary(
        incident_id=str(row["incident_id"]),
        revision=row["revision"],
        status=row["status"],
        severity=payload["severity"],
        key_type=payload["correlation_key"]["type"],
        key_value=payload["correlation_key"]["value"],
        first_seen=payload["first_seen"],
        last_seen=payload["last_seen"],
        alert_count=payload["alert_count"],
        verdict=verdict["verdict"] if verdict else None,
        techniques=row.get("report_techniques") or payload.get("techniques", []),
        degraded=row["degraded"],
        needs_full_run=row["needs_full_run"],
        cached_from=row.get("cached_from"),
    )


def report_model(row: Row) -> schemas.Report:
    verdict = row["verdict"] or {}
    return schemas.Report(
        revision=row["revision"],
        verdict=verdict.get("verdict"),
        confidence=verdict.get("confidence"),
        severity=verdict.get("severity"),
        report_md=row["report_md"],
        techniques=row["techniques"],
        citations=row["citations"],
        unsupported_claims=row["unsupported_claims"],
        models=row["models"],
        estimated_tokens=row["estimated_tokens"],
        estimated_cost_usd=float(row["estimated_cost_usd"]),
        degraded=row["degraded"],
        cached_from=row["cached_from"],
        prompt_versions=row["prompt_versions"],
        created_at=row["created_at"],
    )


def followup_model(row: Row) -> schemas.Followup:
    return schemas.Followup(**{**row, "id": str(row["id"])})


def _with_id(row: Row) -> dict[str, Any]:
    return {**row, "proposal_id": str(row["proposal_id"])}


router = APIRouter()


@router.post("/auth/login", response_model=schemas.Me)
async def login(body: schemas.LoginRequest, request: Request, response: Response) -> schemas.Me:
    state = request.app.state
    address = request.client.host if request.client else "unknown"
    limiter: LoginLimiter = state.limiter
    if wait := await limiter.attempt(body.username, address):
        metrics.LOGINS.labels("blocked").inc()
        raise HTTPException(429, "too many failed logins", headers={"Retry-After": str(wait)})
    try:
        user = await authenticate(state.deps.store, body.username, body.password, state.hashing)
    except Busy:
        await limiter.succeeded(body.username, address)  # no password was checked
        metrics.LOGINS.labels("busy").inc()
        busy = "too many logins at once; try again"
        raise HTTPException(429, busy, headers={"Retry-After": "1"}) from None
    if user is None:
        metrics.LOGINS.labels("failed").inc()
        raise HTTPException(401, "wrong username or password")
    await limiter.succeeded(body.username, address)
    state.sessions.set_cookie(response, user.username, user.role)
    metrics.LOGINS.labels("ok").inc()
    return schemas.Me(username=user.username, role=cast("schemas.Role", user.role))


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, session: User) -> Response:
    sessions: Sessions = request.app.state.sessions
    await sessions.revoke(session)
    response = Response(status_code=204)
    sessions.clear_cookie(response)
    return response


@router.get("/me", response_model=schemas.Me)
async def me(session: User) -> schemas.Me:
    return schemas.Me(username=session.username, role=cast("schemas.Role", session.role))


@router.get("/meta", response_model=schemas.Meta)
async def meta(request: Request, session: User) -> schemas.Meta:
    info = await request.app.state.deps.store.service_info()
    return schemas.Meta(
        llm_backend=info["llm_backend"] if info else "exchange", version=version("gateway")
    )


@router.get("/incidents", response_model=schemas.IncidentPage)
async def incidents(
    request: Request,
    session: User,
    severity: schemas.Severity | None = None,
    status: Annotated[str | None, Query(max_length=32)] = None,
    since: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> schemas.IncidentPage:
    query = IncidentFilter(
        severity=severity,
        status=status,
        since=since,
        limit=limit + 1,
        before=decode_cursor(cursor) if cursor else None,
    )
    rows = await request.app.state.deps.store.list_incidents(query)
    items = [summary(row) for row in rows[:limit]]
    more = len(rows) > limit
    return schemas.IncidentPage(
        items=items,
        next_cursor=encode_cursor(items[-1].last_seen, items[-1].incident_id) if more else None,
    )


async def _incident(store: Store, incident_id: str) -> Row:
    row = await store.get_incident(incident_id)
    if row is None:
        raise NotFound
    return row


@router.get("/incidents/{incident_id}", response_model=schemas.IncidentDetail)
async def incident_detail(
    incident_id: str, request: Request, session: User
) -> schemas.IncidentDetail:
    deps: Deps = request.app.state.deps
    store = deps.store
    row = await _incident(store, incident_id)
    report = await store.latest_report(incident_id)
    revision = report["revision"] if report else row["revision"]
    steps = await store.get_steps(incident_id, revision)
    trace = report["langfuse_trace_id"] if report else None
    url = None
    if trace and deps.langfuse_project_id and deps.langfuse_host:
        host = deps.langfuse_host.rstrip("/")
        url = f"{host}/project/{deps.langfuse_project_id}/traces/{trace}"
    return schemas.IncidentDetail(
        summary=summary(row),
        incident=row["payload"],
        report=report_model(report) if report else None,
        steps=[schemas.Step(**{**s, "llm_requests": len(s["llm_request_ids"])}) for s in steps],
        proposals=[
            schemas.Proposal(**_with_id(p))
            for p in await store.get_proposals(incident_id, revision)
        ],
        decisions=[schemas.Decision(**_with_id(d)) for d in await store.get_decisions(incident_id)],
        audit=[schemas.AuditRow(**_with_id(a)) for a in await store.get_audit(incident_id)],
        followups=[followup_model(f) for f in await store.get_followups(incident_id)],
        langfuse_url=url,
    )


@router.get("/incidents/{incident_id}/alerts", response_model=list[schemas.Alert])
async def incident_alerts(incident_id: str, request: Request, session: User) -> list[schemas.Alert]:
    deps: Deps = request.app.state.deps
    row = await _incident(deps.store, incident_id)
    try:
        rows = await asyncio.to_thread(deps.alerts.by_ids, sorted(row["payload"]["alert_ids"]))
    except (ClickHouseError, OSError) as error:
        log.warning("ClickHouse query failed: %s", type(error).__name__)
        raise HTTPException(503, "the event store is not reachable") from error
    return [schemas.Alert(**r) for r in rows]


@router.post("/incidents/{incident_id}/decision", response_model=schemas.Decision)
async def decide(
    incident_id: str, body: schemas.DecisionRequest, request: Request, session: User
) -> schemas.Decision:
    store: Store = request.app.state.deps.store
    await _incident(store, incident_id)
    row = await store.add_decision(
        incident_id, body.proposal_id, body.decision, session.username, body.note
    )
    log.info(
        "decision recorded",
        extra={"incident_id": incident_id, "decision": body.decision, "by": session.username},
    )
    return schemas.Decision(**_with_id(row))


@router.post("/incidents/{incident_id}/followups", response_model=schemas.Followup, status_code=201)
async def ask(
    incident_id: str, body: schemas.FollowupRequest, request: Request, session: User
) -> schemas.Followup:
    store: Store = request.app.state.deps.store
    await _incident(store, incident_id)
    info = await store.service_info()
    if info and info["budget_exhausted"]:
        raise HTTPException(429, "this hour's model budget is spent")
    return followup_model(await store.add_followup(incident_id, body.question, session.username))


@router.get("/incidents/{incident_id}/followups", response_model=list[schemas.Followup])
async def followups(incident_id: str, request: Request, session: User) -> list[schemas.Followup]:
    store: Store = request.app.state.deps.store
    await _incident(store, incident_id)
    return [followup_model(f) for f in await store.get_followups(incident_id)]


@router.post(
    "/admin/incidents/{incident_id}/requeue",
    response_model=schemas.Requeued,
    status_code=202,
)
async def requeue(incident_id: str, request: Request, session: Admin) -> schemas.Requeued:
    store: Store = request.app.state.deps.store
    row = await _incident(store, incident_id)
    if not row["needs_full_run"]:
        raise HTTPException(409, "this incident does not need a full run")
    await store.add_requeue(incident_id, session.username)
    return schemas.Requeued(incident_id=incident_id, requested_by=session.username)


@router.get("/stream", response_class=EventSourceResponse)
async def stream(request: Request, session: User) -> AsyncIterator[ServerSentEvent]:
    deps: Deps = request.app.state.deps
    sessions: Sessions = request.app.state.sessions
    checked = time.monotonic()
    with deps.broadcaster.subscribe() as client:
        while True:
            event = await client.next()
            if event is None:
                return
            # The session is re-checked while the stream is open: logout, expiry and a disabled
            # account end it.
            if time.time() > session.expires_at:
                return
            if time.monotonic() - checked > SESSION_CHECK_S:
                if await sessions.revoked(session) or await current(request, session) is None:
                    return
                checked = time.monotonic()
            yield ServerSentEvent(event=event.type, id=str(event.id), data=event.data)


@router.get("/healthz", response_model=schemas.Health)
async def healthz(request: Request, response: Response) -> schemas.Health:
    deps: Deps = request.app.state.deps
    checks = {}
    for name, probe in (("postgres", deps.store.ping), ("redis", deps.redis.ping)):
        try:
            await asyncio.wait_for(probe(), 3)
            checks[name] = True
        except Exception:
            checks[name] = False
    if deps.live is not None:
        checks["stream"] = deps.live.alive()
    ok = all(checks.values())
    response.status_code = 200 if ok else 503
    return schemas.Health(status="ok" if ok else "down", checks=checks)


@router.get("/metrics", response_class=PlainTextResponse, include_in_schema=False)
async def prometheus() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def create_app(deps: Deps) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if deps.open:
            await deps.open()
        if deps.live:
            await deps.live.start()
        try:
            yield
        finally:
            if deps.live:
                await deps.live.stop()
            if deps.close:
                await deps.close()

    app = FastAPI(
        title="SentinelStream gateway",
        version=version("gateway"),
        lifespan=lifespan,
        docs_url="/docs" if deps.docs else None,
        openapi_url="/openapi.json" if deps.docs else None,
        redoc_url=None,
    )
    app.state.deps = deps
    app.state.sessions = Sessions(deps.redis, deps.jwt_secret, secure=deps.cookie_secure)
    app.state.limiter = LoginLimiter(deps.redis)
    app.state.hashing = HashSlots()
    app.include_router(router)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # SameSite=Strict plus a custom header, which needs a CORS preflight to send cross-site;
        # no Access-Control-Allow-* header is ever answered.
        if request.method == "POST" and request.headers.get(CSRF_HEADER) != "1":
            response: Response = JSONResponse({"detail": "missing request header"}, 403)
        else:
            response = await call_next(request)
        if response.status_code in (401, 403, 409, 429):
            metrics.REFUSED.labels(str(response.status_code)).inc()
        return response

    @app.exception_handler(NotFound)
    async def not_found(request: Request, error: NotFound) -> JSONResponse:
        return JSONResponse({"detail": "no such incident"}, 404)

    @app.exception_handler(Refused)
    async def refused(request: Request, error: Refused) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 409)

    return app


def build_app() -> FastAPI:
    """The app with real connections (uvicorn calls this as a factory)."""
    load_environment()
    config = Config.from_env()
    pool = AsyncConnectionPool(
        config.postgres_dsn, min_size=1, max_size=8, kwargs={"autocommit": True}, open=False
    )
    client = redis.asyncio.Redis.from_url(config.redis_url)
    broadcaster = Broadcaster()

    async def open_() -> None:
        await pool.open(wait=True, timeout=30)

    async def close() -> None:
        await pool.close()
        await client.aclose()

    return create_app(
        Deps(
            store=PgStore(pool),
            redis=client,
            alerts=ClickHouseAlerts(config),
            broadcaster=broadcaster,
            jwt_secret=config.jwt_secret,
            cookie_secure=config.cookie_secure,
            docs=config.docs,
            langfuse_host=config.langfuse_host,
            langfuse_project_id=config.langfuse_project_id,
            live=Live(broadcaster, config.kafka_bootstrap, config.postgres_dsn),
            open=open_,
            close=close,
        )
    )
