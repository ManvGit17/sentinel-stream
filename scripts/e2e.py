"""The Playwright smoke test against the running stack (`make e2e`).

Prepares the stack as `make demo` does (scripted backend, replay, scenario s1), then runs
console/e2e/smoke.spec.ts. The analyst's password goes to Playwright in its environment only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import httpx

from scripts.ch_migrate import ROOT, read_env
from scripts.demo import CONSOLE, Failed, Run, prepared

PLAYWRIGHT = ["--yes", "pnpm@12.30.1", "--dir", "console", "exec", "playwright", "test"]


def main(argv: list[str] | None = None) -> int:
    extra = list(sys.argv[1:] if argv is None else argv)
    npx = shutil.which("npx")
    if npx is None:
        print("error: npx is not installed", file=sys.stderr)
        return 1
    try:
        with prepared(Run()) as stack:
            env = {
                **os.environ,
                "BASE_URL": CONSOLE,
                "E2E_USERNAME": "analyst",
                "E2E_PASSWORD": read_env()["GATEWAY_ANALYST_PASSWORD"],
                "E2E_INCIDENT_KEY": stack.source,
            }
            code = subprocess.run(
                [npx, *PLAYWRIGHT, *extra], cwd=ROOT, env=env, check=False
            ).returncode
    except (Failed, httpx.HTTPError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print("The agent service is still scripted. Back to the exchange: make agents-exchange")
    return code


if __name__ == "__main__":
    sys.exit(main())
