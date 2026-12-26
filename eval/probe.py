"""Is ClickHouse still storing what reaches Kafka? (Its Kafka consumers once stopped silently.)

First checks that ClickHouse's consumer groups have members (eval/groups.py), then publishes
one contract-valid alert to alerts.scored and waits for it in sentinel.alerts_scored.
Harnesses call `ingestion_check` before a run and record the result. They do not restart anything.
"""

from __future__ import annotations

import sys
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from investigator.clickhouse import _connect
from investigator.config import Config, load_environment
from sentinel_common.contracts import validator
from sentinel_common.kafka.producer import JsonProducer, make_producer

from eval.groups import CLICKHOUSE_GROUPS, Group, not_consuming, read_groups

TIMEOUT_S = 30.0
PROBE_ADDRESS = "10.255.255.254"


def probe_alert(now: datetime) -> dict[str, Any]:
    message: dict[str, Any] = {
        "event_id": str(uuid.uuid4()),
        "ts": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "source": "eval.probe",
        "schema_version": "1.0",
        "source_event_id": str(uuid.uuid4()),
        "kind": "flow",
        "src_ip": PROBE_ADDRESS,
        "dst_ip": None,
        "host": None,
        "score": 0.0,
        "label": "anomaly",
        "model_version": "probe@1",
        "top_features": [],
    }
    validator("alerts.scored").validate(message)
    return message


def ingestion_check(
    cfg: Config, groups: Callable[[], Mapping[str, Group]] = read_groups
) -> dict[str, Any]:
    """ClickHouse's consumer groups have members, and an alert makes it into the table."""
    if missing := not_consuming(groups(), CLICKHOUSE_GROUPS):
        return {"ok": False, "reason": " ".join(missing)}
    message = probe_alert(datetime.now(UTC))
    producer = JsonProducer(make_producer(cfg.kafka_bootstrap, "eval-probe"))
    started = time.monotonic()
    producer.send("alerts.scored", PROBE_ADDRESS, message)
    if producer.flush(15) or producer.take_errors():
        return {"ok": False, "reason": "the probe was not delivered to Kafka"}
    client = _connect(cfg, cfg.clickhouse_user, cfg.clickhouse_password)
    try:
        while time.monotonic() - started < TIMEOUT_S:
            found = client.query(
                "SELECT count() FROM alerts_scored WHERE event_id = {id:UUID}",
                parameters={"id": message["event_id"]},
            ).result_rows[0][0]
            if found:
                return {"ok": True, "seconds": round(time.monotonic() - started, 1)}
            time.sleep(1)
    finally:
        client.close()
    return {"ok": False, "reason": f"not in ClickHouse after {TIMEOUT_S:.0f} s"}


def require_ingestion(cfg: Config) -> dict[str, Any]:
    result = ingestion_check(cfg)
    if not result["ok"]:
        raise SystemExit(f"ClickHouse ingestion check failed: {result['reason']}. Stopping.")
    return result


if __name__ == "__main__":
    load_environment()
    outcome = ingestion_check(Config.from_env())
    print(outcome)
    sys.exit(0 if outcome["ok"] else 1)
