"""Each service's Postgres role has its own rights and no others (docs/adr/0046).

Needs `make up PROFILE=core`, `make env` and `make pg-migrate pg-users`. Every statement runs in a
transaction that is rolled back, so a right that is wrongly granted changes nothing.
"""

from __future__ import annotations

import psycopg
import pytest
from investigator.config import load_environment

from scripts import pg_users
from scripts.ch_migrate import read_env

pytestmark = pytest.mark.integration

INSERT_AUDIT = (
    "INSERT INTO investigator.action_audit (proposal_id, incident_id, revision, event_id, "
    "action_type, target, decision, decided_by, decided_at, simulated, message) "
    "SELECT gen_random_uuid(), gen_random_uuid(), 1, gen_random_uuid(), 'open_ticket', 'x', "
    "'approved', 'x', now(), true, '{}' WHERE false"
)
INSERT_USER = (
    "INSERT INTO gateway.users (username, password_hash, role) SELECT 'x', 'x', 'admin' WHERE false"
)
DENIED = [
    ("investigator_service", "UPDATE investigator.action_audit SET target = 'x' WHERE false"),
    ("investigator_service", "DELETE FROM investigator.action_audit WHERE false"),
    ("investigator_service", "TRUNCATE investigator.action_audit"),
    (
        "investigator_service",
        "INSERT INTO investigator.decisions (proposal_id, incident_id, decision, analyst) "
        "SELECT gen_random_uuid(), gen_random_uuid(), 'approved', 'x' WHERE false",
    ),
    ("investigator_service", "SELECT * FROM gateway.users"),
    ("investigator_service", "SELECT username FROM gateway.users"),
    ("gateway_service", INSERT_AUDIT),
    ("gateway_service", INSERT_USER),
    ("gateway_service", "UPDATE gateway.users SET role = 'admin' WHERE false"),
    ("gateway_service", "UPDATE investigator.incidents SET status = 'done' WHERE false"),
    ("gateway_service", "DELETE FROM investigator.decisions WHERE false"),
    ("gateway_service", "SELECT * FROM public.checkpoints"),
]
ALLOWED = [
    ("investigator_service", INSERT_AUDIT),
    ("investigator_service", "SELECT * FROM investigator.decisions LIMIT 1"),
    ("gateway_service", "UPDATE gateway.users SET password_hash = 'x' WHERE false"),
    ("gateway_service", "SELECT * FROM investigator.incidents LIMIT 1 FOR UPDATE"),
    ("gateway_service", "SELECT * FROM investigator.action_audit LIMIT 1"),
]


def run(role: str, statement: str) -> None:
    load_environment()
    dsn = pg_users.role_dsn(read_env(), role)
    with psycopg.connect(dsn, autocommit=True) as conn, conn.transaction(force_rollback=True):
        conn.execute(statement)


@pytest.mark.parametrize(("role", "statement"), DENIED)
def test_a_statement_outside_the_role_is_denied(role: str, statement: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run(role, statement)


@pytest.mark.parametrize(("role", "statement"), ALLOWED)
def test_what_the_service_needs_is_allowed(role: str, statement: str) -> None:
    run(role, statement)
