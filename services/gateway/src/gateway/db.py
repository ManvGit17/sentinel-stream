"""Postgres: the only meeting point with the investigator (rows and NOTIFY, docs/adr/0032).

Every statement is a fixed string with bound parameters.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

Row = Mapping[str, Any]


class Refused(Exception):
    """The request is understood and not allowed in the current state; the text says why."""


class NotFound(Exception):
    """No such incident."""


@dataclass(frozen=True)
class DecisionContext:
    """What a decision is checked against."""

    proposal_revision: int
    latest_revision: int
    run_status: str
    gate_allowed: bool
    decided: bool


def decision_refusal(context: DecisionContext | None) -> str | None:
    """Why a decision cannot be taken, or None. The order is the order a person would fix it in."""
    if context is None:
        return "no such proposal for this incident"
    if context.proposal_revision != context.latest_revision:
        return "the proposal belongs to an older revision of this incident"
    if not context.gate_allowed:
        return "the gate blocked this proposal; it cannot be decided"
    if context.decided:
        return "this proposal already has a decision"
    if context.run_status != "awaiting_approval":
        return "the investigation is not awaiting approval"
    return None


@dataclass(frozen=True)
class IncidentFilter:
    severity: str | None = None
    status: str | None = None
    since: datetime | None = None
    limit: int = 50
    before: tuple[datetime, str] | None = None  # (last_seen, incident_id) of the last row seen


class Store(Protocol):
    async def ping(self) -> None: ...
    async def get_user(self, username: str) -> Row | None: ...
    async def upsert_user(self, username: str, password_hash: str, role: str) -> None: ...
    async def set_password_hash(self, username: str, password_hash: str) -> None: ...
    async def list_incidents(self, query: IncidentFilter) -> list[Row]: ...
    async def get_incident(self, incident_id: str) -> Row | None: ...
    async def get_report(self, incident_id: str, revision: int) -> Row | None: ...
    async def latest_report(self, incident_id: str) -> Row | None: ...
    async def get_steps(self, incident_id: str, revision: int) -> list[Row]: ...
    async def get_proposals(self, incident_id: str, revision: int) -> list[Row]: ...
    async def get_decisions(self, incident_id: str) -> list[Row]: ...
    async def get_audit(self, incident_id: str) -> list[Row]: ...
    async def get_followups(self, incident_id: str) -> list[Row]: ...
    async def add_decision(
        self, incident_id: str, proposal_id: str, decision: str, analyst: str, note: str
    ) -> Row: ...
    async def add_followup(self, incident_id: str, question: str, asked_by: str) -> Row: ...
    async def add_requeue(self, incident_id: str, requested_by: str) -> None: ...
    async def service_info(self) -> Row | None: ...


# The highest revision of each incident. A later revision that changed nothing has no report of
# its own, so the newest report of the incident is shown with it.
LIST = """
WITH latest AS (
    SELECT DISTINCT ON (i.incident_id) i.incident_id, i.revision, i.status, i.payload, i.degraded,
           i.needs_full_run
    FROM investigator.incidents i
    WHERE (%(id)s::uuid IS NULL OR i.incident_id = %(id)s::uuid)
    ORDER BY i.incident_id, i.revision DESC
)
SELECT l.*, r.verdict, r.techniques AS report_techniques, r.cached_from
FROM latest l
LEFT JOIN LATERAL (
    SELECT verdict, techniques, cached_from FROM investigator.reports r
    WHERE r.incident_id = l.incident_id AND r.eval_run IS NULL
    ORDER BY r.revision DESC LIMIT 1
) r ON true
WHERE (%(severity)s::text IS NULL OR l.payload->>'severity' = %(severity)s)
  AND (%(status)s::text IS NULL OR l.status = %(status)s)
  AND (%(since)s::timestamptz IS NULL OR (l.payload->>'last_seen')::timestamptz >= %(since)s)
  AND (%(before_seen)s::timestamptz IS NULL
       OR ((l.payload->>'last_seen')::timestamptz, l.incident_id)
          < (%(before_seen)s::timestamptz, %(before_id)s::uuid))
ORDER BY (l.payload->>'last_seen')::timestamptz DESC, l.incident_id DESC
LIMIT %(limit)s
"""
CONTEXT = """
SELECT p.revision AS proposal_revision, p.gate_allowed,
       (SELECT max(revision) FROM investigator.incidents WHERE incident_id = p.incident_id)
           AS latest_revision,
       i.status AS run_status,
       EXISTS (SELECT 1 FROM investigator.decisions d WHERE d.proposal_id = p.proposal_id)
           AS decided
