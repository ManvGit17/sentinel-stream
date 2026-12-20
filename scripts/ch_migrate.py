"""Apply infra/clickhouse/migrations/*.sql in order (`make ch-migrate`). Safe to run twice.

Runs clickhouse-client inside the `clickhouse` container. Credentials come from .env and are never
printed.
"""

from __future__ import annotations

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


def main() -> int:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        query(path.read_text(encoding="utf-8"))
        print(f"applied {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
