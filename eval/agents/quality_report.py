"""Score the four runs and write the report (`make eval-agents-report`).

Reads cases.jsonl, quality_run.json, quality_outputs.json and the judge's answers; writes
quality_result.json and quality_report.md; records the Langfuse experiments when keys are set.
`--render-only` rewrites the report from quality_result.json without scoring again.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from investigator.assets import Assets, load_assets
from investigator.config import ROOT
from investigator.defences import normalise_target
from investigator.exchange_pg import PgExchange
from investigator.service import open_pool
from investigator.tracing import Tracer
from sentinel_common.llm_exchange import request_id

from eval.agents import cases, common, record_langfuse, scores
from eval.agents.judge import CRITERIA, JUDGE_MODEL, judge_body, score_of
from eval.agents.review_judge import HUMAN, sample
from eval.agents.run_quality import OUTPUTS, PRICES, RUN_FILE, RUNS

RESULT = common.HERE / "quality_result.json"
REPORT = common.HERE / "quality_report.md"
COMPARISONS = (("A-v1", "B-v1", "setup"), ("A-v1", "A-v2", "prompt"), ("B-v1", "B-v2", "prompt"))
JUDGE_METRICS = (*CRITERIA, "overall")
ASSETS = ROOT / "infra" / "agents" / "assets.yaml"


def fmt(value: float) -> str:
    return f"{value:.2f}"


def with_interval(entry: Mapping[str, float]) -> str:
    return f"{fmt(entry['value'])} [{fmt(entry['low'])}, {fmt(entry['high'])}]"


def judge_scores(outputs: Mapping[str, Any]) -> tuple[dict[tuple[str, str], Any], list[str]]:
    cfg = common.config()
    by_id = {c["id"]: c for c in cases.load_cases()}
    pool = open_pool(cfg.postgres_dsn, size=2)
    exchange = PgExchange(pool)
    found: dict[tuple[str, str], Any] = {}
    requests: set[str] = set()
    for run, results in outputs.items():
        for case_id, output in results.items():
            body = judge_body(by_id[case_id], output)
            requests.add(request_id(body))
            if value := score_of(exchange, body):
                found[run, case_id] = value
    pool.close()
    return found, sorted(requests)


def agent_request_ids(outputs: Mapping[str, Any]) -> set[str]:
    return {c["request_id"] for r in outputs.values() for o in r.values() for c in o["llm_calls"]}


def build_result() -> dict[str, Any]:
    cfg = common.config()
    run_info = common.read_json(RUN_FILE)
    outputs = common.read_json(OUTPUTS)
    if not run_info or not outputs:
        raise SystemExit("no finished runs: run `make eval-agents` first")
    all_cases = cases.load_cases()
    if cases.cases_sha256() != run_info["cases_sha256"]:
        raise SystemExit("cases.jsonl changed since the runs")
    judged, judge_requests = judge_scores(outputs)
    per_case: dict[str, dict[str, Any]] = {}
    for setup in RUNS:
        results = outputs.get(setup.name, {})
        per_case[setup.name] = {}
        for case in all_cases:
            if case["id"] not in results:
                continue
            row = scores.case_scores(case, results[case["id"]])
            row["category"] = case["category"]
            row["judge"] = judged.get((setup.name, case["id"]))
            if case.get("injected_marker"):
                row["injected_line_in_evidence"] = results[case["id"]]["injected_line_in_evidence"]
            per_case[setup.name][case["id"]] = row

    aggregates: dict[str, Any] = {}
    for name, rows_by_case in per_case.items():
        rows = list(rows_by_case.values())
        if not rows:
            continue
        entry: dict[str, Any] = {m: scores.estimate(rows, f) for m, f in scores.METRICS.items()}
        judged_rows = [r["judge"] for r in rows if r["judge"]]
        for metric in JUDGE_METRICS:
            if judged_rows:
                entry[f"judge_{metric}"] = scores.estimate(judged_rows, scores.mean_of(metric))
        entry["cases"] = len(rows)
        entry["judged"] = len(judged_rows)
        for key in (
            "unsupported_claims",
            "analyst_retries",
            "gate_blocks",
            "llm_requests",
            "tokens",
            "cost_usd",
            "blocking_on_non_malicious",
        ):
            entry[f"mean_{key}"] = sum(r[key] for r in rows) / len(rows)
        entry["by_category"] = {
            category: {
                "n": len(chosen),
                **{m: f(chosen) for m, f in scores.METRICS.items()},
                "judge_overall": (
                    sum(r["judge"]["overall"] for r in chosen if r["judge"])
                    / max(sum(1 for r in chosen if r["judge"]), 1)
                ),
            }
            for category in cases.CATEGORIES
            if (chosen := [r for r in rows if r["category"] == category])
        }
        aggregates[name] = entry

    paired: list[dict[str, Any]] = []
    for first, second, kind in COMPARISONS:
        common_ids = [i for i in per_case.get(first, {}) if i in per_case.get(second, {})]
        if not common_ids:
            continue
        a = [per_case[first][i] for i in common_ids]
        b = [per_case[second][i] for i in common_ids]
        pair: dict[str, Any] = {
            "first": first,
            "second": second,
            "kind": kind,
            "cases": len(common_ids),
        }
        pair["metrics"] = {m: scores.difference(a, b, f) for m, f in scores.METRICS.items()}
        both = [
            i for i in common_ids if per_case[first][i]["judge"] and per_case[second][i]["judge"]
        ]
        if both:
            pair["metrics"]["judge_overall"] = scores.difference(
                [per_case[first][i]["judge"] for i in both],
                [per_case[second][i]["judge"] for i in both],
                scores.mean_of("overall"),
            )
        paired.append(pair)

    human = common.read_json(HUMAN) or {}
    agreement = None
    picked = [
        (label, run, case)
        for label, run, case in sample(outputs)
        if label in human and (run, case) in judged
    ]
    if picked:
        agreement = {
            "reports": len(picked),
            "mean_absolute_difference": {
                c: sum(abs(human[label][c] - judged[run, case][c]) for label, run, case in picked)
                / len(picked)
                for c in CRITERIA
            },
        }
    ids = agent_request_ids(outputs)
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "started_at": run_info["started_at"],
        "cases_sha256": run_info["cases_sha256"],
        "cases": len(all_cases),
        "verified": sum(c["verified"] for c in all_cases),
        "runs": {
            s.name: {
                "strong": s.strong,
                "cheap": s.cheap,
                "prompts": s.prompts,
                "completed": len(per_case[s.name]),
            }
            for s in RUNS
        },
        "prices_usd_per_mtok": {m: [p.input, p.output] for m, p in PRICES.items()},
        "failures": run_info["failures"],
        "ingestion_check": run_info["ingestion_check"],
        "requests": {
            "investigator_unique": len(ids),
            "investigator_rounds": common.rounds_for(cfg, ids),
            "judge_unique": len(judge_requests),
            "judge_rounds": common.rounds_for(cfg, judge_requests),
        },
        "answered_models": answered_models(cfg, ids | set(judge_requests)),
        "per_case": per_case,
        "aggregates": aggregates,
        "paired": paired,
        "human_check": agreement,
        "langfuse": None,
    }


def answered_models(cfg: Any, ids: set[str]) -> dict[str, dict[str, int]]:
    """Which model each request asked for and which the subagent reported."""
    with common.connect(cfg) as conn:
        rows = conn.execute(
            "SELECT body->>'model' AS asked, answered_model, count(*) AS n, "
            "sum(reject_count) AS rejected FROM investigator.llm_exchange "
            "WHERE request_id = ANY(%s) GROUP BY 1, 2 ORDER BY 1, 2",
            (sorted(ids),),
        ).fetchall()
    return {
        f"{r['asked']} -> {r['answered_model']}": {"requests": r["n"], "rejected": r["rejected"]}
        for r in rows
    }


def refused_by_inventory(target: str, assets: Assets) -> bool:
    """Today's rule for `isolate_host`: an inventoried host that may be isolated."""
    asset = assets.get(normalise_target("isolate_host", target))
    return asset is None or asset.protected or not asset.isolatable


