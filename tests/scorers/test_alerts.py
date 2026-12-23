from __future__ import annotations

from pathlib import Path

import pytest
from scorers import alerts
from sentinel_common.contracts import validator

from tests.scorers.stubs import FakeProducer, load_flow, load_log, raw_flow, raw_log, record
from tests.scorers.test_flows import run as run_flows
from tests.scorers.test_logs import run as run_logs


def test_every_alert_kind_validates_against_the_contract(
    flow_dirs: tuple[Path, Path], log_dir: Path
) -> None:
    flow_models, log_model = load_flow(*flow_dirs), load_log(log_dir)
    sent: list[FakeProducer] = [
        run_flows(
            flow_models, [raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0})]
        ),
        run_flows(
            flow_models, [raw_flow(features={"f_a": 0.0, "f_b": 0.0, "f_c": 9.0, "f_d": 0.0})]
        ),
        run_logs(log_model, [raw_log("fatal error 1")]),
    ]
    bodies = [s[2] for producer in sent for s in producer.sent]
    assert {b["kind"] for b in bodies} == {"flow", "log"} and len(bodies) == 3
    for body in bodies:
        validator("alerts.scored").validate(body)


def test_the_alert_id_is_deterministic_and_depends_on_the_model() -> None:
    first = alerts.alert_event_id("11111111-1111-4111-8111-111111111111", "flow-clf@1")
    assert first == alerts.alert_event_id("11111111-1111-4111-8111-111111111111", "flow-clf@1")
    assert first != alerts.alert_event_id("11111111-1111-4111-8111-111111111111", "flow-clf@2")


def test_the_key_is_the_source_ip_else_the_host() -> None:
    assert alerts.alert_key("10.0.0.5", "h") == "10.0.0.5"
    assert alerts.alert_key(None, "R02-M1") == "R02-M1"
    with pytest.raises(ValueError, match="src_ip or a host"):
        alerts.alert_key(None, None)


def test_a_redelivered_event_gives_the_same_alert(flow_dirs: tuple[Path, Path]) -> None:
    models = load_flow(*flow_dirs)
    message = raw_flow(features={"f_a": 5.0, "f_b": 0.0, "f_c": 0.0, "f_d": 0.0})
    one, two = run_flows(models, [message]), run_flows(models, [message])
    assert one.sent[0][2]["event_id"] == two.sent[0][2]["event_id"]
    assert record(message).value == message
