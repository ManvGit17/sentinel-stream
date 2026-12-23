from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest
from scorers import bundle
from scorers.registry import MlflowSource, Resolved

from tests.scorers.stubs import make_clf

PREFIX = "/api/2.0/mlflow-artifacts/artifacts"
ARTIFACTS = "1/run1/artifacts/bundle"


class FakeMlflow(ThreadingHTTPServer):
    def __init__(self, root: Path, source: str, fail_on: str | None = None) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.root, self.source, self.fail_on = root, source, fail_on


class Handler(BaseHTTPRequestHandler):
    server: FakeMlflow

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path == "/api/2.0/mlflow/registered-models/alias":
            model = {"version": "3", "source": self.server.source, "run_id": "run1"}
            self._reply(200, json.dumps({"model_version": model}).encode())
        elif url.path == "/api/2.0/mlflow/runs/get":
            info = {"artifact_uri": "mlflow-artifacts:/1/run1/artifacts"}
            self._reply(200, json.dumps({"run": {"info": info}}).encode())
        elif url.path == PREFIX:
            folder = self.server.root / query["path"][0]
            files = [{"path": p.name, "is_dir": p.is_dir()} for p in sorted(folder.iterdir())]
            self._reply(200, json.dumps({"files": files}).encode())
        elif url.path.startswith(PREFIX + "/"):
            target = self.server.root / unquote(url.path[len(PREFIX) + 1 :])
            if target.name == self.server.fail_on:
                self._reply(500, b"boom")
            else:
                self._reply(200, target.read_bytes())
        else:
            self._reply(404, b"")

    def log_message(self, format: str, *args: object) -> None:
        return None


def serve(
    tmp_path: Path, source: str = f"mlflow-artifacts:/{ARTIFACTS}", fail_on: str | None = None
) -> Iterator[tuple[str, FakeMlflow]]:
    root = tmp_path / "store"
    make_clf(root / ARTIFACTS)
    server = FakeMlflow(root, source, fail_on)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.shutdown()


@pytest.fixture
def mlflow(tmp_path: Path) -> Iterator[tuple[str, FakeMlflow]]:
    yield from serve(tmp_path)


def test_resolve_download_and_rename(mlflow: tuple[str, FakeMlflow], tmp_path: Path) -> None:
    uri, _ = mlflow
    source = MlflowSource(uri)
    resolved = source.resolve("flow-clf", "production")
    assert (resolved.name, resolved.version) == ("flow-clf", "3")
    cache = tmp_path / "cache"
    folder = source.fetch(resolved, cache)
    assert folder == cache / "flow-clf" / "3"
    assert not (cache / "flow-clf" / "3.tmp").exists()
    bundle.verify_files(folder)


def test_an_error_leaves_no_partial_folder(tmp_path: Path) -> None:
    for uri, _ in serve(tmp_path, fail_on="model.txt"):
        source = MlflowSource(uri)
        resolved = source.resolve("flow-clf", "production")
        with pytest.raises(OSError):
            source.fetch(resolved, tmp_path / "cache")
        assert list((tmp_path / "cache" / "flow-clf").iterdir()) == []


def test_a_models_uri_falls_back_to_the_run(tmp_path: Path) -> None:
    for uri, _ in serve(tmp_path, source="models:/m-123"):
        source = MlflowSource(uri)
        folder = source.fetch(source.resolve("flow-clf", "production"), tmp_path / "cache")
        bundle.verify_files(folder)


def test_a_cached_good_folder_is_reused(mlflow: tuple[str, FakeMlflow], tmp_path: Path) -> None:
    uri, server = mlflow
    source = MlflowSource(uri)
    resolved = source.resolve("flow-clf", "production")
    first = source.fetch(resolved, tmp_path / "cache")
    server.shutdown()  # no server: a second fetch must not need one
    assert (
        source.fetch(
            Resolved(*[resolved.name, resolved.version, resolved.source]), tmp_path / "cache"
        )
        == first
    )