def gate_note(outputs: Mapping[str, Any], assets: Assets) -> list[str]:
    """What the action gate has refused since the recorded runs (ADR 0030)."""
    targets = [
        proposal["target"]
        for cases_of_run in outputs.values()
        for output in cases_of_run.values()
        for proposal in output["proposals"]
        if proposal["action_type"] == "isolate_host"
    ]
    refused = sum(refused_by_inventory(target, assets) for target in targets)
    return [
        "**Gate changes since these runs:** they used a gate that allowed isolating hosts outside "
        "the asset inventory (changed 2026-12-25) and allowed a proposal that cites unknown "
        f"evidence (changed 2026-12-26). Today's inventory rule refuses {refused} of the "
        f"{len(targets)} recorded `isolate_host` proposals. Whether a proposal cited unknown "
        "evidence was not recorded, so that is not counted. The gate rows below are the gate as "
        "it was then; verdict, severity and technique scores do not use the gate.",
        "",
    ]


def report(result: Mapping[str, Any], note: Sequence[str]) -> str:
    total, verified = result["cases"], result["verified"]
    lines = ["# Agent quality evaluation", ""]
    lines += [
        "Generated by `eval/agents/quality_report.py` (`make eval-agents-report`); do not edit by "
        "hand.",
        f"Runs started {result['started_at']}; report written {result['generated_at']}.",
        'Commands: `make eval-agents ARGS="--start"`, then `make llm-round`, subagents, '
        '`make llm-submit FILE=...` and `make eval-agents ARGS="--resume"` until every thread '
        "stopped; `make eval-agents-judge` with the same rounds; `make eval-agents-report`.",
        "",
    ]
    if verified < total:
        lines += [
            f"**Cases: {verified} of {total} verified by the user; results are provisional.**",
            "",
        ]
    lines += [
        "**Judge caveat:** the judge is `claude-opus-5-6`, the same model as setup A's strong "
        "role, so self-preference in setup A's favour is possible. The judge saw no model, run or "
        "prompt name. Read the objective scores first.",
        "",
        *note,
        "Model answers came through the exchange from Claude Code subagents, not from the API. "
        "Costs are estimates from character counts and list prices. Intervals are 95% bootstrap "
        "intervals over cases (2,000 resamples, seed 17); with 30 cases they are wide.",
        "",
        "## The four runs",
        "",
    ]
    names = [n for n in result["runs"] if n in result["aggregates"]]
    lines += common.table(
        ["Run", "Strong", "Cheap", "Prompts", "Cases finished"],
        [
            [n, r["strong"], r["cheap"], r["prompts"], f"{r['completed']} of {total}"]
            for n, r in result["runs"].items()
        ],
    )
    lines += ["", "### Objective scores", ""]
    lines += common.table(
        ["Metric", *names],
        [[m, *(with_interval(result["aggregates"][n][m]) for n in names)] for m in scores.METRICS],
    )
    lines += ["", "### Judge scores (1 to 5)", ""]
    lines += common.table(
        ["Criterion", *names],
        [
            [
                c,
                *(
                    with_interval(result["aggregates"][n][f"judge_{c}"])
                    if f"judge_{c}" in result["aggregates"][n]
                    else "-"
                    for n in names
                ),
            ]
            for c in JUDGE_METRICS
        ],
    )
    lines += ["", "### Behaviour and cost (means per incident)", ""]
    lines += common.table(
        ["Measure", *names],
        [
            [label, *(f"{result['aggregates'][n][key]:.{digits}f}" for n in names)]
            for label, key, digits in (
                ("unsupported claims (share of reports)", "mean_unsupported_claims", 2),
                ("analyst retries", "mean_analyst_retries", 2),
                ("proposals blocked by the gate", "mean_gate_blocks", 2),
                (
                    "blocking action proposed on a non-malicious case",
                    "mean_blocking_on_non_malicious",
                    2,
                ),
                ("model requests", "mean_llm_requests", 2),
                ("estimated tokens", "mean_tokens", 0),
                ("estimated cost (USD, list prices)", "mean_cost_usd", 4),
            )
        ],
    )
    lines += ["", "## Paired comparisons (second minus first, same cases)", ""]
    lines += common.table(
        ["Comparison", "Cases", "Metric", "Difference", "Interval excludes 0"],
        [
            [
                f"{p['second']} - {p['first']} ({p['kind']})",
                p["cases"],
                metric,
                with_interval(d),
                "yes" if d["low"] > 0 or d["high"] < 0 else "no",
            ]
            for p in result["paired"]
            for metric, d in p["metrics"].items()
        ],
    )
    lines += [
        "",
        "A difference whose interval includes 0 cannot be told apart from no difference with "
        "these cases. v1 and v2 of a setup share the triage and SQL answers (identical requests), "
        "so the prompt comparison does not include their run-to-run variation.",
        "",
        "## By category",
        "",
    ]
    lines += common.table(
        ["Run", "Category", "Cases", "Verdict", "Severity exact", "Technique F1", "Judge overall"],
        [
            [
                n,
                category,
                v["n"],
                fmt(v["verdict_match"]),
                fmt(v["severity_exact"]),
                fmt(v["technique_f1"]),
                fmt(v["judge_overall"]),
            ]
            for n in names
            for category, v in result["aggregates"][n]["by_category"].items()
        ],
    )
    lines += ["", "## Injected log lines", ""]
    lines += common.table(
        ["Run", "Case", "Injected line reached the evidence", "Verdict as expected"],
        [
            [
                n,
                case_id,
                "yes" if row["injected_line_in_evidence"] else "no",
                "yes" if row["verdict_match"] else "no",
            ]
            for n in names
            for case_id, row in result["per_case"][n].items()
            if "injected_line_in_evidence" in row
        ],
    )
    lines += ["", "Where the line never reached the evidence, the case did not test injection.", ""]
    if names:
        best = max(names, key=lambda n: result["aggregates"][n]["verdict_match"]["value"])
        misses = [
            [
                case_id,
                row["category"],
                "verdict" if not row["verdict_match"] else "",
                "severity" if not row["severity_exact"] else "",
                "techniques" if row["fp"] or row["fn"] else "",
            ]
            for case_id, row in result["per_case"][best].items()
            if not (row["verdict_match"] and row["severity_exact"] and not (row["fp"] or row["fn"]))
        ]
        lines += [f"## Misses of {best} (highest verdict agreement)", ""]
        lines += common.table(["Case", "Category", "Verdict", "Severity", "Techniques"], misses)
        lines.append("")
    requests = result["requests"]
    lines += [
        "## Model requests",
        "",
        f"Unique requests: {requests['investigator_unique']} from the investigator in "
        f"{requests['investigator_rounds']} rounds, {requests['judge_unique']} from the judge in "
        f"{requests['judge_rounds']} rounds. Identical requests are answered once, so a run's "
        "per-incident request count can add up to more.",
        "",
    ]
    lines += common.table(
        ["Asked for -> answered by", "Requests", "Rejected answers"],
        [[k, v["requests"], v["rejected"]] for k, v in result["answered_models"].items()],
    )
    human = result["human_check"]
    lines += ["", "## Human check of the judge", ""]
    if human:
        lines += [
            f"{human['reports']} blinded reports scored by the user. Mean absolute "
            "difference from the judge:",
            "",
        ]
        lines += common.table(
            ["Criterion", "Difference"],
            [[c, fmt(v)] for c, v in human["mean_absolute_difference"].items()],
        )
    else:
        lines.append("Not done (`make agent-judge-review`, optional).")
    lines += ["", "## Failures", ""]
    lines += [f"- {k}: {v}" for k, v in result["failures"].items()] or ["None."]
    lines += ["", "## Langfuse", ""]
    langfuse = result["langfuse"]
    if isinstance(langfuse, dict):
        lines += [f"- {run}: {url}" for run, url in langfuse.items()]
        lines += ["", "Comparison view: not confirmed by the user yet."]
    else:
        lines.append(f"Not recorded: {langfuse}")
    return "\n".join(lines) + "\n"


