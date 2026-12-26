from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from eval.rag.judge_exchange import ExchangeStore, canonical_id, make_request

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"type": "integer"}},
    "required": ["verdict"],
}


def body(prompt: str) -> dict[str, Any]:
    return {
        "model": "m",
        "max_tokens": 10,
        "messages": [{"role": "user", "content": prompt}],
        "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}},
    }


def request(prompt: str, role: str = "judge") -> dict[str, Any]:
    return make_request(body(prompt), role=role, purpose="p", question_id="g001", config="dense")


def answer(key: str, text: str, **over: Any) -> str:
    record = {
        "id": key,
        "model": "judge-model",
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": text}],
        "answered_at": "2026-12-24T00:00:00Z",
    }
    return json.dumps({**record, **over})


def store_in(tmp_path: Path) -> ExchangeStore:
    return ExchangeStore(tmp_path / "responses.jsonl", tmp_path / "pending")


def test_id_ignores_key_order() -> None:
    first = body("x")
    assert canonical_id(first) == canonical_id(dict(reversed(list(first.items()))))
    assert canonical_id(first) != canonical_id(body("y"))


def test_pending_recorded_once_and_batched_by_role(tmp_path: Path) -> None:
    store = store_in(tmp_path)
    for prompt in ("a", "b", "c"):
        store.record_pending(request(prompt))
        store.record_pending(request(prompt))
    store.record_pending(request("d", role="generator"))
    assert len(store_in(tmp_path).pending()) == 4
    paths = store.write_batches(size=2)
    assert [p.name for p in paths] == [
        "batch_0001_generator.jsonl",
        "batch_0002_judge.jsonl",
        "batch_0003_judge.jsonl",
    ]
    assert len(store.write_batches(size=10)) == 2  # old batch files are replaced
    assert len(list((tmp_path / "pending").glob("batch_*.jsonl"))) == 2


def test_submit_accepts_valid_and_rejects_the_rest(tmp_path: Path) -> None:
    store = store_in(tmp_path)
    ids = []
    for prompt in ("a", "b", "c", "d"):
        entry = request(prompt)
        store.record_pending(entry)
        ids.append(entry["id"])
    answers = tmp_path / "answers.jsonl"
    answers.write_text(
        "\n".join(
            [
                answer(ids[0], '{"verdict": 1}'),
                answer(ids[1], "not json"),
                answer(ids[2], '{"verdict": "yes"}'),
                answer(ids[3], '{"verdict": 1}', stop_reason="max_tokens"),
                answer("unknown", '{"verdict": 1}'),
                "{broken",
            ]
        ),
        encoding="utf-8",
    )
    accepted, rejected = store.submit(answers)
    assert accepted == [ids[0]]
    assert len(rejected) == 5
    reloaded = store_in(tmp_path)
    assert reloaded.get(body("a")) is not None
    assert reloaded.get(body("b")) is None
    assert [r["id"] for r in reloaded.pending()] == ids[1:]
    reloaded.record_pending(request("a"))  # a cache hit is never pending again
    assert len(reloaded.pending()) == 3


@pytest.mark.rag_eval
def test_exchange_llm_returns_cached_and_records_misses(tmp_path: Path) -> None:
    from pydantic import BaseModel

    from eval.rag.judge_ragas import ExchangeLLM, JudgePending, request_body

    class Verdict(BaseModel):
        verdict: int

    store = store_in(tmp_path)
    llm = ExchangeLLM(store, role="judge", purpose="p", question_id="g001", config="dense")
    with pytest.raises(JudgePending):
        asyncio.run(llm.agenerate("is it?", Verdict))
    [pending] = store.pending()
    assert pending["body"] == request_body("is it?", Verdict, llm.model)

    answers = tmp_path / "answers.jsonl"
    answers.write_text(answer(pending["id"], '{"verdict": 1}'), encoding="utf-8")
    assert store.submit(answers)[1] == []
    assert llm.generate("is it?", Verdict) == Verdict(verdict=1)
    assert list(llm.seen.values()) == [("p", "judge-model")]
