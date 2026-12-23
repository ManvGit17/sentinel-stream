from __future__ import annotations

import pytest
from sentinel_ml.logs import prepare

pytestmark = pytest.mark.ml


def test_parse_bgl_strips_label_and_header() -> None:
    lines = [
        "- 100 2005.06.03 N 2005-06-03-15.42.50 N RAS KERNEL INFO ok\n",
        "APPREAD 200 2005.06.03 N 2005-06-03-15.42.50 N RAS APP FATAL bad\n",
        "garbage\n",
    ]
    assert list(prepare.parse_bgl(lines)) == [
        (100, "RAS KERNEL INFO ok", 0),
        (200, "RAS APP FATAL bad", 1),
    ]


def test_split_bounds_are_chronological() -> None:
    assert prepare.split_bounds(list(range(100, 0, -1))) == (61, 81)


def test_aggregation_counts_and_drops_conflicts() -> None:
    rows = [
        ("train", "a", 0),
        ("train", "a", 0),
        ("train", "b", 0),
        ("train", "b", 1),
        ("test", "b", 1),  # the same message in another split is not a conflict
    ]
    parts, dropped = prepare.aggregate(rows)
    assert parts["train"] == [{"message": "a", "label": 0, "count": 2}]
    assert parts["test"] == [{"message": "b", "label": 1, "count": 1}]
    assert parts["val"] == []
    assert dropped == {"messages": 1, "lines": 2}


def test_token_length_rule() -> None:
    assert prepare.max_length_for([10] * 99 + [500]) == (10, 64)
    assert prepare.max_length_for([64] * 100) == (64, 64)
    assert prepare.max_length_for([65] * 100) == (65, 128)