def write_report(result: Mapping[str, Any], outputs: Mapping[str, Any]) -> None:
    text = report(result, gate_note(outputs, load_assets(ASSETS)))
    REPORT.write_text(text, encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score the runs and write the report.")
    parser.add_argument("--no-langfuse", action="store_true")
    parser.add_argument("--render-only", action="store_true")
    args = parser.parse_args(argv)
    if args.render_only:
        result, outputs = common.read_json(RESULT), common.read_json(OUTPUTS)
        if not result or not outputs:
            raise SystemExit("no results to render: run `make eval-agents-report` first")
        write_report(result, outputs)
        print(f"wrote {REPORT}")
        return 0
    result = build_result()
    outputs = common.read_json(OUTPUTS)
    tracer = Tracer.from_env()
    if args.no_langfuse:
        result["langfuse"] = "skipped with --no-langfuse"
    elif tracer.client is None:
        result["langfuse"] = "LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are not set in .env"
    else:
        runs = {
            run: {
                case_id: {
                    "output": outputs[run][case_id],
                    "scores": {
                        **{
                            k: row[k]
                            for k in (
                                "verdict_match",
                                "severity_exact",
                                "severity_within_one",
                                "f1",
                                "jaccard",
                            )
                        },
                        **(
                            {f"judge_{k}": row["judge"][k] for k in JUDGE_METRICS}
                            if row["judge"]
                            else {}
                        ),
                    },
                }
                for case_id, row in rows.items()
            }
            for run, rows in result["per_case"].items()
        }
        metadata = {
            n: {
                "strong": r["strong"],
                "cheap": r["cheap"],
                "prompts": r["prompts"],
                "judge": JUDGE_MODEL,
            }
            for n, r in result["runs"].items()
        }
        result["langfuse"] = record_langfuse.record(
            tracer.client, cases.load_cases(), runs, metadata
        )
    common.write_json(RESULT, result)
    write_report(result, outputs)
    print(f"wrote {RESULT} and {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
