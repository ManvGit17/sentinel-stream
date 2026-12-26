"""`make pg-users`: the two services' passwords, without a Postgres server."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from sentinel_common.settings import PLACEHOLDER

from scripts import pg_users

ENV = {
    "POSTGRES_USER": "owner",
    "POSTGRES_PASSWORD": "owner-secret",
    "POSTGRES_DB": "sentinel",
    "POSTGRES_INVESTIGATOR_PASSWORD": "inv-se'cret",
    "POSTGRES_GATEWAY_PASSWORD": "gw-secret",
}


def test_each_role_may_log_in_with_its_own_password() -> None:
    sql = pg_users.password_statements(ENV)
    assert "ALTER ROLE investigator_service LOGIN PASSWORD 'inv-se''cret';" in sql
    assert "ALTER ROLE gateway_service LOGIN PASSWORD 'gw-secret';" in sql
    assert "owner-secret" not in sql


@pytest.mark.parametrize("name", ["POSTGRES_INVESTIGATOR_PASSWORD", "POSTGRES_GATEWAY_PASSWORD"])
@pytest.mark.parametrize("value", [PLACEHOLDER, ""])
def test_a_placeholder_or_missing_password_is_refused(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=f"{name}.*make env"):
        pg_users.password_statements(ENV | {name: value})


def test_the_checkpoint_tables_go_to_the_investigator() -> None:
    sql = pg_users.owner_statements()
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"):
        assert f"ALTER TABLE public.{table} OWNER TO investigator_service;" in sql


def test_no_password_is_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(pg_users, "read_env", lambda: ENV)
    monkeypatch.setattr(pg_users, "setup_checkpoints", lambda env: None)
    monkeypatch.setattr(pg_users, "run_psql", lambda env, sql: sent.append(sql))
    assert pg_users.main([]) == 0
    printed = "".join(capsys.readouterr())
    assert "gw-secret" in "".join(sent)
    assert not any(secret in printed for secret in ("gw-secret", "inv-se", "owner-secret"))


def test_roles_that_cannot_log_in_are_named() -> None:
    class Connection:
        def close(self) -> None:
            return None

    def connect(dsn: str, **kwargs: Any) -> Connection:
        if "user=gateway_service" in dsn:
            raise psycopg.OperationalError("password authentication failed")
        return Connection()

    assert pg_users.cannot_log_in(ENV, connect) == ["gateway_service"]
    assert pg_users.cannot_log_in(ENV | {"POSTGRES_INVESTIGATOR_PASSWORD": ""}, connect) == [
        "investigator_service",
        "gateway_service",
    ]
