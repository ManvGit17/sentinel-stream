from __future__ import annotations

from pathlib import Path

import pytest

from eval.rag.review_gold import expand_ids, save_gold
from eval.rag.run_eval import (
    CATEGORY_COUNTS,
    flag_question,
    load_gold,
    reranker_rule,
    validate_gold,
)


def test_gold_file_is_well_formed() -> None:
    entries = load_gold()
    assert validate_gold(entries) == []
    assert len(entries) == sum(CATEGORY_COUNTS.values()) == 60


def test_validation_catches_bad_entries() -> None:
    entries = load_gold()
    entries[0] = {**entries[0], "relevant": ["T1046"], "verified": "no", "filter": {"x": "y"}}
    problems = "\n".join(validate_gold(entries))
    assert "bad doc id T1046" in problems
    assert "verified must be a boolean" in problems
    assert "bad filter" in problems


def test_flags_ids_and_title_words() -> None:
    title = "T1110.001 Password Guessing (sub-technique of T1110 Brute Force)"
    flags = flag_question("Is T1110.001 a forced login?", "attack:T1110.001", title)
    assert flags == ["T1110.001"]
    assert flag_question("Many passwords", "attack:T1110.001", title) == ["password"]
    assert flag_question("The technique of the day", "attack:T1110.001", title) == []


def test_reranker_rule() -> None:
    assert reranker_rule([1.0] * 10, [1.0] * 10)["chosen"] == "minilm"
    assert reranker_rule([1.0] * 11, [0.0] + [1.0] * 10)["chosen"] == "minilm"  # one question
    assert reranker_rule([1.0] * 60, [0.0] * 10 + [1.0] * 50)["chosen"] == "bge"


def test_marking_ids(tmp_path: Path) -> None:
    known = [f"g{n:03d}" for n in range(1, 13)]
    assert expand_ids("g001,g004-g006", known) == ["g001", "g004", "g005", "g006"]
    for bad in ("g099", "g006-g004"):
        with pytest.raises(ValueError, match=r"unknown|backward"):
            expand_ids(bad, known)
    entries = load_gold()
    save_gold(entries, tmp_path / "gold.jsonl")
    assert load_gold(tmp_path / "gold.jsonl") == entries
    assert list(load_gold(tmp_path / "gold.jsonl")[0]) == list(entries[0])
