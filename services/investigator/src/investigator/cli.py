"""`agent-service` and the operator commands.

python -m investigator.cli service|status|llm-batches|llm-submit|decide|push-prompts
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from psycopg_pool import ConnectionPool
from sentinel_common.llm_exchange import SUBAGENT_MODELS, jsonl_line, read_jsonl, write_jsonl
from sentinel_common.logging import configure_logging
from sentinel_common.settings import Settings

from investigator.config import Config, load_environment
from investigator.exchange_pg import PgExchange
from investigator.llm import submit_answer
from investigator.store import PgStore

BATCH_SIZE = 20


def _pool(config: Config) -> ConnectionPool:
    pool = ConnectionPool(
        config.postgres_dsn, min_size=1, max_size=2, kwargs={"autocommit": True}, open=True
    )
    pool.wait(timeout=15)
    return pool


def write_batches(exchange: PgExchange, directory: Path, size: int) -> list[Path]:
    """Replace the batch files with the open requests, one model per file."""
    directory.mkdir(parents=True, exist_ok=True)
    for old in directory.glob("batch_*.jsonl"):
        old.unlink()
    by_model: dict[str, list[dict[str, object]]] = {}
    for record in exchange.open_records():
        by_model.setdefault(str(record.body["model"]), []).append(
            {
                "id": record.request_id,
                "role": record.role,
                "purpose": record.node,
                "incident_id": record.incident_id,
                "body": record.body,
            }
        )
    paths: list[Path] = []
    for model in sorted(by_model):
        requests = by_model[model]
        for start in range(0, len(requests), size):
            path = directory / f"batch_{len(paths) + 1:04d}_{model}.jsonl"
            write_jsonl(path, requests[start : start + size])
            paths.append(path)
    return paths


def subagent_for(path: Path) -> str:
    model = path.stem.split("_", 2)[2]
    return SUBAGENT_MODELS.get(model, f"no mapping for {model}")


def record_round(directory: Path, paths: list[Path]) -> None:
    """Note one round (the requests that were handed out), so the reports can count rounds."""
    ids = [r["id"] for path in paths for r in read_jsonl(path)]
    if not ids:
        return
    entry = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "ids": ids}
    with (directory / "rounds.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(jsonl_line(entry))


def status(config: Config, pool: ConnectionPool) -> None:
    store, exchange = PgStore(pool), PgExchange(pool)
    with pool.connection() as conn:
        counts = conn.execute(
            "SELECT status, count(*) FROM investigator.incidents GROUP BY status ORDER BY status"
        ).fetchall()
    print("incidents: " + (", ".join(f"{s}={n}" for s, n in counts) or "none"))
    open_requests = Counter(r.role for r in exchange.open_records())
    print(f"model requests waiting: {sum(open_requests.values())} {dict(open_requests)}")
    for row in store.with_status("awaiting_approval"):
        print(f"awaiting approval: incident {row.incident_id} revision {row.revision}")
        decided = {str(d["proposal_id"]) for d in store.decisions(row.incident_id)}
        for p in store.proposals(row.incident_id, row.revision):
            if p["gate_allowed"] and str(p["proposal_id"]) not in decided:
                print(f"  {p['proposal_id']}  {p['action_type']} {p['target']}")


def push_prompt_versions(config: Config, *, candidate: bool) -> int:
    """Send the prompt files to Langfuse. Without its keys this is a skip, not a failure."""
    from investigator.prompts import CANDIDATE_LABEL, LABEL, push_candidates, push_prompts
    from investigator.tracing import Tracer

    tracer = Tracer.from_env()
    if tracer.client is None:
        print(
            "skipped: LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are not both set in .env. "
            "Nothing was pushed; the service uses the local prompt files."
        )
        return 0
    push = push_candidates if candidate else push_prompts
    print(f"label: {CANDIDATE_LABEL if candidate else LABEL}")
    for name, outcome in push(config.prompts_dir, tracer.client).items():
        print(f"{name}: {outcome}")
    tracer.flush()
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="investigator")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("service")
    commands.add_parser("status")
    batches = commands.add_parser("llm-batches")
    batches.add_argument("--size", type=int, default=BATCH_SIZE)
    submit = commands.add_parser("llm-submit")
    submit.add_argument("answers", type=Path)
    decide = commands.add_parser("decide")
    decide.add_argument("--incident", required=True)
    decide.add_argument("--proposal", required=True)
    decide.add_argument("--decision", required=True, choices=["approved", "rejected"])
    decide.add_argument("--analyst", required=True)
    push = commands.add_parser("push-prompts")
    push.add_argument(
        "--candidate", action="store_true", help="push the v2 prompts, labelled candidate"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    load_environment()
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")
    if args.command == "service":
        return main_service()
    config = Config.from_env()
    if args.command == "push-prompts":
        return push_prompt_versions(config, candidate=args.candidate)

    pool = _pool(config)
    try:
        if args.command == "status":
            status(config, pool)
        elif args.command == "llm-batches":
            paths = write_batches(PgExchange(pool), config.exchange_dir, args.size)
            record_round(config.exchange_dir, paths)
            for path in paths:
                print(f"{path}  (subagent model: {subagent_for(path)})")
            if not paths:
                print("no pending requests")
        elif args.command == "llm-submit":
            exchange = PgExchange(pool)
            accepted, rejected = 0, 0
            for answer in read_jsonl(args.answers):
                ok, reasons = submit_answer(exchange, answer)
                accepted += ok
                rejected += not ok
                if not ok:
                    print(f"  {answer.get('id')}: {'; '.join(reasons)}")
            print(f"accepted {accepted}, rejected {rejected}")
            return 1 if rejected else 0
        else:
            row = PgStore(pool).add_decision(
                args.incident, args.proposal, args.decision, args.analyst
            )
            print(f"{row['decision']} {row['proposal_id']} by {row['analyst']}")
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        pool.close()
    return 0


def main_service() -> int:
    load_environment()
    settings = Settings.from_env()
    configure_logging("agent-service", settings.log_level)
    from investigator.service import serve

    serve(Config.from_env())
    return 0


if __name__ == "__main__":
    sys.exit(main())
