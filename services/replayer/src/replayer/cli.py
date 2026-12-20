"""`uv run replayer ...`: replay CIC-IDS2017 flows and Loghub logs into raw.flows / raw.logs."""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sentinel_common.http import start_ops_server
from sentinel_common.kafka.producer import JsonProducer, make_producer
from sentinel_common.logging import configure_logging
from sentinel_common.settings import Settings

from replayer.publish import ReplayOptions, Stream, replay
from replayer.ratelimit import TokenBucket
from replayer.sources.flows import read_flows
from replayer.sources.logs import ReadStats, read_bgl, read_openssh

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h)$")


def parse_duration(text: str) -> timedelta:
    """'30s', '5m', '1h'."""
    match = _DURATION.match(text)
    if not match:
        raise argparse.ArgumentTypeError(f"expected a duration like 30s, 5m or 1h, got {text!r}")
    return timedelta(seconds=float(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2]])


def parse_time(text: str) -> datetime:
    """ISO 8601; a time without a zone is UTC."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def build_parser(settings: Settings) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="replayer", description=__doc__)
    parser.add_argument("--flows", nargs="+", type=Path, help="CIC-IDS2017 CSV files")
    parser.add_argument("--bgl", type=Path, help="Loghub BGL.log")
    parser.add_argument("--ssh", type=Path, help="Loghub SSH.log")
    parser.add_argument("--ssh-year", type=int, default=2017, help="OpenSSH lines have no year")
    parser.add_argument("--flow-start", type=parse_time, help="dataset time, ISO 8601")
    parser.add_argument("--log-start", type=parse_time, help="BGL time (and OpenSSH by default)")
    parser.add_argument("--ssh-start", type=parse_time, help="OpenSSH time, if not --log-start")
    parser.add_argument("--duration", type=parse_duration, default="1h", help="of dataset time")
    parser.add_argument("--speed", type=float, default=60.0)
    parser.add_argument("--eps-cap", type=float, default=2000.0, help="ceiling, events/s")
    parser.add_argument("--jitter", type=float, default=0.0, help="share of events delivered late")
    parser.add_argument("--max-delay", type=parse_duration, default="30s")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--run-id", default=None, help="default: a new uuid4")
    parser.add_argument("--bootstrap", default=settings.kafka_bootstrap)
    parser.add_argument("--metrics-port", type=int, default=settings.metrics_port)
    parser.add_argument("--validate-sample", type=float, default=0.01)
    parser.add_argument("--dry-run", action="store_true", help="build messages, send nothing")
    parser.add_argument("--summary-out", type=Path, help="also write the JSON summary here")
    return parser


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    parser = build_parser(settings)
    args = parser.parse_args(argv)
    ssh_start = args.ssh_start or args.log_start
    if not (args.flows or args.bgl or args.ssh):
        parser.error("give at least one of --flows, --bgl, --ssh")
    if args.flows and not args.flow_start:
        parser.error("--flows needs --flow-start")
    if args.bgl and not args.log_start:
        parser.error("--bgl needs --log-start")
    if args.ssh and not ssh_start:
        parser.error("--ssh needs --ssh-start or --log-start")
    if args.speed <= 0:
        parser.error("--speed must be positive")
    for path in [*(args.flows or []), args.bgl, args.ssh]:
        if path and not path.is_file():
            parser.error(f"no such file: {path}")

    configure_logging("replayer", settings.log_level)
    stats = ReadStats()
    streams = []
    if args.flows:
        end = args.flow_start + args.duration
        streams.append(Stream(args.flow_start, read_flows(args.flows, args.flow_start, end)))
    if args.bgl:
        end = args.log_start + args.duration
        streams.append(Stream(args.log_start, read_bgl(args.bgl, args.log_start, end, stats)))
    if args.ssh:
        end = ssh_start + args.duration
        records = read_openssh(args.ssh, ssh_start, end, args.ssh_year, stats)
        streams.append(Stream(ssh_start, records))

    options = ReplayOptions(
        run_id=args.run_id or str(uuid.uuid4()),
        duration=args.duration,
        speed=args.speed,
        jitter=args.jitter,
        max_delay=args.max_delay,
        seed=args.seed,
        validate_sample=args.validate_sample,
    )
    producer = None
    if not args.dry_run:
        if args.metrics_port:
            start_ops_server(args.metrics_port)
        producer = JsonProducer(make_producer(args.bootstrap, "replayer"))
    bucket = TokenBucket(args.eps_cap, burst=max(1, int(args.eps_cap / 10)))
    summary = replay(streams, options, producer=producer, bucket=bucket, stats=stats)

    text = json.dumps(summary, indent=2)
    print(text)
    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(text + "\n", encoding="utf-8", newline="\n")
    return 1 if summary["undelivered"] or summary["produce_errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
