"""Postgres access for incidents, reports, steps, proposals, decisions, audit and admission."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from investigator.admission import IncidentRow, Start

ACTIVE_STATUSES = ("running", "waiting_llm")
CHANNEL = "inv_events"
SAME_RUN = "eval_run IS NOT DISTINCT FROM %(run)s"


def event_payload(type_: str, incident_id: str, revision: int | None, **extra: str) -> str:
    """One NOTIFY payload: ids and states only, far below the 8 KB limit; readers fetch the rest."""
    payload = {"type": type_, "incident_id": str(incident_id), "revision": revision, **extra}
    return json.dumps(payload, separators=(",", ":"))


def decision_refusal(
    *,
    proposal_revision: int,
    latest_revision: int,
    run_status: str,
    gate_allowed: bool,
    decided: bool,
) -> str | None:
    """Why a proposal cannot be decided, or None. The gateway applies the same rules (ADR 0032)."""
    if proposal_revision != latest_revision:
        return "the proposal belongs to an older revision of this incident"
    if not gate_allowed:
        return "the gate blocked this proposal; it cannot be decided"
    if decided:
        return "this proposal already has a decision"
    if run_status != "awaiting_approval":
        return "the investigation is not awaiting approval"
    return None


class PgStore:
    def __init__(self, pool: ConnectionPool, eval_run: str | None = None) -> None:
        self._pool = pool
        # Set only by the agent evaluation: its rows are marked and kept from the gateway
        # (docs/adr/0037). The service reads and writes unmarked rows only.
        self._eval_run = eval_run

    def _all(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def _execute(self, sql: str, params: dict[str, Any] | None = None) -> int:
        with self._pool.connection() as conn:
            return conn.execute(sql, params).rowcount

    def ping(self) -> None:
        self._all("SELECT 1")

    def _notify(self, type_: str, incident_id: str, revision: int | None, **extra: str) -> None:
        if self._eval_run is not None:
            return  # nobody watches an evaluation run
        payload = event_payload(type_, incident_id, revision, **extra)
        self._execute("SELECT pg_notify(%(c)s, %(p)s)", {"c": CHANNEL, "p": payload})

    # ---- incidents

    @staticmethod
    def _row(data: dict[str, Any]) -> IncidentRow:
        return IncidentRow(
            incident_id=str(data["incident_id"]),
            revision=data["revision"],
            status=data["status"],
            payload=data["payload"],
            fingerprint=data["fingerprint"],
            enqueued_at=data["enqueued_at"],
            has_report=data.get("has_report", False),
        )

    def _incidents(self, where: str, params: dict[str, Any]) -> list[IncidentRow]:
        sql = (
            "SELECT i.*, EXISTS (SELECT 1 FROM investigator.reports r WHERE r.incident_id = "  # noqa: S608
            "i.incident_id AND r.revision = i.revision AND r.eval_run IS NULL) AS has_report "
            f"FROM investigator.incidents i WHERE {where} "
            "ORDER BY i.enqueued_at, i.revision"
        )
        return [self._row(r) for r in self._all(sql, params)]

    def revisions(self, incident_id: str) -> list[IncidentRow]:
        return self._incidents("i.incident_id = %(id)s", {"id": incident_id})

    def with_status(self, *statuses: str) -> list[IncidentRow]:
        return self._incidents("i.status = ANY(%(statuses)s)", {"statuses": list(statuses)})

    def active_count(self) -> int:
        rows = self._all(
            "SELECT count(*) AS n FROM investigator.incidents WHERE status = ANY(%(s)s)",
            {"s": list(ACTIVE_STATUSES)},
        )
        return int(rows[0]["n"])

    def insert_queued(self, row: IncidentRow) -> None:
        self._execute(
            "INSERT INTO investigator.incidents "
            "(incident_id, revision, payload, status, fingerprint, enqueued_at) VALUES "
            "(%(id)s, %(rev)s, %(payload)s, 'queued', %(fp)s, %(at)s) ON CONFLICT DO NOTHING",
            {
                "id": row.incident_id,
                "rev": row.revision,
                "payload": Jsonb(row.payload),
                "fp": row.fingerprint,
                "at": row.enqueued_at,
            },
        )
        self._notify("incident_status", row.incident_id, row.revision, status="queued")

    def replace_queued(self, old_revision: int, row: IncidentRow) -> None:
        self._execute(
            "UPDATE investigator.incidents SET revision = %(rev)s, payload = %(payload)s, "
            "fingerprint = %(fp)s WHERE incident_id = %(id)s AND revision = %(old)s "
            "AND status = 'queued'",
            {
                "id": row.incident_id,
                "old": old_revision,
                "rev": row.revision,
                "payload": Jsonb(row.payload),
                "fp": row.fingerprint,
            },
        )

    def mark_started(self, row: IncidentRow, degraded: bool) -> None:
        self._execute(
            "UPDATE investigator.incidents SET status = 'running', started_at = now(), "
            "degraded = %(degraded)s, needs_full_run = %(degraded)s "
            "WHERE incident_id = %(id)s AND revision = %(rev)s",
            {"id": row.incident_id, "rev": row.revision, "degraded": degraded},
        )
        self._notify("incident_status", row.incident_id, row.revision, status="running")

    def set_status(self, incident_id: str, revision: int, status: str, error: str = "") -> None:
        """`waiting_llm` and `running` count toward the cap; anything else releases the run."""
        active = status in ACTIVE_STATUSES
        finished = status in ("done", "degraded", "cached", "failed")
        self._execute(
            "UPDATE investigator.incidents SET status = %(status)s, "
            "released_at = CASE WHEN %(active)s THEN NULL ELSE coalesce(released_at, now()) END, "
            "finished_at = CASE WHEN %(finished)s THEN now() ELSE finished_at END, "
            "error = nullif(%(error)s, '') "
            "WHERE incident_id = %(id)s AND revision = %(rev)s",
            {
                "id": incident_id,
                "rev": revision,
                "status": status,
                "active": active,
                "finished": finished,
                "error": error[:2000],
            },
        )
        self._notify("incident_status", incident_id, revision, status=status)

    def log_admission(self, start: Start) -> None:
        self._execute(
            "INSERT INTO investigator.admission_log "
            "(incident_id, revision, top, queued, active_before, mode, budget_spent_usd) VALUES "
            "(%(id)s, %(rev)s, %(top)s, %(queued)s, %(active)s, %(mode)s, %(spent)s)",
            {
                "id": start.row.incident_id,
                "rev": start.row.revision,
                "top": Jsonb(start.top),
                "queued": start.queued,
                "active": start.active_before,
                "mode": start.mode,
                "spent": start.spent_usd,
            },
        )

    # ---- what a run writes

    def save_proposals(
        self, incident_id: str, revision: int, proposals: list[dict[str, Any]]
    ) -> None:
        for p in proposals:
            proposal_id = p["proposal_id"]
            if self._eval_run is not None:  # the runs of one case would share the id
                proposal_id = str(uuid.uuid5(uuid.UUID(proposal_id), self._eval_run))
            self._execute(
                "INSERT INTO investigator.proposals (proposal_id, incident_id, revision, "
                "action_type, target, rationale, evidence_id, gate_allowed, gate_reason, status, "
                "eval_run) "
                "VALUES (%(proposal_id)s, %(incident)s, %(rev)s, %(action_type)s, %(target)s, "
                "%(rationale)s, %(evidence_id)s, %(allowed)s, %(reason)s, %(status)s, %(run)s) "
                "ON CONFLICT (proposal_id) DO NOTHING",
                {
                    **p,
                    "proposal_id": proposal_id,
                    "run": self._eval_run,
                    "incident": incident_id,
                    "rev": revision,
                    "status": "proposed" if p["allowed"] else "blocked",
                },
            )
        self._notify("proposal", incident_id, revision)

    def set_proposal_status(self, proposal_id: str, status: str) -> None:
        rows = self._all(
            "UPDATE investigator.proposals SET status = %(status)s WHERE proposal_id = %(id)s "
            "RETURNING incident_id, revision",
            {"id": proposal_id, "status": status},
        )
        for row in rows:
            self._notify("proposal", row["incident_id"], row["revision"])

    def save_report(self, report: dict[str, Any]) -> None:
        params = {
            **report,
            "verdict": Jsonb(report["verdict"]) if report["verdict"] else None,
            "citations": Jsonb(report["citations"]),
            "unsupported_claims": Jsonb(report["unsupported_claims"]),
            "models": Jsonb(report["models"]),
            "prompt_versions": Jsonb(report["prompt_versions"]),
            "eval_run": self._eval_run,
        }
        columns = [
            "incident_id", "revision", "verdict", "report_md", "techniques", "citations",
            "unsupported_claims", "models", "estimated_tokens", "estimated_cost_usd", "degraded",
            "cached_from", "langfuse_trace_id", "prompt_versions", "eval_run",
        ]  # fmt: skip
        values = ", ".join(f"%({c})s" for c in columns)
        updates = ", ".join(
            f"{c} = coalesce(EXCLUDED.{c}, investigator.reports.{c})"
            if c == "langfuse_trace_id"
            else f"{c} = EXCLUDED.{c}"
            for c in columns[2:-1]
        )
        self._execute(
            f"INSERT INTO investigator.reports ({', '.join(columns)}) VALUES ({values}) "  # noqa: S608
            f"ON CONFLICT (incident_id, revision, eval_run) DO UPDATE SET {updates}",
            params,
        )
        self._notify("report", report["incident_id"], report["revision"])

    def set_trace_id(self, incident_id: str, revision: int, trace_id: str) -> None:
        self._execute(
            "UPDATE investigator.reports SET langfuse_trace_id = %(trace)s "  # noqa: S608
            f"WHERE incident_id = %(id)s AND revision = %(rev)s AND {SAME_RUN}",
            {"id": incident_id, "rev": revision, "trace": trace_id, "run": self._eval_run},
        )

    def get_report(self, incident_id: str, revision: int) -> dict[str, Any] | None:
        rows = self._all(
            "SELECT * FROM investigator.reports WHERE incident_id = %(id)s "  # noqa: S608
            f"AND revision = %(rev)s AND {SAME_RUN}",
            {"id": incident_id, "rev": revision, "run": self._eval_run},
        )
        return rows[0] if rows else None

    def save_steps(self, incident_id: str, revision: int, steps: list[dict[str, Any]]) -> None:
        with self._pool.connection() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM investigator.steps WHERE incident_id = %s AND revision = %s "
                "AND eval_run IS NOT DISTINCT FROM %s",
                (incident_id, revision, self._eval_run),
            )
            for seq, step in enumerate(steps, 1):
                conn.execute(
                    "INSERT INTO investigator.steps (incident_id, revision, seq, node, "
                    "started_at, ended_at, llm_request_ids, note, eval_run) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        incident_id,
                        revision,
                        seq,
                        step["node"],
                        datetime.fromisoformat(step["started_at"]),
                        datetime.fromisoformat(step["ended_at"]),
                        step["llm_request_ids"],
                        step["note"],
                        self._eval_run,
                    ),
                )

    def add_audit(self, entry: dict[str, Any]) -> None:
        message = {k: v for k, v in entry.items() if k not in ("proposal_id", "revision")}
        self._execute(
            "INSERT INTO investigator.action_audit (proposal_id, incident_id, revision, event_id, "
            "action_type, target, decision, decided_by, decided_at, simulated, message) VALUES "
            "(%(proposal_id)s, %(incident_id)s, %(revision)s, %(event_id)s, %(action_type)s, "
            "%(target)s, %(decision)s, %(decided_by)s, %(decided_at)s, %(simulated)s, "
            "%(message)s) ON CONFLICT (proposal_id) DO NOTHING",
            {**entry, "message": Jsonb(message)},
        )
        self._notify(
            "decision",
            entry["incident_id"],
            entry["revision"],
            proposal_id=str(entry["proposal_id"]),
            decision=entry["decision"],
        )

    # ---- approval

    def proposals(self, incident_id: str, revision: int | None = None) -> list[dict[str, Any]]:
        where = f"incident_id = %(id)s AND {SAME_RUN}"
        if revision is not None:
            where += " AND revision = %(rev)s"
        return self._all(
            f"SELECT * FROM investigator.proposals WHERE {where} "  # noqa: S608
            "ORDER BY revision, proposal_id",
            {"id": incident_id, "rev": revision, "run": self._eval_run},
        )

    def decisions(self, incident_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT proposal_id, decision, analyst, decided_at FROM investigator.decisions "
            "WHERE incident_id = %(id)s ORDER BY proposal_id",
            {"id": incident_id},
        )

    def add_decision(
        self, incident_id: str, proposal_id: str, decision: str, analyst: str
    ) -> dict[str, Any]:
        matching = [
            p for p in self.proposals(incident_id) if str(p["proposal_id"]) == str(proposal_id)
        ]
        if not matching:
            raise ValueError("no such proposal for this incident")
        revisions = {row.revision: row.status for row in self.revisions(incident_id)}
        refusal = decision_refusal(
            proposal_revision=matching[0]["revision"],
            latest_revision=max(revisions),
            run_status=revisions[matching[0]["revision"]],
            gate_allowed=matching[0]["gate_allowed"],
            decided=any(
                str(d["proposal_id"]) == str(proposal_id) for d in self.decisions(incident_id)
            ),
        )
        if refusal:
            raise ValueError(refusal)
        inserted = self._all(
            "INSERT INTO investigator.decisions (proposal_id, incident_id, decision, analyst) "
            "VALUES (%(proposal)s, %(incident)s, %(decision)s, %(analyst)s) "
            "ON CONFLICT (proposal_id) DO NOTHING RETURNING *",
            {
                "proposal": proposal_id,
                "incident": incident_id,
                "decision": decision,
                "analyst": analyst,
            },
        )
        if not inserted:
            raise ValueError("this proposal already has a decision")
        return inserted[0]

    # ---- what the gateway asks for (docs/adr/0032, 0036)

    def set_service_info(
        self,
        llm_backend: str,
        budget_exhausted: bool,
        *,
        scripted_delay_s: float = 0.0,
        scripted_cost: str = "zero",
        scripted_cache: bool = False,
    ) -> None:
        self._execute(
            "INSERT INTO investigator.service_info (only_row, llm_backend, budget_exhausted, "
            "scripted_delay_s, scripted_cost, scripted_cache) "
            "VALUES (true, %(backend)s, %(spent)s, %(delay)s, %(cost)s, %(cache)s) "
            "ON CONFLICT (only_row) DO UPDATE SET "
            "llm_backend = EXCLUDED.llm_backend, budget_exhausted = EXCLUDED.budget_exhausted, "
            "scripted_delay_s = EXCLUDED.scripted_delay_s, "
            "scripted_cost = EXCLUDED.scripted_cost, scripted_cache = EXCLUDED.scripted_cache, "
            "updated_at = now()",
            {
                "backend": llm_backend,
                "spent": budget_exhausted,
                "delay": scripted_delay_s,
                "cost": scripted_cost,
                "cache": scripted_cache,
            },
        )

    def pending_requeues(self) -> list[dict[str, Any]]:
        return self._all(
            "SELECT id, incident_id FROM investigator.requeue_requests "
            "WHERE handled_at IS NULL ORDER BY id"
        )

    def mark_requeue_handled(self, request: int) -> None:
        self._execute(
            "UPDATE investigator.requeue_requests SET handled_at = now() WHERE id = %(id)s",
            {"id": request},
        )

    def requeue_for_full_run(self, incident_id: str, revision: int, at: datetime) -> None:
        self._execute(
            "UPDATE investigator.incidents SET status = 'queued', enqueued_at = %(at)s, "
            "degraded = false, needs_full_run = false, started_at = NULL, released_at = NULL, "
            "finished_at = NULL, error = NULL "
            "WHERE incident_id = %(id)s AND revision = %(rev)s",
            {"id": incident_id, "rev": revision, "at": at},
        )
        self._notify("incident_status", incident_id, revision, status="queued")

    def followups(self, *statuses: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM investigator.followups WHERE status = ANY(%(s)s) ORDER BY created_at",
            {"s": list(statuses)},
        )

    def incident_payload(self, incident_id: str, revision: int) -> dict[str, Any] | None:
        rows = self._all(
            "SELECT payload FROM investigator.incidents "
            "WHERE incident_id = %(id)s AND revision = %(rev)s",
            {"id": incident_id, "rev": revision},
        )
        return rows[0]["payload"] if rows else None

    def set_followup(self, followup_id: str, status: str, reason: str = "") -> None:
        self._update_followup(
            "UPDATE investigator.followups SET status = %(status)s, "
            "reason = nullif(%(reason)s, '') WHERE id = %(id)s "
            "RETURNING incident_id, revision, status",
            {"id": followup_id, "status": status, "reason": reason[:500]},
        )

    def finish_followup(
        self, followup_id: str, answer_md: str, citations: list[dict[str, str]]
    ) -> None:
        self._update_followup(
            "UPDATE investigator.followups SET status = 'answered', answer_md = %(answer)s, "
            "citations = %(citations)s, answered_at = now() WHERE id = %(id)s "
            "RETURNING incident_id, revision, status",
            {"id": followup_id, "answer": answer_md, "citations": Jsonb(citations)},
        )

    def _update_followup(self, sql: str, params: dict[str, Any]) -> None:
        for row in self._all(sql, params):
            self._notify(
                "followup",
                row["incident_id"],
                row["revision"],
                id=str(params["id"]),
                status=row["status"],
            )
