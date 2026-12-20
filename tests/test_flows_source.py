from datetime import UTC, datetime
from pathlib import Path

from replayer.envelope import flow_message
from replayer.sources.cic_columns import COLUMN_MAP
from replayer.sources.flows import FlowRecord, read_flows
from sentinel_common.contracts import validator

FIXTURE = Path(__file__).parent / "fixtures" / "cic_sample.csv"
START = datetime(2017, 7, 4, 12, tzinfo=UTC)
END = datetime(2017, 7, 4, 13, tzinfo=UTC)


def _read() -> list[FlowRecord]:
    return list(read_flows([FIXTURE], START, END))


def test_window_filter_and_time_order() -> None:
    records = _read()
    assert [r.src_port for r in records] == [50005, 50002, 50004, 50001]
    assert [r.row_index for r in records] == [4, 1, 3, 0]
    assert records[0].orig_ts == datetime(2017, 7, 4, 12, 0, 5, tzinfo=UTC)


def test_non_finite_values_become_null() -> None:
    features = _read()[1].features
    assert features["flow_bytes_s"] is None
    assert features["flow_packets_s"] is None
    assert features["flow_duration"] == 200.0
    assert set(features) == set(COLUMN_MAP.values())


def test_attempted_label_maps_to_the_attack_and_keeps_the_category() -> None:
    record = _read()[2]
    assert record.gt_label == "FTP-Patator"
    assert record.features["attempted_category"] == 2.0


def test_every_message_matches_the_contract() -> None:
    for record in _read():
        validator("raw.flows").validate(flow_message(record, "run", START))
