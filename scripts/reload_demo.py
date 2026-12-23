"""Show a model hot reload without a restart (`make reload-demo`, needs the `app` profile up).

Re-imports and promotes the dry-run flow-clf and flow-ae bundles (new registry versions), waits
until the running flow-scorer reports both new versions on /metrics, and checks that the container
was not restarted and that no reload failed. The result goes to eval/scoring/hot_reload.json and
into eval/scoring/report.md.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentinel_ml import registry

from eval.scoring import check_scoring

ROOT = Path(__file__).resolve().parent.parent
METRICS = "http://127.0.0.1:9102/metrics"
BUNDLES = {"flow-clf": "dryrun-flow-clf", "flow-ae": "dryrun-flow-ae"}
POLL_S = 30
INFO = re.compile(r'^model_info\{model="([^"]+)",version="([^"]+)"\} 1\.0$', re.MULTILINE)
FAILURES = re.compile(r"^model_reload_failures_total\{[^}]*\} ([0-9.]+)$", re.MULTILINE)


def scrape() -> tuple[dict[str, str], float]:
    with urllib.request.urlopen(METRICS, timeout=10) as response:
        text = response.read().decode()
    serving = dict(INFO.findall(text))
    return serving, sum(float(v) for v in FAILURES.findall(text))


def started_at() -> str:
    out = subprocess.run(
        ["docker", "compose", "ps", "-q", "flow-scorer"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    inspected = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.StartedAt}}", out],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return inspected


def main() -> int:
    # MLflow prints an emoji with the run link, which a cp1252 Windows console cannot encode.
    os.environ.setdefault("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "true")
    before, failures_before = scrape()
    first_start = started_at()
    old = {name: before.get(registered, "?") for name, registered in BUNDLES.items()}
    print(f"serving before: {before}; started {first_start}")

    for name in BUNDLES:
        registry.import_bundle(ROOT / "ml" / "artifacts" / "_dryrun" / name, promote=True)

    begun = time.monotonic()
    timeout = 3 * POLL_S
    now: dict[str, str] = before
    while time.monotonic() - begun < timeout:
        now, failures_after = scrape()
        if all(now.get(r) not in (None, old[n]) for n, r in BUNDLES.items()):
            break
        time.sleep(2)
    seconds = round(time.monotonic() - begun, 1)
    now, failures_after = scrape()
    swapped = all(now.get(r) not in (None, old[n]) for n, r in BUNDLES.items())
    restarts = 0 if started_at() == first_start else 1
    result: dict[str, Any] = {
        "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "versions": {n: {"old": old[n], "new": now.get(r, "?")} for n, r in BUNDLES.items()},
        "seconds_to_swap": seconds,
        "restarts": restarts,
        "failures_before": failures_before,
        "failures_after": failures_after,
        "passed": swapped and restarts == 0 and failures_after == failures_before,
    }
    check_scoring.HOT_RELOAD.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    report = check_scoring.REPORT
    base = report.read_text(encoding="utf-8") if report.is_file() else "# Scoring check\n"
    report.write_text(check_scoring.with_hot_reload(base, result), encoding="utf-8", newline="\n")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
