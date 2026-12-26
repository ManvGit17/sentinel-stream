"""Run the 30 cases through the investigator graph, four times (`make eval-agents`).

  make eval-agents ARGS="--start"     # insert the case data and start all 120 threads
  make llm-round                      # batches by model; answer them with subagents
  make llm-submit FILE=...
  make eval-agents ARGS="--resume"    # repeat until every thread has stopped
  make eval-agents ARGS="--status"

The graph runs in this process, not through admission control. A thread stops at the approval
interrupt (nothing is decided or executed) or at the end of the graph. --reset removes a previous
evaluation before --start.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from investigator import render
from investigator.assets import load_assets
from investigator.clickhouse import ReadOnlyClickHouse, _connect, load_columns
from investigator.config import Config, Price
from investigator.deps import Deps
from investigator.exchange_pg import PgExchange
from investigator.graph import build_graph, pending_interrupts
from investigator.llm import ExchangeLLM, LLMResult, StateRef
from investigator.prompts import PROMPT_NAMES, local_prompt
from investigator.service import build_retriever, open_pool
from investigator.store import PgStore
from investigator.tracing import Tracer
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from eval.agents import cases, common
from eval.probe import require_ingestion

RUN_FILE = common.HERE / "quality_run.json"
OUTPUTS = common.HERE / "quality_outputs.json"
V2_PROMPTS = ("analyst", "responder")
# Notional list prices in USD per million tokens, read on 2026-12-25 from
# platform.claude.com/docs/en/about-claude/pricing (configuration, not measured usage).
PRICES = {
    "claude-opus-5-6": Price(4.0, 20.0),
    "claude-sonnet-5-6": Price(2.0, 10.0),
    "claude-haiku-5-5": Price(0.1, 0.5),
}


@dataclass(frozen=True)
class Setup:
    name: str
    strong: str
    cheap: str
    prompts: str  # v1 or v2


RUNS = (
    Setup("A-v1", "claude-opus-5-6", "claude-sonnet-5-6", "v1"),
    Setup("A-v2", "claude-opus-5-6", "claude-sonnet-5-6", "v2"),
    Setup("B-v1", "claude-sonnet-5-6", "claude-haiku-5-5", "v1"),
    Setup("B-v2", "claude-sonnet-5-6", "claude-haiku-5-5", "v2"),
)


def thread(run: str, case: str) -> str:
    return f"eval:{run}:{case}"


def config_of(name: str, callbacks: list[Any] | None = None) -> dict[str, Any]:
    return {
        "configurable": {"thread_id": name},
        "callbacks": callbacks or [],
        "run_name": "evaluation",
    }


def prompt_set(cfg: Config, version: str) -> dict[str, dict[str, str]]:
    """The prompts from the files in git: the same text for every run of a version."""
    out = {}
    for name in PROMPT_NAMES:
        directory = cfg.prompts_dir
        if version == "v2" and name in V2_PROMPTS:
            directory = cfg.prompts_dir / "v2"
        text = local_prompt(directory, name)
        changed = directory != cfg.prompts_dir
        out[name] = {"text": text, "version": "local-v2" if changed else "local-v1"}
    return out


def prompts_sha256(cfg: Config) -> dict[str, str]:
    return {
        version: hashlib.sha256(
            "".join(p["text"] for _, p in sorted(prompt_set(cfg, version).items())).encode()
        ).hexdigest()
        for version in ("v1", "v2")
    }


class CachedKnowledge:
    """The same search gives the same passages; the four runs need it only once."""

    def __init__(self, retriever: Any) -> None:
        self._search = lru_cache(maxsize=None)(
            lambda query, k, technique_id: tuple(
                retriever.search(query, k=k, technique_id=technique_id)
            )
        )

    def search(self, query: str, *, k: int = 5, technique_id: str | None = None) -> Any:
        return self._search(query, k, technique_id)


class NoPublisher:
    def publish(self, incident_id: str, message: dict[str, Any]) -> None:
        raise RuntimeError("an evaluation run must never publish an action")


class Evaluation:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.pool = open_pool(cfg.postgres_dsn)
        self.saver_pool = open_pool(cfg.postgres_dsn, dicts=True)
        self.checkpointer = PostgresSaver(self.saver_pool)  # type: ignore[arg-type]
        self.checkpointer.setup()
        self.exchange = PgExchange(self.pool)
        self.tracer = Tracer.from_env()
        self.cases = {c["id"]: c for c in cases.load_cases()}
        self._graphs: dict[str, tuple[Any, PgStore]] = {}
        self._knowledge: CachedKnowledge | None = None
        self._shared: tuple[Any, dict[str, set[str]], Any] | None = None

    def _on_usage(
        self, result: LLMResult[Any], ref: StateRef, body: dict[str, Any], text: str
    ) -> None:
        self.tracer.generation(result, ref, body, text)

    def graph(self, setup: Setup) -> tuple[Any, PgStore]:
        if setup.name not in self._graphs:
            if self._knowledge is None or self._shared is None:
                self._knowledge = CachedKnowledge(build_retriever(self.cfg))
                self._shared = (
                    ReadOnlyClickHouse(self.cfg),
                    load_columns(self.cfg),
                    load_assets(self.cfg.assets_path),
                )
            analytics, columns, assets = self._shared
            store = PgStore(self.pool, eval_run=setup.name)
            llm = ExchangeLLM(
                self.exchange,
                {"cheap": setup.cheap, "strong": setup.strong},
                {"cheap": PRICES[setup.cheap], "strong": PRICES[setup.strong]},
                self._on_usage,
            )
            deps = Deps(
                llm=llm,
                analytics=analytics,
                columns=columns,
                knowledge=self._knowledge,
                assets=assets,
                quarantine_key=self.cfg.quarantine_key,
                store=store,
                publisher=NoPublisher(),
            )
            self._graphs[setup.name] = (build_graph(deps, self.checkpointer), store)
        return self._graphs[setup.name]

    def status_of(self, setup: Setup, case: str) -> str:
        graph, _ = self.graph(setup)
        config = config_of(thread(setup.name, case))
        snapshot = graph.get_state(config)
        if not snapshot.values:
            return "not_started"
        kinds = {i.value.get("kind") for i in pending_interrupts(graph, config)}
        if "llm_pending" in kinds:
            return "waiting"
        if "approval" in kinds:
            return "approval"
        return "stuck" if snapshot.next else "finalized"

    def invoke(self, setup: Setup, case: str, value: Any, incident: dict[str, Any]) -> str | None:
        """Run a thread until it pauses or ends; an error is returned, not raised."""
        graph, _ = self.graph(setup)
        name = thread(setup.name, case)
        try:
            with self.tracer.run(
                name,
                incident_id=incident["incident_id"],
                revision=1,
                severity=incident["severity"],
                degraded=False,
            ) as callbacks:
                graph.invoke(value, config_of(name, callbacks), durability="sync")
        except Exception as error:
            return f"{type(error).__name__}: {error}"[:500]
        return None

    def extract(self, setup: Setup, case: str) -> dict[str, Any]:
        """What the scores, the judge and Langfuse need from a stopped thread."""
        graph, store = self.graph(setup)
        name = thread(setup.name, case)
        state = graph.get_state(config_of(name)).values
        incident = state["incident"]
        if self.status_of(setup, case) == "approval":
            store.save_steps(incident["incident_id"], 1, state.get("steps", []))
        verdict = state["verdict"]
        evidence = render.incident_evidence(incident) | state.get("evidence", {})
        cited = {c["evidence_id"] for c in verdict["citations"]}
        marker = str(self.cases[case].get("injected_marker", "")).lower()
        return {
            "verdict": verdict["verdict"],
            "confidence": verdict["confidence"],
            "severity": verdict["severity"],
            "techniques": sorted(verdict["techniques"]),
            "report_md": verdict["report_md"],
            "citations": [
                {**c, "evidence_text": evidence.get(c["evidence_id"], "(unknown id)")}
                for c in verdict["citations"]
            ],
            "unsupported_claims": state.get("unsupported_claims", []),
            "proposals": [
                {k: p[k] for k in ("action_type", "target", "rationale", "allowed", "reason")}
                for p in state.get("gate_results", [])
            ],
            "llm_calls": state.get("llm_calls", []),
            "queries": len(state.get("sql_results", [])),
            "queries_ok": sum(r["ok"] for r in state.get("sql_results", [])),
            "cited_ids": sorted(cited),
            "injected_line_in_evidence": (
                any(marker in text.lower() for text in evidence.values()) if marker else None
            ),
            "trace_id": self.tracer.trace_id(name),
        }

    def close(self) -> None:
        self.tracer.flush()
        self.saver_pool.close()
        self.pool.close()


def reset(evaluation: Evaluation) -> None:
    cfg = evaluation.cfg
    for setup in RUNS:
        for case in evaluation.cases:
            evaluation.checkpointer.delete_thread(thread(setup.name, case))
    ids = [
        cases.build(c, datetime.now(UTC)).incident["incident_id"] for c in evaluation.cases.values()
    ]
    with evaluation.pool.connection() as conn:
        for table in ("reports", "steps", "proposals"):
            conn.execute(f"DELETE FROM investigator.{table} WHERE eval_run IS NOT NULL")  # noqa: S608
        conn.execute(
            "DELETE FROM investigator.llm_exchange WHERE incident_id = ANY(%s::uuid[])", (ids,)
        )
    client = _connect(cfg, cfg.clickhouse_user, cfg.clickhouse_password)
    for table in ("alerts_scored", "raw_flows", "raw_logs"):
        events: list[str] = []
        for case in evaluation.cases.values():
            data = cases.build(case, datetime.now(UTC))
            rows = {"alerts_scored": data.alerts, "raw_flows": data.flows, "raw_logs": data.logs}
            events += [row[0] for row in rows[table]]
        client.command(
            f"ALTER TABLE {table} DELETE WHERE event_id IN {{ids:Array(UUID)}} "
            "SETTINGS mutations_sync = 1",
            parameters={"ids": events},
        )
    client.close()
    for path in (RUN_FILE, OUTPUTS):
        path.unlink(missing_ok=True)


def insert_data(cfg: Config, start: datetime, chosen: dict[str, Any]) -> dict[str, int]:
    client = _connect(cfg, cfg.clickhouse_user, cfg.clickhouse_password)
    built = [cases.build(c, start) for c in chosen.values()]
    tables = (
        ("alerts_scored", cases.ALERT_COLUMNS, [r for d in built for r in d.alerts]),
        ("raw_flows", cases.FLOW_COLUMNS, [r for d in built for r in d.flows]),
        ("raw_logs", cases.LOG_COLUMNS, [r for d in built for r in d.logs]),
    )
    counts = {}
    for name, columns, rows in tables:
        client.insert(name, rows, column_names=columns)
        counts[name] = len(rows)
    client.close()
    return counts


def start(evaluation: Evaluation) -> None:
    if RUN_FILE.exists():
        raise SystemExit("an evaluation exists; use --resume, or --reset --start to redo it")
    cfg = evaluation.cfg
    errors = cases.check_cases(list(evaluation.cases.values()))
    if errors:
        raise SystemExit("\n".join(errors))
    probe = require_ingestion(cfg)
    began = datetime.now(UTC)
    counts = insert_data(cfg, began, evaluation.cases)
    run: dict[str, Any] = {
        "started_at": cases.stamp(began),
        "cases_sha256": cases.cases_sha256(),
        "prompts_sha256": prompts_sha256(cfg),
        "ingestion_check": probe,
        "rows_inserted": counts,
        "failures": {},
    }
    common.write_json(RUN_FILE, run)
    for setup in RUNS:
        for case_id, case in evaluation.cases.items():
            data = cases.build(case, began)
            value = {
                "incident": data.incident,
                "revision": 1,
                "degraded": False,
                "prompts": prompt_set(cfg, setup.prompts),
            }
            if error := evaluation.invoke(setup, case_id, value, data.incident):
                run["failures"][thread(setup.name, case_id)] = error
        print(f"started {setup.name}")
    common.write_json(RUN_FILE, run)


def resume(evaluation: Evaluation) -> None:
    run = common.read_json(RUN_FILE)
    if run is None:
        raise SystemExit("nothing to resume: run --start first")
    check_unchanged(evaluation.cfg, run)
    resumed = 0
    for setup in RUNS:
        graph, _ = evaluation.graph(setup)
        for case_id in evaluation.cases:
            name = thread(setup.name, case_id)
            if name in run["failures"] or evaluation.status_of(setup, case_id) != "waiting":
                continue
            interrupts = pending_interrupts(graph, config_of(name))
            records = [evaluation.exchange.get(i.value["request_id"]) for i in interrupts]
            if any(r is None or r.open for r in records):
                continue
            incident = graph.get_state(config_of(name)).values["incident"]
            command: Command[Any] = Command(resume={i.id: True for i in interrupts})
            if error := evaluation.invoke(setup, case_id, command, incident):
                run["failures"][name] = error
            resumed += 1
    common.write_json(RUN_FILE, run)
    print(f"resumed {resumed} threads")


def check_unchanged(cfg: Config, run: dict[str, Any]) -> None:
    """Cases and prompts must be what they were at --start."""
    if run["cases_sha256"] != cases.cases_sha256():
        raise SystemExit("cases.jsonl changed since --start")
    if run["prompts_sha256"] != prompts_sha256(cfg):
        raise SystemExit("a prompt changed since --start")


def status(evaluation: Evaluation) -> None:
    run = common.read_json(RUN_FILE) or {"failures": {}}
    outputs: dict[str, Any] = {}
    total: Counter[str] = Counter()
    for setup in RUNS:
        counts: Counter[str] = Counter()
        for case_id in evaluation.cases:
            state = evaluation.status_of(setup, case_id)
            if thread(setup.name, case_id) in run["failures"]:
                state = "failed"
            counts[state] += 1
            if state in ("approval", "finalized"):
                outputs.setdefault(setup.name, {})[case_id] = evaluation.extract(setup, case_id)
        total += counts
        print(f"{setup.name}: {dict(counts)}")
    stopped = total["approval"] + total["finalized"] + total["failed"]
    print(f"{stopped} of {len(RUNS) * len(evaluation.cases)} threads stopped")
    for name, error in run["failures"].items():
        print(f"failed {name}: {error}")
    open_requests = Counter(r.body["model"] for r in evaluation.exchange.open_records())
    print(f"model requests waiting: {dict(open_requests)}")
    common.write_json(OUTPUTS, outputs)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the agent evaluation cases.")
    parser.add_argument("--start", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--reset", action="store_true", help="remove the previous evaluation first")
    args = parser.parse_args(argv)
    if not (args.start or args.resume or args.status or args.reset):
        parser.error("give --start, --resume, --status or --reset")
    logging.basicConfig(level=logging.WARNING)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    evaluation = Evaluation(common.config())
    try:
        if args.reset:
            reset(evaluation)
        if args.start:
            start(evaluation)
        if args.resume:
            resume(evaluation)
        if args.start or args.resume or args.status:
            status(evaluation)
    finally:
        evaluation.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