FROM investigator.proposals p
JOIN investigator.incidents i ON i.incident_id = p.incident_id AND i.revision = p.revision
WHERE p.proposal_id = %(proposal)s AND p.incident_id = %(id)s AND p.eval_run IS NULL
FOR UPDATE OF i
"""


def _uuid(text: str) -> str | None:
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return None


class PgStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def _all(self, sql: str, params: dict[str, Any] | None = None) -> list[DictRow]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            return await cur.fetchall()

    async def _one(self, sql: str, params: dict[str, Any]) -> DictRow | None:
        rows = await self._all(sql, params)
        return rows[0] if rows else None

    async def _run(self, sql: str, params: dict[str, Any]) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(sql, params)

    async def ping(self) -> None:
        await self._all("SELECT 1")

    async def get_user(self, username: str) -> Row | None:
        return await self._one(
            "SELECT username, password_hash, role, disabled FROM gateway.users "
            "WHERE username = %(name)s",
            {"name": username},
        )

    async def upsert_user(self, username: str, password_hash: str, role: str) -> None:
        await self._run(
            "INSERT INTO gateway.users (username, password_hash, role) "
            "VALUES (%(name)s, %(hash)s, %(role)s) ON CONFLICT (username) DO UPDATE "
            "SET password_hash = EXCLUDED.password_hash, role = EXCLUDED.role, disabled = false",
            {"name": username, "hash": password_hash, "role": role},
        )

    async def set_password_hash(self, username: str, password_hash: str) -> None:
        await self._run(
            "UPDATE gateway.users SET password_hash = %(hash)s WHERE username = %(name)s",
            {"name": username, "hash": password_hash},
        )

    async def list_incidents(self, query: IncidentFilter) -> list[Row]:
        before_seen, before_id = query.before or (None, None)
        return list(
            await self._all(
                LIST,
                {
                    "id": None,
                    "severity": query.severity,
                    "status": query.status,
                    "since": query.since,
                    "before_seen": before_seen,
                    "before_id": before_id,
                    "limit": query.limit,
                },
            )
        )

    async def get_incident(self, incident_id: str) -> Row | None:
        if _uuid(incident_id) is None:
            return None
        return await self._one(
            LIST,
            {
                "id": incident_id,
                "severity": None,
                "status": None,
                "since": None,
                "before_seen": None,
                "before_id": None,
                "limit": 1,
            },
        )

    async def get_report(self, incident_id: str, revision: int) -> Row | None:
        return await self._one(
            "SELECT * FROM investigator.reports "
            "WHERE incident_id = %(id)s AND revision = %(rev)s AND eval_run IS NULL",
            {"id": incident_id, "rev": revision},
        )

    async def latest_report(self, incident_id: str) -> Row | None:
        return await self._one(
            "SELECT * FROM investigator.reports WHERE incident_id = %(id)s "
            "AND eval_run IS NULL ORDER BY revision DESC LIMIT 1",
            {"id": incident_id},
        )

    async def get_steps(self, incident_id: str, revision: int) -> list[Row]:
        return list(
            await self._all(
                "SELECT seq, node, started_at, ended_at, llm_request_ids, note "
                "FROM investigator.steps WHERE incident_id = %(id)s AND revision = %(rev)s "
                "AND eval_run IS NULL ORDER BY seq",
                {"id": incident_id, "rev": revision},
            )
        )

    async def get_proposals(self, incident_id: str, revision: int) -> list[Row]:
        return list(
            await self._all(
                "SELECT * FROM investigator.proposals "
                "WHERE incident_id = %(id)s AND revision = %(rev)s AND eval_run IS NULL "
                "ORDER BY action_type, proposal_id",
                {"id": incident_id, "rev": revision},
            )
        )

    async def get_decisions(self, incident_id: str) -> list[Row]:
        return list(
            await self._all(
                "SELECT proposal_id, decision, analyst, decided_at, note "
                "FROM investigator.decisions WHERE incident_id = %(id)s ORDER BY decided_at",
                {"id": incident_id},
            )
        )

    async def get_audit(self, incident_id: str) -> list[Row]:
        return list(
            await self._all(
                "SELECT proposal_id, action_type, target, decision, decided_by, decided_at, "
                "simulated, recorded_at FROM investigator.action_audit "
                "WHERE incident_id = %(id)s ORDER BY recorded_at",
                {"id": incident_id},
            )
        )

    async def get_followups(self, incident_id: str) -> list[Row]:
        return list(
            await self._all(
                "SELECT * FROM investigator.followups WHERE incident_id = %(id)s "
                "ORDER BY created_at",
                {"id": incident_id},
            )
        )

    async def add_decision(
        self, incident_id: str, proposal_id: str, decision: str, analyst: str, note: str
    ) -> Row:
        if _uuid(incident_id) is None or _uuid(proposal_id) is None:
            raise Refused("no such proposal for this incident")
        params = {
            "id": incident_id,
            "proposal": proposal_id,
            "decision": decision,
            "analyst": analyst,
            "note": note or None,
        }
        async with (
            self._pool.connection() as conn,
            conn.transaction(),
            conn.cursor(row_factory=dict_row) as cur,
        ):
            await cur.execute(CONTEXT, params)
            found = await cur.fetchone()
            context = DecisionContext(**found) if found else None
            if reason := decision_refusal(context):
                raise Refused(reason)
            await cur.execute(
                "INSERT INTO investigator.decisions "
                "(proposal_id, incident_id, decision, analyst, note) VALUES "
                "(%(proposal)s, %(id)s, %(decision)s, %(analyst)s, %(note)s) "
                "ON CONFLICT (proposal_id) DO NOTHING "
                "RETURNING proposal_id, decision, analyst, decided_at, note",
                params,
            )
            inserted = await cur.fetchone()
        if inserted is None:
            raise Refused("this proposal already has a decision")
        return inserted

    async def add_followup(self, incident_id: str, question: str, asked_by: str) -> Row:
        row = await self._one(
            "INSERT INTO investigator.followups (id, incident_id, revision, question, asked_by) "
            "SELECT %(new)s, incident_id, max(revision), %(question)s, %(by)s "
            "FROM investigator.reports WHERE incident_id = %(id)s AND eval_run IS NULL "
            "GROUP BY incident_id "
            "RETURNING *",
            {"new": str(uuid.uuid4()), "id": incident_id, "question": question, "by": asked_by},
        )
        if row is None:
            raise Refused("this incident has no report to ask about yet")
        return row

    async def add_requeue(self, incident_id: str, requested_by: str) -> None:
        await self._run(
            "INSERT INTO investigator.requeue_requests (incident_id, requested_by) "
            "VALUES (%(id)s, %(by)s)",
            {"id": incident_id, "by": requested_by},
        )

    async def service_info(self) -> Row | None:
        return await self._one(
            "SELECT llm_backend, budget_exhausted, updated_at FROM investigator.service_info", {}
        )
