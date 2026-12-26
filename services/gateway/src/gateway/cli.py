"""`gateway` and `gateway-users`.

python -m gateway.cli gateway [--reload]
python -m gateway.cli gateway-users
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence

import uvicorn
from psycopg_pool import AsyncConnectionPool
from sentinel_common.logging import configure_logging

from gateway.config import Config, load_environment
from gateway.db import PgStore
from gateway.users import seed

# psycopg's async mode needs a selector loop; Windows defaults to the proactor loop.
LOOP = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"


async def seed_users(config: Config) -> list[str]:
    async with AsyncConnectionPool(
        config.postgres_dsn, min_size=1, max_size=1, kwargs={"autocommit": True}, open=False
    ) as pool:
        await pool.wait(timeout=15)
        return await seed(PgStore(pool), os.environ)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gateway")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("gateway")
    serve.add_argument("--reload", action="store_true")
    commands.add_parser("gateway-users")
    args = parser.parse_args(argv)
    load_environment()
    if args.command == "gateway" and args.reload:
        os.environ["GATEWAY_DOCS"] = "true"  # the development server serves /docs
    try:
        config = Config.from_env()
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.command == "gateway-users":
        factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
        try:
            names = asyncio.run(seed_users(config), loop_factory=factory)
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(f"users ready: {', '.join(names)} (passwords are in .env)")
        return 0
    configure_logging("gateway", os.environ.get("LOG_LEVEL") or "INFO")
    uvicorn.run(
        "gateway.app:build_app",
        factory=True,
        host=config.host,
        port=config.port,
        loop=LOOP,
        reload=args.reload,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=5,  # open event streams would otherwise hold the shutdown
    )
    return 0


def main_gateway() -> int:
    return main(["gateway", *sys.argv[1:]])


if __name__ == "__main__":
    sys.exit(main())
