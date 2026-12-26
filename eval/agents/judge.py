"""Hand the finished reports to the judge, through the exchange (`make eval-agents-judge`).

One blinded request per case and run: no model, run or prompt name goes into it. The requests are
answered like the investigator's (`make llm-round`, subagents, `make llm-submit`). Running this
again is safe and shows how many are still waiting.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from investigator.exchange_pg import PgExchange
from investigator.llm import ExchangeRecord, request_body
from investigator.service import open_pool
from pydantic import BaseModel, ConfigDict, Field
from sentinel_common.llm_exchange import request_id, response_text

from eval.agents import cases, common
from eval.agents.run_quality import OUTPUTS, thread

JUDGE_MODEL = "claude-opus-5-6"
PROMPT = common.HERE / "judge_prompt.md"
CRITERIA = ("grounding", "technique_reasoning", "response", "clarity")


class JudgeScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grounding: int = Field(ge=1, le=5)
    technique_reasoning: int = Field(ge=1, le=5)
    response: int = Field(ge=1, le=5)
    clarity: int = Field(ge=1, le=5)
    comment: str = Field(max_length=400)


def judge_input(case: Mapping[str, Any], output: Mapping[str, Any]) -> str:
    """What is graded. Only these fields: nothing that says who wrote the report."""
    value = {
        "scenario": case["scenario"],
        "expected": case["expected"],
        "verdict": output["verdict"],
        "severity": output["severity"],
        "techniques": output["techniques"],
        "report_md": output["report_md"],
        "citations": [
            {k: c[k] for k in ("evidence_id", "claim", "evidence_text")}
            for c in output["citations"]
        ],
        "proposals": [
            {k: p[k] for k in ("action_type", "target", "rationale", "allowed", "reason")}
            for p in output["proposals"]
        ],
    }
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def judge_body(case: Mapping[str, Any], output: Mapping[str, Any]) -> dict[str, Any]:
    system = PROMPT.read_text(encoding="utf-8").strip()
    return request_body(JUDGE_MODEL, system, judge_input(case, output), JudgeScore)


def score_of(exchange: PgExchange, body: Mapping[str, Any]) -> dict[str, Any] | None:
    record = exchange.get(request_id(body))
    if record is None or record.status != "answered" or record.response is None:
        return None
    value = JudgeScore.model_validate_json(response_text(record.response)).model_dump()
    value["overall"] = sum(value[c] for c in CRITERIA) / len(CRITERIA)
    value["answered_model"] = record.response["model"]
    return value


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(description="Create the judge requests.").parse_args(argv)
    cfg = common.config()
    outputs = common.read_json(OUTPUTS)
    if not outputs:
        raise SystemExit("no finished runs: run `make eval-agents` first")
    by_id = {c["id"]: c for c in cases.load_cases()}
    pool = open_pool(cfg.postgres_dsn, size=2)
    exchange = PgExchange(pool)
    total = answered = created = 0
    for run, results in outputs.items():
        for case_id, output in results.items():
            body = judge_body(by_id[case_id], output)
            total += 1
            if exchange.get(request_id(body)) is None:
                incident = cases.build(by_id[case_id], datetime(2026, 1, 1, tzinfo=UTC))
                exchange.insert_pending(
                    ExchangeRecord(
                        request_id=request_id(body),
                        role="judge",
                        incident_id=incident.incident["incident_id"],
                        thread_id=f"judge:{thread(run, case_id)}",
                        node="judge",
                        body=body,
                    )
                )
                created += 1
            answered += score_of(exchange, body) is not None
    pool.close()
    print(f"{total} reports: {created} new judge requests, {answered} answered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
