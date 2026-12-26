"""Apply infra/clickhouse/migrations/*.sql in order (`make ch-migrate`). Safe to run twice.

A file may carry one `-- only-if: <SELECT count() ...>` line, for changes that have no IF NOT
EXISTS form (dropping and recreating a table). It runs only while that query returns more than 0.
Runs clickhouse-client inside the `clickhouse` container. Credentials come from .env and are never
printed.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "infra" / "clickhouse" / "migrations"


def read_env(path: Path = ROOT / ".env") -> dict[str, str]:
    if not path.exists():
        raise SystemExit(".env is missing; run `make env`")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#"):
            values[name.strip()] = value.strip()
    return values


def query(sql: str) -> str:
    """Run SQL (one or more statements) and return clickhouse-client's output."""
    env = read_env()
    result = subprocess.run(
        [
            *("docker", "compose", "exec", "-T", "clickhouse", "clickhouse-client"),
            *("--user", env["CLICKHOUSE_USER"], "--password", env["CLICKHOUSE_PASSWORD"]),
            "--multiquery",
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
        raise SystemExit(f"clickhouse-client failed (exit {result.returncode})")
    return result.stdout


def guard(sql: str) -> str | None:
    """The `-- only-if:` query of a migration, or None if it always runs."""
    match = re.search(r"^-- only-if: (.+)$", sql, re.MULTILINE)
    return match[1].strip() if match else None


def main() -> int:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        condition = guard(sql)
        if condition and query(condition).strip() == "0":
            print(f"skipped {path.name} (nothing to change)")
            continue
        query(sql)
        print(f"applied {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
