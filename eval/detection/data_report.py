"""Write eval/detection/data_report.md from the stats that data prep saved.

uv run --group ml python -m eval.detection.data_report [--dryrun]
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from sentinel_ml.flows import labels, prepare
from sentinel_ml.stages import read_json

HERE = Path(__file__).resolve().parent
PROCESSED = Path("data/processed")


def table(header: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return [*lines, ""]


def fmt(value: int) -> str:
    return f"{value:,}"


def reconcile(flows: dict[str, Any]) -> None:
    """Split rows must add up to the deduplicated total, and raw classes to the rows read."""
    split_total = sum(row["len"] for row in flows["split_rows"])
    if split_total != flows["rows_used"]:
        raise SystemExit(f"split rows {split_total} != rows used {flows['rows_used']}")
    if not flows["dry_run"] and flows["rows_used"] != flows["rows_after_dedupe"]:
        raise SystemExit("rows used differ from the deduplicated total")
    raw_total = sum(row["len"] for row in flows["class_rows_by_day_before_dedupe"])
    if raw_total != flows["rows_read"]:
        raise SystemExit(f"class rows {raw_total} != rows read {flows['rows_read']}")
    if flows["rows_read"] - flows["duplicates_dropped"] != flows["rows_after_dedupe"]:
        raise SystemExit("duplicate count does not reconcile")


def render(flows: dict[str, Any], logs: dict[str, Any], command: str) -> str:
    lines = ["# Data report", ""]
    if flows["dry_run"] or logs["dry_run"]:
        lines += ["**DRY RUN: a small sample, not results.**", ""]
    lines += [f"Command: `{command}` (after `make ml-prepare`).", "", "## Flows (CIC-IDS2017)", ""]
    lines += table(
        ["", "Rows"],
        [
            ["Read", fmt(flows["rows_read"])],
            ["Exact duplicates dropped (features + class)", fmt(flows["duplicates_dropped"])],
            ["After deduplication", fmt(flows["rows_after_dedupe"])],
        ],
    )
    lines += ["### Rows per class and day, before deduplication", ""]
    by_day: dict[str, dict[str, int]] = defaultdict(dict)
    for row in flows["class_rows_by_day_before_dedupe"]:
        by_day[row["class"]][row["day"]] = row["len"]
    order = [c for c in (*labels.CLASSES, *sorted(labels.RARE_CLASSES)) if c in by_day]
    lines += table(
        ["Class", *prepare.DAYS],
        [[c, *(fmt(by_day[c].get(day, 0)) for day in prepare.DAYS)] for c in order],
    )
    lines += ["### Rows per split and class", ""]
    split: dict[str, dict[str, int]] = defaultdict(dict)
    for row in flows["split_rows"]:
        split[row["class"]][row["split"]] = row["len"]
    rows = [[c, *(fmt(split[c].get(s, 0)) for s in prepare.SPLITS)] for c in order]
    totals = [fmt(sum(split[c].get(s, 0) for c in order)) for s in prepare.SPLITS]
    lines += table(["Class", *prepare.SPLITS], [*rows, ["**Total**", *totals]])
    dropped = ", ".join(f"`{name}`" for name in flows["constant_features_dropped"]) or "none"
    lines += [
        f"- Features used: {len(flows['features'])}",
        f"- Constant across train, dropped: {dropped}",
        f"- Non-finite cells in the train split (kept as NaN): {fmt(flows['train_nan_cells'])}",
        "",
        "## Logs (Loghub BGL)",
        "",
        f"- Lines: {fmt(logs['lines'])}, of which anomalies: {fmt(logs['anomaly_lines'])} "
        f"({logs['anomaly_lines'] / logs['lines']:.2%})",
        f"- Distinct masked messages: {fmt(logs['distinct_messages'])}; the top 1,000 cover "
        f"{logs['top_1000_line_coverage']:.2%} of lines",
        "- Messages with both labels inside a split, dropped: "
        f"{logs['conflicts_dropped']['messages']} "
        f"({fmt(logs['conflicts_dropped']['lines'])} lines)",
        f"- p99 token length of train messages: {logs['train_token_p99']}, so "
        f"`max_length` = {logs['max_length']}",
        "",
    ]
    lines += table(
        ["Split", "Unique rows", "Lines", "Anomaly lines"],
        [
            [name, fmt(s["rows"]), fmt(s["lines"]), fmt(s["anomaly_lines"])]
            for name, s in logs["splits"].items()
        ],
    )
    unseen, test = logs["unseen_test"], logs["splits"]["test"]
    lines += [
        f"Test messages never seen in train: {fmt(unseen['messages'])} messages, "
        f"{fmt(unseen['lines'])} lines ({unseen['lines'] / max(test['lines'], 1):.2%} of test "
        f"lines), {fmt(unseen['anomaly_lines'])} of them anomalies.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report on the processed training data.")
    parser.add_argument("--dryrun", action="store_true")
    args = parser.parse_args(argv)
    data = PROCESSED / "_dryrun" if args.dryrun else PROCESSED
    flows = read_json(data / "flows" / "flows_stats.json")
    logs = read_json(data / "logs" / "logs_stats.json")
    reconcile(flows)
    command = "uv run --group ml python -m eval.detection.data_report"
    target = HERE / ("dryrun_data_report.md" if args.dryrun else "data_report.md")
    target.write_text(
        render(flows, logs, command + (" --dryrun" if args.dryrun else "")),
        encoding="utf-8",
        newline="\n",
    )
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
