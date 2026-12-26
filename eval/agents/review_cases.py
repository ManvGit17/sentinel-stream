"""Show the agent evaluation cases and record the owner's verification.

  make agent-cases-review ARGS="--unverified"
  make agent-cases-review ARGS="--only c01,c07"
  make agent-cases-review ARGS="--mark c01,c03-c07"
  make agent-cases-review ARGS='--note c12 "severity should be high"'

It changes only `verified` and `verified_note`, never a scenario or a label.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.agents.cases import CASES, load_cases, severity_of


def expand_ids(spec: str, known: Sequence[str]) -> list[str]:
    """'c01,c04-c06' -> ids. Unknown ids and backward ranges are errors."""
    chosen: list[str] = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        match = re.fullmatch(r"c(\d+)-c(\d+)", part)
        if match:
            first, last = int(match[1]), int(match[2])
            if last < first:
                raise ValueError(f"backward range {part}")
            wanted = [f"c{n:02d}" for n in range(first, last + 1)]
        else:
            wanted = [part]
        if unknown := [i for i in wanted if i not in known]:
            raise ValueError(f"unknown ids: {', '.join(unknown)}")
        chosen += wanted
    return chosen


def save_cases(cases: Sequence[Mapping[str, Any]], path: Path = CASES) -> None:
    path.write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases),
        encoding="utf-8",
        newline="\n",
    )


def show(case: Mapping[str, Any]) -> None:
    mark = "verified" if case["verified"] else "NOT verified"
    key = case["correlation_key"]
    print(f"\n=== {case['id']} [{case['category']}] {mark}: {case['title']}")
    print(f"Scenario: {case['scenario']}")
    print(
        f"Key:      {key['type']} {key['value']} (correlator severity: "
        f"{severity_of(case['alerts'])})"
    )
    for alert in case["alerts"]:
        print(
            f"Alerts:   {alert['count']} x {alert['kind']}:{alert['label']} "
            f"{alert.get('src_ip') or ''} -> {alert.get('dst_ip') or alert.get('host') or ''} "
            f"over {alert['spread_s']} s, score {alert['score']}"
        )
    for line in case["context_logs"]:
        print(f"Log:      [{line['host']}] {line['line']}")
    for flow in case["context_flows"]:
        print(
            f"Flows:    {flow['count']} x {flow['src_ip']} -> {flow['dst_ip']}:{flow['dst_port']}"
        )
    expected = case["expected"]
    print(
        f"EXPECTED: {expected['verdict']}, {expected['severity']}, "
        f"{', '.join(expected['techniques']) or 'no technique'}"
    )
    print(f"Why:      {case['label_rule']}")
    if case["verified_note"]:
        print(f"Your note: {case['verified_note']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify the agent evaluation cases.")
    parser.add_argument("--only", help="ids to show, e.g. c01,c04-c06")
    parser.add_argument("--unverified", action="store_true", help="show only unverified cases")
    parser.add_argument("--mark", help="set verified on these ids")
    parser.add_argument("--note", nargs=2, metavar=("ID", "TEXT"), help="set verified_note")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    cases = load_cases()
    known = [c["id"] for c in cases]
    try:
        marked = expand_ids(args.mark, known) if args.mark else []
        noted = expand_ids(args.note[0], known) if args.note else []
        only = expand_ids(args.only, known) if args.only else None
    except ValueError as error:
        parser.error(str(error))

    if marked or noted:
        for case in cases:
            if case["id"] in marked:
                case["verified"] = True
            if case["id"] in noted:
                case["verified_note"] = args.note[1]
        save_cases(cases)
    else:
        for case in cases:
            if (only is None or case["id"] in only) and not (args.unverified and case["verified"]):
                show(case)
    verified = sum(c["verified"] for c in cases)
    print(f"\n{verified} of {len(cases)} cases verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
