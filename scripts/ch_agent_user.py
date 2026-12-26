"""Create a read-only ClickHouse user from .env (`make ch-agent-user`, `make ch-gateway-user`).

Safe to run twice. Needs `make ch-migrate` first (the profile and the role). The password goes
to clickhouse-client on stdin and is never printed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from scripts.ch_migrate import query, read_env


@dataclass(frozen=True)
class ReadOnlyUser:
    name: str
    profile: str
    role: str
    password_variable: str


USERS = {
    "agent": ReadOnlyUser(
        "agent_ro", "agent_ro_profile", "agent_ro_role", "CLICKHOUSE_AGENT_PASSWORD"
    ),
    "gateway": ReadOnlyUser(
        "gateway_ro", "gateway_ro_profile", "gateway_ro_role", "CLICKHOUSE_GATEWAY_PASSWORD"
    ),
}


def statements(user: ReadOnlyUser, password: str) -> str:
    quoted = password.replace("\\", "\\\\").replace("'", "\\'")
    return f"""
CREATE USER IF NOT EXISTS {user.name} IDENTIFIED WITH sha256_password BY '{quoted}';
ALTER USER {user.name} IDENTIFIED WITH sha256_password BY '{quoted}'
    SETTINGS PROFILE '{user.profile}';
GRANT {user.role} TO {user.name};
SET DEFAULT ROLE {user.role} TO {user.name};
"""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--user", choices=sorted(USERS), default="agent")
    user = USERS[parser.parse_args(argv).user]
    password = read_env().get(user.password_variable)
    if not password:
        raise SystemExit(f"{user.password_variable} is not set; run `make env`")
    query(statements(user, password))
    print(f"ClickHouse user {user.name} is ready (read-only, role {user.role})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
