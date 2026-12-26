"""The exchange's records in Postgres (investigator.llm_exchange)."""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from investigator.llm import MAX_REJECTIONS, ExchangeRecord

OPEN = "(status = 'pending' OR (status = 'rejected' AND reject_count < %(max)s))"


def _record(row: dict[str, Any]) -> ExchangeRecord:
    return ExchangeRecord(
        request_id=row["request_id"],
        role=row["role"],
        incident_id=str(row["incident_id"]),
        thread_id=row["thread_id"],
        node=row["node"],
        body=row["body"],
        status=row["status"],
        response=row["response"],
        reject_count=row["reject_count"],
        reject_reasons=tuple(row["reject_reasons"]),
    )


class PgExchange:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def _fetch(self, sql: str, params: dict[str, Any]) -> list[ExchangeRecord]:
        with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return [_record(r) for r in cur.fetchall()]

    def _execute(self, sql: str, params: dict[str, Any]) -> int:
        with self._pool.connection() as conn:
            return conn.execute(sql, params).rowcount

    def get(self, key: str) -> ExchangeRecord | None:
        rows = self._fetch(
            "SELECT * FROM investigator.llm_exchange WHERE request_id = %(id)s", {"id": key}
        )
        return rows[0] if rows else None

    def insert_pending(self, record: ExchangeRecord) -> None:
        self._execute(
            "INSERT INTO investigator.llm_exchange "
            "(request_id, role, incident_id, thread_id, node, body, status) "
            "VALUES (%(id)s, %(role)s, %(incident)s, %(thread)s, %(node)s, %(body)s, 'pending') "
            "ON CONFLICT (request_id) DO NOTHING",
            {
                "id": record.request_id,
                "role": record.role,
                "incident": record.incident_id,
                "thread": record.thread_id,
                "node": record.node,
                "body": Jsonb(record.body),
            },
        )

    def open_records(self) -> list[ExchangeRecord]:
        return self._fetch(
            f"SELECT * FROM investigator.llm_exchange WHERE {OPEN} "  # noqa: S608
            "ORDER BY created_at, request_id",
            {"max": MAX_REJECTIONS},
        )

    def thread_records(self, thread_id: str) -> list[ExchangeRecord]:
        return self._fetch(
            "SELECT * FROM investigator.llm_exchange WHERE thread_id = %(thread)s",
            {"thread": thread_id},
        )

    def answer(self, key: str, response: dict[str, Any]) -> None:
        self._execute(
            "UPDATE investigator.llm_exchange SET status = 'answered', response = %(response)s, "
            "answered_model = %(model)s, answered_at = now() WHERE request_id = %(id)s",
            {"id": key, "response": Jsonb(response), "model": response["model"]},
        )

    def reject(self, key: str, reasons: list[str]) -> None:
        self._execute(
            "UPDATE investigator.llm_exchange SET status = 'rejected', "
            "reject_count = reject_count + 1, reject_reasons = reject_reasons || %(reasons)s "
            "WHERE request_id = %(id)s",
            {"id": key, "reasons": Jsonb(reasons)},
        )

    def claim_usage(self, key: str) -> bool:
        return (
            self._execute(
                "UPDATE investigator.llm_exchange SET usage_claimed = true "
                "WHERE request_id = %(id)s AND NOT usage_claimed",
                {"id": key},
            )
            == 1
        )
