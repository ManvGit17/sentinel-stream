"""Let the two services log in with their own Postgres roles (`make pg-users`, docs/adr/0046).

Needs `make pg-migrate` first (the roles and their rights). Safe to run twice. Passwords come from
.env, go to psql on stdin and are never printed. LangGraph's checkpoint tables are created here,
as the owner, and given to the investigator, which migrates them itself afterwards.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from sentinel_common.settings import refuse_placeholders

from scripts.ch_migrate import read_env

ROOT = Path(__file__).resolve().parent.parent
ROLES = {
    "investigator_service": "POSTGRES_INVESTIGATOR_PASSWORD",
    "gateway_service": "POSTGRES_GATEWAY_PASSWORD",
}
CHECKPOINT_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
)


def password_statements(env: Mapping[str, str]) -> str:
    refuse_placeholders(env, *ROLES.values())
    lines = []
    for role, variable in ROLES.items():
        if not env.get(variable):
            raise ValueError(f"{variable} is not set; run `make env`")
        quoted = env[variable].replace("'", "''")
        lines.append(f"ALTER ROLE {role} LOGIN PASSWORD '{quoted}';")
    return "\n".join(lines) + "\n"


def owner_statements() -> str:
    return "".join(
        f"ALTER TABLE public.{table} OWNER TO investigator_service;\n"
        for table in CHECKPOINT_TABLES
    )


def _dsn(env: Mapping[str, str], user: str, password: str) -> str:
    return make_conninfo(
        host=env.get("POSTGRES_HOST") or "127.0.0.1",
        port=env.get("POSTGRES_PORT") or "5432",
        dbname=env.get("POSTGRES_DB") or "sentinel",
        user=user,
        password=password,
        connect_timeout=10,
    )


def role_dsn(env: Mapping[str, str], role: str) -> str:
    return _dsn(env, role, env.get(ROLES[role], ""))


def cannot_log_in(
    env: Mapping[str, str], connect: Callable[..., Any] = psycopg.connect
) -> list[str]:
    """The service roles that cannot connect with the password in .env."""
    failed = []
    for role, variable in ROLES.items():
        if not env.get(variable):
            failed.append(role)
            continue
        try:
            connect(role_dsn(env, role)).close()
        except psycopg.OperationalError:
            failed.append(role)
    return failed


def setup_checkpoints(env: Mapping[str, str]) -> None:
    owner = _dsn(env, env["POSTGRES_USER"], env["POSTGRES_PASSWORD"])
    with psycopg.connect(owner, autocommit=True, row_factory=dict_row) as conn:
        PostgresSaver(conn).setup()


def run_psql(env: Mapping[str, str], sql: str) -> None:
    result = subprocess.run(
        [
            *("docker", "compose", "exec", "-T", "postgres", "psql"),
            *("-U", env["POSTGRES_USER"], "-d", env["POSTGRES_DB"]),
            *("-v", "ON_ERROR_STOP=1", "-X", "-q", "-f", "-"),
        ],
        cwd=ROOT,
        input=sql,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        # psql quotes the failing line, which may hold a password.
        errors = result.stderr
        for variable in ROLES.values():
            if value := env.get(variable):
                errors = errors.replace(value.replace("'", "''"), "***")
        sys.stderr.write(errors)
        raise SystemExit(f"psql failed (exit {result.returncode})")


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    env = read_env()
    try:
        passwords = password_statements(env)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    run_psql(env, passwords)
    setup_checkpoints(env)
    run_psql(env, owner_statements())
    print(f"Postgres roles ready: {', '.join(ROLES)} (passwords are in .env)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
