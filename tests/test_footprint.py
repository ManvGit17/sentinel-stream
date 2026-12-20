from __future__ import annotations

import pytest

from eval.footprint.measure import parse_mem_usage, parse_ps, parse_size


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
