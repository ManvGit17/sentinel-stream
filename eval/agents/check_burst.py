"""Check how the burst was worked and write eval/agents/burst_report.md (`make check-burst`).

Reads investigator.* in Postgres and the hourly spend in Redis. Run it when nothing is active or
waiting; the hourly spend keys live for two hours, so run it soon after the burst.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import redis
from investigator.admission import score

from eval.agents import common
from eval.agents.burst import RUN

REPORT = common.HERE / "burst_report.md"
RESULT = common.HERE / "burst_result.json"
SETTLED = timedelta(seconds=1)  # a row younger than this may not be in the queue yet


def order_checks(log: list[dict[str, Any]], rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Each start took the lowest score, by the logged queue and by the incidents table."""
    by_log, by_table = 0, 0
    for entry in log:
        started = str(entry["incident_id"])
        top = entry["top"]
        by_log += top[0][0] == started and all(top[0][1] <= s for _, s in top)
        waiting = [
            score(r["enqueued_at"], r["payload"]["severity"])
            for key, r in rows.items()
            if key != started
            and r["enqueued_at"] < entry["at"] - SETTLED
            and (r["started_at"] is None or r["started_at"] > entry["at"])
        ]
        row = rows[started]
        mine = score(row["enqueued_at"], row["payload"]["severity"])
        by_table += not waiting or mine <= min(waiting)
    return {"starts": len(log), "lowest_in_log": by_log, "lowest_in_table": by_table}


def max_overlap(rows: dict[str, dict[str, Any]]) -> int:
    """The most runs counted toward the cap at once. Cached runs never run the graph."""
    edges = []
    for row in rows.values():
        if row["started_at"] and row["status"] != "cached":
            edges.append((row["started_at"], 1))
            edges.append((row["released_at"] or datetime.now(UTC), -1))
    active = peak = 0
    for _, change in sorted(edges):
        active += change
        peak = max(peak, active)
    return peak


def collect() -> dict[str, Any]:
    run = common.read_json(RUN)
    cfg = common.config()
    ids = list(run["incidents"])
    with common.connect(cfg) as conn:

        def select(table: str, order: str = "") -> list[dict[str, Any]]:
            sql = f"SELECT * FROM investigator.{table} WHERE incident_id::text = ANY(%s) {order}"  # noqa: S608
            return [dict(r) for r in conn.execute(sql, (ids,)).fetchall()]

        rows = {str(r["incident_id"]): r for r in select("incidents")}
        reports = {str(r["incident_id"]): r for r in select("reports")}
        log = select("admission_log", "ORDER BY id")
        requests = select("llm_exchange")
        proposals = select("proposals")
    store = redis.Redis.from_url(cfg.redis_url)
    spend = {
        k.decode().rsplit(":", 1)[1]: round(float(store.get(k) or 0), 6)
        for k in sorted(store.scan_iter("inv:budget:*"))
    }

    started = [r for r in rows.values() if r["started_at"]]
    full_done = [r for r in rows.values() if r["status"] == "done"]
    cached = [r for r in rows.values() if r["status"] == "cached"]
    bad_hits = []
    for row in cached:
        source_id = (reports[str(row["incident_id"])]["cached_from"] or ":").rsplit(":", 1)[0]
        source = rows.get(source_id)
        if not (
            source
            and source["status"] == "done"
            and source["fingerprint"] == row["fingerprint"]
            and source["finished_at"] <= row["started_at"]
        ):
            bad_hits.append(str(row["incident_id"]))
    missed = [
        str(r["incident_id"])
        for r in started
        if r["status"] != "cached"
        and any(
            f["fingerprint"] == r["fingerprint"] and f["finished_at"] <= r["started_at"] - SETTLED
            for f in full_done
        )
    ]
    budget = run["budget_usd_per_hour"]
    wrong_mode = [
        str(e["incident_id"])
        for e in log
        if (e["mode"] == "full" and float(e["budget_spent_usd"]) >= budget)
        or (e["mode"] == "degraded" and float(e["budget_spent_usd"]) < budget)
    ]
    finished = [r["finished_at"] for r in rows.values() if r["finished_at"]]
    return {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "run": run,
        "published": len(ids),
        "recorded": len(rows),
        "outcomes": dict(Counter(r["status"] for r in rows.values())),
        "outcomes_by_severity": {
            s: dict(Counter(r["status"] for r in rows.values() if r["payload"]["severity"] == s))
            for s in ("critical", "high", "medium", "low")
        },
        "order": order_checks(log, rows),
        "max_active": max_overlap(rows),
        "max_active_before_a_start": max((e["active_before"] for e in log), default=0),
        "cap": cfg.max_active,
        "budget_per_hour": budget,
        "spend_by_hour": spend,
        "overrun_by_hour": {h: round(max(0.0, v - budget), 6) for h, v in spend.items()},
        "starts_in_the_wrong_mode": wrong_mode,
        "degraded": sum(r["degraded"] for r in rows.values()),
        "cache_hits": len(cached),
        "cache_hits_without_a_matching_full_report": bad_hits,
        "runs_that_should_have_hit_the_cache": missed,
        "requests_by_role": dict(Counter(r["role"] for r in requests)),
        "rounds": common.rounds_for(cfg, (r["request_id"] for r in requests)),
        "estimated_cost_usd": round(
            sum(float(r["estimated_cost_usd"]) for r in reports.values()), 6
        ),
        "proposals": dict(Counter(p["status"] for p in proposals)),
        "wall_time_s": round(
            (max(finished) - min(r["enqueued_at"] for r in rows.values())).total_seconds()
        )
        if finished
        else None,
    }


