"""The judge sees the report and the case, never who wrote the report."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from eval.agents import cases, judge

OUTPUT: dict[str, Any] = {
    "verdict": "benign",
    "severity": "low",
    "techniques": [],
    "report_md": "report text",
    "citations": [{"evidence_id": "e1", "claim": "c", "evidence_text": "t"}],
    "proposals": [
        {
            "action_type": "open_ticket",
            "target": "x",
            "rationale": "r",
            "allowed": True,
            "reason": "",
        }
    ],
    "models": {"analyst": "claude-sonnet-5-6"},
    "prompt_versions": {"analyst": "local-v2"},
    "run": "B-v2",
    "trace_id": "abc",
}


def test_the_request_is_blind() -> None:
    body = judge.judge_body(cases.load_cases()[0], OUTPUT)
    assert body["model"] == judge.JUDGE_MODEL
    sent = str(body["messages"])
    for hidden in ("claude-", "local-v2", "B-v2", "prompt_versions", "trace_id"):
        assert hidden not in sent
    assert "report text" in sent


def test_scores_are_one_to_five_and_nothing_else() -> None:
    good = dict.fromkeys(judge.CRITERIA, 3) | {"comment": "fine"}
    assert judge.JudgeScore.model_validate(good).grounding == 3
    for bad in ({"grounding": 6}, {"clarity": 0}, {"extra": 1}):
        with pytest.raises(ValidationError):
            judge.JudgeScore.model_validate(good | bad)
