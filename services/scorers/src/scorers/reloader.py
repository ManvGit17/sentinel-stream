"""Hold the serving model and replace it when the registry alias moves (ADR 0014).

A unit is one or more registered models that must change together (the flow classifier and its
autoencoder). The batch handler reads `current` once per batch, so every event in a batch is scored
by one version. A swap is one reference assignment.
"""

from __future__ import annotations

import json
import logging
import random
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from scorers import bundle, metrics
from scorers.registry import Resolved, Source

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Member:
    """One model of the unit: what it is called in alerts, its version and its bundle folder."""

    name: str
    version: str
    folder: Path

    @property
    def label(self) -> str:
        return f"{self.name}@{self.version}"


class NoModelError(RuntimeError):
    """Nothing could be loaded and nothing was cached."""


class ModelHolder[T]:
    def __init__(
        self,
        names: Sequence[str],
        source: Source,
        alias: str,
        build: Callable[[Mapping[str, Member]], T],
        cache_dir: Path,
        poll_s: float,
        persist: bool = True,
        on_swap: Callable[[T], None] | None = None,
    ) -> None:
        self._names = list(names)
        self._source = source
        self._alias = alias
        self._build = build
        self._cache_dir = cache_dir
        self._poll_s = poll_s
        self._persist = persist
        self._on_swap = on_swap
        self._current: T | None = None
        self._versions: dict[str, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._unit = "+".join(self._names)

    @property
    def current(self) -> T:
        if self._current is None:
            raise NoModelError("no model loaded")
        return self._current

    @property
    def versions(self) -> dict[str, str]:
        return dict(self._versions)

    # ---- loading

    def start(self) -> None:
        """Load at startup, from the registry or else the last good copy. Raises NoModelError."""
        try:
            self._load(self._resolve())
            return
        except Exception as exc:
            log.warning("startup load from the registry failed: %s", exc)
        try:
            self._load(self._from_cache())
            log.warning("serving the last cached models for %s; will keep polling", self._unit)
        except Exception as exc:
            raise NoModelError(f"no registry and no usable cache for {self._unit}: {exc}") from exc

    def _resolve(self) -> dict[str, Resolved]:
        return {name: self._source.resolve(name, self._alias) for name in self._names}

    def _from_cache(self) -> dict[str, Resolved]:
        found = {}
        for name in self._names:
            record = bundle.read_json(self._cache_dir / name / "current.json")
            found[name] = Resolved(record["name"], record["version"], "")
        return found

    def _load(self, resolved: dict[str, Resolved]) -> None:
        members = {}
        for name, item in resolved.items():
            folder = (
                self._source.fetch(item, self._cache_dir)
                if item.source
                else (self._verified_cache(item))
            )
            members[name] = Member(item.name, item.version, folder)
        model = self._build(members)  # raises when a check fails; nothing has changed yet
        old = dict(self._versions)
        self._current = model  # the swap
        self._versions = {name: m.version for name, m in members.items()}
        for name, member in members.items():
            if old.get(name) and old[name] != member.version:
                metrics.MODEL_INFO.labels(name, old[name]).set(0)
            metrics.MODEL_INFO.labels(name, member.version).set(1)
        if old and old != self._versions:
            metrics.MODEL_RELOADS.labels(self._unit).inc()
            log.info(
                "model swapped",
                extra={"model": self._unit, "old_version": old, "new_version": self._versions},
            )
        if self._on_swap and old != self._versions:
            self._on_swap(model)
        if self._persist:
            self._remember(members)

    def _verified_cache(self, item: Resolved) -> Path:
        folder = self._cache_dir / item.name / item.version
        bundle.verify_files(folder)
        return folder

    def _remember(self, members: Mapping[str, Member]) -> None:
        for name, member in members.items():
            path = self._cache_dir / name / "current.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            record = {"name": member.name, "version": member.version}
            tmp.write_text(json.dumps(record), encoding="utf-8")
            tmp.replace(path)

    # ---- polling

    def reload_once(self) -> bool:
        """Check the alias once. True if a new version is now serving."""
        try:
            resolved = self._resolve()
            if {n: r.version for n, r in resolved.items()} == self._versions:
                return False
            self._load(resolved)
            return True
        except Exception as exc:
            metrics.MODEL_RELOAD_FAILURES.labels(self._unit).inc()
            log.error("model reload failed, keeping the current one: %s", exc)
            return False

    def _poll(self) -> None:
        while not self._stop.wait(self._poll_s * random.uniform(0.8, 1.2)):  # noqa: S311
            self.reload_once()

    def start_polling(self) -> None:
        self._thread = threading.Thread(target=self._poll, daemon=True, name=f"poll-{self._unit}")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
