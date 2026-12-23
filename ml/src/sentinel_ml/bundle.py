"""A model bundle is a folder plus `manifest.json`: hashes, ONNX signature, provenance.

python -m sentinel_ml.bundle <bundle dir> [<bundle dir> ...]    # verify
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import onnx

from sentinel_ml.stages import read_json, write_json

MANIFEST = "manifest.json"
_PACKAGES = (
    "lightgbm",
    "scikit-learn",
    "imbalanced-learn",
    "torch",
    "transformers",
    "accelerate",
    "tokenizers",
    "onnx",
    "onnxruntime",
    "onnxmltools",
    "skl2onnx",
    "onnxscript",
    "polars",
    "pyarrow",
    "numpy",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def env_versions() -> dict[str, str]:
    found = {"python": platform.python_version(), "platform": platform.platform()}
    for name in _PACKAGES:
        try:
            found[name] = version(name)
        except PackageNotFoundError:
            continue
    return found


def git_revision() -> tuple[str, bool | None]:
    """(commit, has uncommitted changes). On Kaggle: read from the GIT_SHA file in the code."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, check=True
        ).stdout
        return commit, bool(status.strip())
    except (OSError, subprocess.CalledProcessError):
        for parent in Path(__file__).resolve().parents:
            stamp = parent / "GIT_SHA"
            if stamp.is_file():
                commit, _, dirty = stamp.read_text(encoding="utf-8").strip().partition(" ")
                return commit, dirty == "dirty"
        return "unknown", None


def signature(onnx_path: Path) -> dict[str, list[dict[str, Any]]]:
    graph = onnx.load(str(onnx_path), load_external_data=False).graph

    def describe(value: onnx.ValueInfoProto) -> dict[str, Any]:
        tensor = value.type.tensor_type
        return {
            "name": value.name,
            "type": onnx.TensorProto.DataType.Name(tensor.elem_type).lower(),
            "shape": [d.dim_value if d.HasField("dim_value") else None for d in tensor.shape.dim],
        }

    initial = {init.name for init in graph.initializer}
    return {
        "inputs": [describe(v) for v in graph.input if v.name not in initial],
        "outputs": [describe(v) for v in graph.output],
    }


def _files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.name != MANIFEST)


def write_manifest(folder: Path, model: str, dry_run: bool) -> dict[str, Any]:
    created = datetime.now(UTC)
    commit, dirty = git_revision()
    stats = folder / "data_stats.json"
    manifest = {
        "model": model,
        "version_tag": f"{created:%Y%m%d}-{commit[:7]}{'-dirty' if dirty else ''}",
        "git_sha": commit,
        "git_dirty": dirty,
        "dry_run": dry_run,
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": {p.relative_to(folder).as_posix(): sha256(p) for p in _files(folder)},
        "signature": {p.name: signature(p) for p in _files(folder) if p.suffix == ".onnx"},
        "env": env_versions(),
        "data_stats_sha256": sha256(stats) if stats.is_file() else None,
    }
    write_json(folder / MANIFEST, manifest)
    return manifest


class BundleError(RuntimeError):
    pass


def verify_bundle(folder: Path) -> dict[str, Any]:
    """Re-check every hash and ONNX signature. Returns the manifest."""
    path = folder / MANIFEST
    if not path.is_file():
        raise BundleError(f"no {MANIFEST} in {folder}")
    manifest: dict[str, Any] = read_json(path)
    listed: dict[str, str] = manifest["files"]
    present = {p.relative_to(folder).as_posix() for p in _files(folder)}
    problems = [f"missing file {name}" for name in sorted(set(listed) - present)]
    problems += [f"unlisted file {name}" for name in sorted(present - set(listed))]
    problems += [
        f"hash mismatch {name}"
        for name, digest in listed.items()
        if name in present and sha256(folder / name) != digest
    ]
    if not problems:
        problems += [
            f"ONNX signature changed in {name}"
            for name, expected in manifest["signature"].items()
            if signature(folder / name) != expected
        ]
    if problems:
        raise BundleError(f"{folder}: {'; '.join(problems)}")
    return manifest


def main(argv: list[str]) -> int:
    for name in argv:
        manifest = verify_bundle(Path(name))
        parity = json.loads((Path(name) / "parity.json").read_text(encoding="utf-8"))
        print(f"{manifest['model']}: {len(manifest['files'])} files verified")
        print(json.dumps(parity, indent=2))
        if not parity["passed"]:
            print(f"PARITY FAILED for {manifest['model']}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
