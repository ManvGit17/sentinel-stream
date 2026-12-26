"""Each schema takes a good answer and refuses a bad one."""

from __future__ import annotations

from typing import Any

import pytest
from investigator.schemas import ResponsePlan, SqlPlan, TriageResult, Verdict
from pydantic import BaseModel, ValidationError

from tests.investigator.fakes import ANSWERS

MODELS: dict[str, type[BaseModel]] = {
    "triage": TriageResult,
    "investigator": SqlPlan,
    "analyst": Verdict,
    "responder": ResponsePlan,
}
BAD: dict[str, dict[str, Any]] = {
    "triage": {"priority_hint": "urgent"},
    "investigator": {"queries": []},
    "analyst": {"techniques": ["TA0001"]},
    "responder": {"proposals": [{"action_type": "reboot", "target": "a", "rationale": "b",
                                 "evidence_id": "c"}]},
}  # fmt: skip


@pytest.mark.parametrize("node", sorted(MODELS))
def test_accepts_a_valid_answer_and_rejects_a_bad_one(node: str) -> None:
    model = MODELS[node]
    model.model_validate(ANSWERS[node])
    with pytest.raises(ValidationError):
        model.model_validate(ANSWERS[node] | BAD[node])
    with pytest.raises(ValidationError):
        model.model_validate(ANSWERS[node] | {"extra": 1})
