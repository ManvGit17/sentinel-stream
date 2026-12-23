from __future__ import annotations

from datetime import datetime, timedelta

import polars as pl
import pytest
from sentinel_ml.flows import labels, prepare

pytestmark = pytest.mark.ml

START = datetime(2017, 7, 4, 12, 0)


def flows(classes: dict[str, int], day: str = "monday") -> pl.DataFrame:
    """`classes` maps class name to row count. Every feature equals the row number, except one."""
    names = [name for name, count in classes.items() for _ in range(count)]
    n = len(names)
    columns: dict[str, object] = {
        name: pl.Series(name, range(n), dtype=pl.Float32) for name in prepare.FEATURES
    }
    columns["bwd_urg_flags"] = pl.Series([0.0] * n, dtype=pl.Float32)
    return pl.DataFrame(
        {
            "row": range(n),
            "ts": [START + timedelta(seconds=i) for i in range(n)],
            "class": names,
            "day": [day] * n,
            **columns,
        }
    )


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("BENIGN", "BENIGN"),
        ("Portscan", "PortScan"),
        ("Infiltration - Portscan", "PortScan"),
        ("Infiltration - Portscan - Attempted", "PortScan"),
        ("Web Attack - XSS", "WebAttack"),
        ("Web Attack - SQL Injection - Attempted", "WebAttack"),
        ("DoS Slowloris - Attempted", "DoS Slowloris"),
        ("Infiltration", "Infiltration"),
        ("Heartbleed", "Heartbleed"),
    ],
)
def test_class_map(label: str, expected: str) -> None:
    assert labels.to_class(label) == expected


def test_unknown_label_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown"):
        labels.to_class("Ransomware")


def test_rare_and_held_out_sets() -> None:
    assert {"Heartbleed", "Infiltration"} == labels.RARE_CLASSES
    assert labels.HELD_OUT == ("DoS Slowloris", "DoS Slowhttptest")
    assert not labels.RARE_CLASSES & set(labels.CLASSES)
    assert set(labels.HELD_OUT) <= set(labels.CLASSES)
    assert labels.CLASSES[0] == "BENIGN"


def test_leaky_and_identifier_columns_are_not_features() -> None:
    assert "attempted_category" not in prepare.FEATURES
    assert not {"src_ip", "dst_ip", "src_port", "ts"} & set(prepare.FEATURES)
    assert {"dst_port", "protocol"} <= set(prepare.FEATURES)


def test_dedupe_keeps_the_first_in_time_and_respects_class() -> None:
    base = flows({"BENIGN": 1})
    later = base.with_columns(pl.col("ts") + timedelta(hours=1), pl.col("row") + 1)
    other_class = later.with_columns(pl.lit("DDoS").alias("class"), pl.col("row") + 1)
    kept = prepare.dedupe(pl.concat([later, other_class, base]))
    assert kept.sort("class").select("class", "row").rows() == [("BENIGN", 0), ("DDoS", 2)]


def test_temporal_split_per_day_and_class() -> None:
    frame = pl.concat(
        [
            flows({"BENIGN": 101, "DDoS": 10, "Heartbleed": 3}),
            flows({"BENIGN": 50}, day="tuesday"),
        ]
    )
    split = prepare.temporal_split(frame.sample(fraction=1.0, shuffle=True, seed=1))
    assert split.height == frame.height
    assert split.select("day", "row").is_duplicated().sum() == 0  # no event in two splits
    for (day, name), group in split.group_by("day", "class"):
        counts = dict(group.group_by("split").len().iter_rows())
        if name == "Heartbleed":
            assert counts == {"test": 3}
            continue
        for part, share in (("train", 0.6), ("val", 0.2), ("test", 0.2)):
            assert abs(counts[part] - share * group.height) <= 1, (day, name, part)
        times = {s: g["ts"].to_list() for (s,), g in group.group_by("split")}
        assert max(times["train"]) < min(times["val"])  # order is preserved
        assert max(times["val"]) < min(times["test"])


def test_constant_features_are_found() -> None:
    assert prepare.constant_features(flows({"BENIGN": 5})) == ["bwd_urg_flags"]


def test_dry_sample_keeps_rare_groups() -> None:
    frame = flows({"BENIGN": 10_000, "DDoS": 40, "Botnet": 5})
    sample = prepare.dry_sample(frame, ["day", "class"])
    counts = dict(sample.group_by("class").len().iter_rows())
    assert counts == {"BENIGN": 100, "DDoS": 30, "Botnet": 5}