def checks(r: dict[str, Any]) -> list[tuple[str, bool]]:
    order = r["order"]
    open_states = {"queued", "running", "waiting_llm", "awaiting_approval"}
    return [
        ("all 50 incidents were recorded", r["recorded"] == r["published"] == 50),
        ("nothing is left queued, running or waiting", not open_states & set(r["outcomes"])),
        ("no run failed", "failed" not in r["outcomes"]),
        (
            "order: every start had the lowest score in the logged queue",
            order["lowest_in_log"] == order["starts"],
        ),
        (
            "order: the same, recomputed from the incidents table",
            order["lowest_in_table"] == order["starts"],
        ),
        (f"cap: never more than {r['cap']} active", r["max_active"] <= r["cap"]),
        ("budget: full runs started under it, degraded runs at or over it",
         not r["starts_in_the_wrong_mode"]),
        ("budget: some runs were degraded (expected by design)", r["degraded"] > 0),
        ("cache: there were hits", r["cache_hits"] > 0),
        (
            "cache: every hit points to a full report with the same fingerprint",
            not r["cache_hits_without_a_matching_full_report"],
        ),
        (
            "cache: no run started after a full run of its fingerprint without using it",
            not r["runs_that_should_have_hit_the_cache"],
        ),
    ]  # fmt: skip


def render(r: dict[str, Any]) -> str:
    run = r["run"]
    statuses = sorted(r["outcomes"])
    lines = [
        "# Burst of 50 incidents through admission control",
        "",
        "Generated by `eval/agents/check_burst.py`; do not edit by hand. The incidents are",
        "**synthetic**, published straight to `incidents.open` (`make burst`): the trained models",
        "are not available yet, and the correlator is tested on its own. Model answers came",
        "through the exchange from Claude Code subagents. Costs are estimates from character",
        "counts and list prices, not usage figures. **Wall time is set by how often rounds ran,",
        "not by model speed**, so it says nothing about capacity.",
        "",
        f"Published {run['published_at']}, {run['shapes']} incident shapes, seed {run['seed']}, "
        f"cap {r['cap']}. Budget ${r['budget_per_hour']:.2f} an hour: {run['budget_reason']}. The "
        "verdict cache and the hour's spend were cleared just before publishing.",
        "",
        "## Checks",
        "",
        *common.table(["Check", "Result"], [(c, common.verdict_word(o)) for c, o in checks(r)]),
        "",
        f"Starts checked for order: {r['order']['starts']}. Most active at once: "
        f"{r['max_active']}.",
        "",
        "## Outcomes by severity",
        "",
        *common.table(
            ["Severity", *statuses],
            [(s, *(c.get(o, 0) for o in statuses)) for s, c in r["outcomes_by_severity"].items()],
        ),
        "",
        "## Budget",
        "",
        *common.table(
            ["UTC hour", "Estimated spend (USD)", "Over budget by (USD)"],
            [
                (h, f"{v:.4f}", f"{r['overrun_by_hour'][h]:.4f}")
                for h, v in r["spend_by_hour"].items()
            ],
        ),
        "",
        "A run that starts under the budget finishes in full mode, so an hour can end above it.",
        "",
        "## Totals",
        "",
        *common.table(
            ["Measure", "Value"],
            [
                ("outcomes", r["outcomes"]),
                ("cache hits", r["cache_hits"]),
                ("degraded runs", r["degraded"]),
                ("model requests by role", r["requests_by_role"]),
                ("rounds", r["rounds"]),
                ("estimated cost of all reports (USD)", r["estimated_cost_usd"]),
                ("proposals by status", r["proposals"]),
                ("wall time (s), set by the rounds", r["wall_time_s"]),
            ],
        ),
    ]  # fmt: skip
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    common.write_json(RESULT, collect())
    result = common.read_json(RESULT)
    REPORT.write_text(render(result), encoding="utf-8", newline="\n")
    failed = [c for c, ok in checks(result) if not ok]
    print(f"wrote {REPORT}; failed checks: {failed or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
