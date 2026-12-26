"""Split the waiting requests so that one subagent never holds the same case twice.

  uv run python -m eval.agents.split_batches

After `make llm-round`. A batch by model can hold a case's v1 and v2 request (or, for the judge,
the same case's reports from several runs), and whoever answers both could carry one into the
other. This writes one file per model and group into data/agents/exchange/split/: the k-th
request seen for a case and node goes to group k, so no file holds two of them.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from typing import Any

from sentinel_common.llm_exchange import SUBAGENT_MODELS, read_jsonl, write_jsonl

from eval.agents import common


def split(requests: list[dict[str, Any]]) -> dict[tuple[str, int], list[dict[str, Any]]]:
    """(model, group) -> requests. Order within a group follows the input."""
    seen: defaultdict[tuple[str, str, str], int] = defaultdict(int)
    groups: defaultdict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for request in requests:
        model = request["body"]["model"]
        key = (model, request["incident_id"], request["purpose"])
        groups[model, seen[key]].append(request)
        seen[key] += 1
    return dict(groups)


def main() -> int:
    cfg = common.config()
    directory = cfg.exchange_dir / "split"
    directory.mkdir(parents=True, exist_ok=True)
    for old in directory.glob("*.jsonl"):
        old.unlink()
    requests = [
        r for path in sorted(cfg.exchange_dir.glob("batch_*.jsonl")) for r in read_jsonl(path)
    ]
    for (model, group), chosen in sorted(split(requests).items()):
        path = directory / f"{model}_{group + 1}.jsonl"
        write_jsonl(path, chosen)
        print(f"{path}  {len(chosen)} requests  (subagent model: {SUBAGENT_MODELS[model]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
