"""Record ids and answer validation, shared with the RAG judge."""

from __future__ import annotations

from typing import Any

from investigator.llm import request_body
from investigator.schemas import TriageResult
from sentinel_common.llm_exchange import request_id, validate_answer

from tests.investigator.fakes import ANSWERS, message


def test_the_id_depends_on_the_body_not_on_key_order() -> None:
    body = request_body("m", "system", "user", TriageResult)
    assert request_id(body) == request_id(dict(reversed(list(body.items()))))
    assert request_id(body) != request_id(request_body("m", "system", "other", TriageResult))


def test_answers_are_checked_against_the_request() -> None:
    body = request_body("m", "system", "user", TriageResult)
    request: dict[str, Any] = {"id": request_id(body), "body": body}
    good = message(request["id"], ANSWERS["triage"])
    assert validate_answer(request, good) == []
    assert validate_answer(request, good | {"id": "x"}) == ["id does not match the request"]
    assert "stop_reason" in validate_answer(request, good | {"stop_reason": "max_tokens"})[0]
    assert "missing model" in validate_answer(request, good | {"model": ""})[0]
    broken = good | {"content": [{"type": "text", "text": "not json"}]}
    assert "not JSON" in validate_answer(request, broken)[0]
    assert "schema mismatch" in validate_answer(request, message(request["id"], {}))[0]
