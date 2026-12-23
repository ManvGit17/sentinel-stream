"""Run named stages once each, so an interrupted run resumes where it stopped."""

from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger("stages")


class Stages:
    """`<name>.done` marks a finished stage.

    Once one stage runs, every later one runs too: its inputs may have changed. A different
    `fingerprint` (other data, or dry versus full) throws the whole work folder away.
    """

    def __init__(self, work: Path, fingerprint: dict[str, Any]) -> None:
        self.work = work
        self.ran: list[str] = []
        self.skipped: list[str] = []
        state = work / "run.json"
        if state.is_file() and json.loads(state.read_text(encoding="utf-8")) != fingerprint:
            log.warning("inputs changed since the last run in %s; starting over", work)
            shutil.rmtree(work)
        work.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(fingerprint, indent=2) + "\n", encoding="utf-8")

    def run(self, name: str, action: Callable[[], None]) -> None:
        marker = self.work / f"{name}.done"
        if marker.is_file() and not self.ran:
            log.info("stage %s: already done, skipped", name)
            self.skipped.append(name)
            return
        marker.unlink(missing_ok=True)
        log.info("stage %s: running", name)
        action()
        marker.touch()
        self.ran.append(name)

    def summary(self) -> str:
        return f"ran: {', '.join(self.ran) or 'none'}; skipped: {', '.join(self.skipped) or 'none'}"


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
