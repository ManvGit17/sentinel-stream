from __future__ import annotations

import pytest

from eval.footprint.measure import (
    parse_mem_usage,
    parse_ps,
    parse_size,
    render_report,
    stand_in_served,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("512MiB", 512 * 1024**2), ("1.5GiB", int(1.5 * 1024**3)), ("900kB", 900_000), ("0B", 0)],
)
def test_parse_size(text: str, expected: int) -> None:
    assert parse_size(text) == expected


def test_parse_mem_usage_takes_the_used_side() -> None:
    assert parse_mem_usage("123.5MiB / 900MiB") == int(123.5 * 1024**2)


def test_parse_size_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="cannot parse"):
        parse_size("lots")


def test_parse_ps_accepts_lines_or_array() -> None:
    lines = '{"Service": "redis", "Name": "a"}\n{"Service": "kafka", "Name": "b"}\n'
    array = '[{"Service": "redis", "Name": "a"}]'
    assert [r["Service"] for r in parse_ps(lines)] == ["redis", "kafka"]
    assert parse_ps(array)[0]["Service"] == "redis"
    assert parse_ps("") == []


def result(**extra: object) -> dict[str, object]:
    return {
        "profiles": ["app"],
        "measured_at": "2026-12-25T00:00:00Z",
        "command": "make footprint PROFILE=app",
        "settle_s": 1,
        "samples": 1,
        "interval_s": 1,
        "docker_version": "1",
        "vm_mem_bytes": 1024**3,
        "containers": [],
        "total_bytes": 0,
        "total_limit_bytes": 0,
        **extra,
    }


def test_stand_in_models_are_read_from_the_serving_version_only() -> None:
    served = 'model_info{model="dryrun-flow-clf",version="3"} 1.0\n'
    replaced = 'model_info{model="dryrun-flow-clf",version="3"} 0.0\n'
    trained = 'model_info{model="flow-clf",version="4"} 1.0\n'
    assert stand_in_served([served]) is True
    assert stand_in_served([replaced + trained]) is False
    assert stand_in_served([]) is None


def test_the_report_labels_scorer_rows_measured_with_stand_ins() -> None:
    assert "stand-in models" in render_report([result()])
    assert "stand-in models" in render_report([result(stand_in_models=True)])
    assert "stand-in" not in render_report([result(stand_in_models=False)])
    assert "not recorded" in render_report([result(stand_in_models=None)])
