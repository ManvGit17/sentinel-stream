"""Apply infra/postgres/migrations/*.sql once each, in order (`make pg-migrate`).

Runs psql inside the `postgres` container; applied files are recorded in
investigator.schema_migrations. Credentials come from .env and are never printed.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.ch_migrate import read_env

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "infra" / "postgres" / "migrations"
TRACKING = """
CREATE SCHEMA IF NOT EXISTS investigator;
CREATE TABLE IF NOT EXISTS investigator.schema_migrations (
    name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now()
);
"""


def psql(sql: str) -> str:
    env = read_env()
    result = subprocess.run(
        [
            *("docker", "compose", "exec", "-T", "postgres", "psql"),
            *("-U", env["POSTGRES_USER"], "-d", env["POSTGRES_DB"]),
            *("-v", "ON_ERROR_STOP=1", "-X", "-q", "-t", "-A", "-f", "-"),
        ],
        cwd=ROOT,
        input=sql,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        raise SystemExit(f"psql failed (exit {result.returncode})")
    return result.stdout


def main() -> int:
    psql(TRACKING)
    applied = set(psql("SELECT name FROM investigator.schema_migrations;").split())
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name in applied:
            print(f"already applied {path.name}")
            continue
        record = f"\nINSERT INTO investigator.schema_migrations (name) VALUES ('{path.name}');\n"
        # One transaction: the file and its record are applied together or not at all.
        psql(f"BEGIN;\n{path.read_text(encoding='utf-8')}{record}COMMIT;\n")
        print(f"applied {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
