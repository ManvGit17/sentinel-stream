"""Where model bundles come from: the MLflow registry (REST, standard library only) or a folder.

Only four GET endpoints are used, so there is no HTTP client dependency (ADR 0014):
  /api/2.0/mlflow/registered-models/alias        which version an alias points at
  /api/2.0/mlflow/runs/get                       fallback when the source is not an artifact URI
  /api/2.0/mlflow-artifacts/artifacts?path=      list a folder
  /api/2.0/mlflow-artifacts/artifacts/<path>     download one file
"""

from __future__ import annotations

import json
import logging
import shutil
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from scorers import bundle

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0
CHUNK = 1 << 20
SCHEME = "mlflow-artifacts:/"


@dataclass(frozen=True)
class Resolved:
    name: str  # what the alert's model_version calls the model
    version: str
    source: str
    run_id: str = ""


class Source(Protocol):
    def resolve(self, name: str, alias: str) -> Resolved: ...
    def fetch(self, resolved: Resolved, cache_dir: Path) -> Path:
        """A verified bundle folder for this version."""
        ...


class DirSource:
    """One bundle folder per model, no polling (tests, the benchmark, the integration test)."""

    def __init__(self, folders: dict[str, Path]) -> None:
        self._folders = folders

    def resolve(self, name: str, alias: str) -> Resolved:
        folder = self._folders[name]
        manifest = bundle.load_manifest(folder)
        return Resolved(manifest["model"], manifest["version_tag"], str(folder))

    def fetch(self, resolved: Resolved, cache_dir: Path) -> Path:
        folder = Path(resolved.source)
        bundle.verify_files(folder)
        return folder


class MlflowSource:
    def __init__(self, tracking_uri: str, timeout_s: float = TIMEOUT_S) -> None:
        self._base = tracking_uri.rstrip("/")
        self._timeout = timeout_s

    def _open(self, path: str, params: dict[str, str] | None = None) -> Any:
        url = self._base + path + (f"?{urllib.parse.urlencode(params)}" if params else "")
        return urllib.request.urlopen(url, timeout=self._timeout)  # noqa: S310  (http to MLflow)

    def _json(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        with self._open(path, params) as response:
            data: dict[str, Any] = json.load(response)
        return data

    def resolve(self, name: str, alias: str) -> Resolved:
        found = self._json(
            "/api/2.0/mlflow/registered-models/alias", {"name": name, "alias": alias}
        )["model_version"]
        return Resolved(name, str(found["version"]), found["source"], found.get("run_id", ""))

    def _artifact_path(self, resolved: Resolved) -> str:
        """The path of the bundle folder inside the artifact store."""
        source = resolved.source
        if not source.startswith(SCHEME):
            # models:/ or runs:/ ... : ask for the run and use its artifact folder.
            run = self._json("/api/2.0/mlflow/runs/get", {"run_id": resolved.run_id})["run"]
            source = f"{run['info']['artifact_uri'].rstrip('/')}/bundle"
            if not source.startswith(SCHEME):
                raise bundle.BundleError(f"cannot read artifacts from {source}")
        return source.removeprefix(SCHEME).strip("/")

    def _list(self, folder: str) -> list[tuple[str, bool]]:
        files = self._json("/api/2.0/mlflow-artifacts/artifacts", {"path": folder}).get("files", [])
        return [(item["path"].rsplit("/", 1)[-1], bool(item.get("is_dir"))) for item in files]

    def _download(self, remote: str, target: Path) -> None:
        quoted = urllib.parse.quote(remote)
        with self._open(f"/api/2.0/mlflow-artifacts/artifacts/{quoted}") as response:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as out:
                while chunk := response.read(CHUNK):  # streamed: a model is never held whole
                    out.write(chunk)

    def _download_tree(self, remote: str, target: Path) -> None:
        for name, is_dir in self._list(remote):
            if is_dir:
                self._download_tree(f"{remote}/{name}", target / name)
            else:
                self._download(f"{remote}/{name}", target / name)

    def fetch(self, resolved: Resolved, cache_dir: Path) -> Path:
        final = cache_dir / resolved.name / resolved.version
        if final.is_dir():
            try:
                bundle.verify_files(final)
                return final
            except bundle.BundleError:
                shutil.rmtree(final, ignore_errors=True)
        tmp = final.with_name(f"{resolved.version}.tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            self._download_tree(self._artifact_path(resolved), tmp)
            bundle.verify_files(tmp)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)  # a half-downloaded bundle is never used
            raise
        tmp.rename(final)
        log.info("downloaded %s version %s", resolved.name, resolved.version)
        return final
