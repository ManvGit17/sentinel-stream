"""An optional human check of the judge (`make agent-judge-review`).

  make agent-judge-review                          # show 8 blinded reports, chosen with a seed
  make agent-judge-review ARGS="--score h1 4 3 4 5"   # grounding technique response clarity

Score them before reading quality_report.md. Uses the judge's own rubric (judge_prompt.md).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from eval.agents import cases, common
from eval.agents.judge import CRITERIA, PROMPT, judge_input
from eval.agents.run_quality import OUTPUTS

HUMAN = common.HERE / "judge_human.json"
SAMPLE = 8
SEED = 17


def sample(outputs: Mapping[str, Mapping[str, Any]]) -> list[tuple[str, str, str]]:
    """(label shown, run, case id): the same 8 every time, in an order that hides the run."""
    keys = sorted((run, case) for run, results in outputs.items() for case in results)
    picked = random.Random(SEED).sample(keys, min(SAMPLE, len(keys)))  # noqa: S311
    return [(f"h{n}", run, case) for n, (run, case) in enumerate(picked, 1)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score blinded reports yourself.")
    parser.add_argument("--score", nargs=5, metavar=("ID", "G", "T", "R", "C"))
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    outputs = common.read_json(OUTPUTS)
    if not outputs:
        raise SystemExit("no finished runs: run `make eval-agents` first")
    chosen = sample(outputs)
    scored = common.read_json(HUMAN) or {}
    if args.score:
        label, *numbers = args.score
        if label not in {c[0] for c in chosen}:
            parser.error(f"unknown id {label}")
        values = [int(n) for n in numbers]
        if not all(1 <= v <= 5 for v in values):
            parser.error("scores are 1 to 5")
        scored[label] = dict(zip(CRITERIA, values, strict=True))
        common.write_json(HUMAN, scored)
    else:
        by_id = {c["id"]: c for c in cases.load_cases()}
        print(PROMPT.read_text(encoding="utf-8"))
        for label, run, case in chosen:
            print(f"\n===================== {label}")
            print(
                json.dumps(
                    json.loads(judge_input(by_id[case], outputs[run][case])),
                    indent=2,
                    ensure_ascii=False,
                )
            )
    print(f"\n{len(scored)} of {len(chosen)} scored.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
