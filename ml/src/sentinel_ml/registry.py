"""Verify a bundle, re-check parity on this machine, and register it in MLflow.

python -m sentinel_ml.registry import <bundle dir> [--promote]
python -m sentinel_ml.registry promote <model name> <version>
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException

from sentinel_ml import bundle, config
from sentinel_ml.export import parity
from sentinel_ml.logs.scoring import BATCH_ROWS
from sentinel_ml.stages import read_json

log = logging.getLogger("registry")

ARTIFACTS = Path("ml/artifacts")
EXPERIMENT = "sentinelstream"


def tracking_uri(env_file: Path = Path(".env")) -> str:
    """MLFLOW_TRACKING_URI from the environment, else from .env, else the default port."""
    if value := os.environ.get("MLFLOW_TRACKING_URI"):
        return value
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "MLFLOW_TRACKING_URI" and value.strip():
                return value.strip()
    return "http://127.0.0.1:5000"


def recheck_parity(folder: Path) -> list[parity.ParityResult]:
    """Run the parity sample through this machine's onnxruntime."""
    recorded: dict[str, Any] = read_json(folder / "parity.json")
    with np.load(folder / "parity_sample.npz") as stored:
        sample = {name: stored[name] for name in stored.files}
    if "logits" in sample:
        expected = sample.pop("logits")
        atol = recorded["fp32"]["atol"]
        fp32 = parity.run_onnx(folder / "model_fp32.onnx", sample, "logits", BATCH_ROWS)
        int8 = parity.run_onnx(folder / "model_int8.onnx", sample, "logits", BATCH_ROWS)
        agreement = float((fp32.argmax(1) == int8.argmax(1)).mean())
        if agreement < 0.99:
            raise SystemExit(f"int8 agrees with fp32 on only {agreement:.4f} of the sample")
        results = [parity.compare(expected, fp32, atol)]
    else:
        output = next(name for name in sample if name != "features")
        expected = sample.pop(output)
        atol, rtol = recorded["atol"], recorded["rtol"]
        fallback = 1e-4 if recorded["fallback_used"] else None
        actual = parity.run_onnx(folder / "model.onnx", sample, output)
        results = [parity.compare(expected, actual, atol, rtol, fallback)]
    failed = [r for r in results if not r.passed]
    if failed:
        raise SystemExit(f"local parity failed for {folder}: {failed}")
    return results


def flatten(value: Any, prefix: str = "") -> dict[str, float]:
    """Numeric leaves of a metrics.json as MLflow metric names."""
    if isinstance(value, dict):
        found: dict[str, float] = {}
        for key, item in value.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            found |= flatten(item, name.replace(" ", "_"))
        return found
    if isinstance(value, int | float) and not isinstance(value, bool):
        return {prefix: float(value)}
    return {}


def check_promotable(manifest: dict[str, Any]) -> None:
    """`import --promote` is for stand-in models only. Real ones are promoted after evaluation."""
    if manifest["model"] == "flow-clf-holdout":
        raise SystemExit("flow-clf-holdout is an evaluation model and is never promoted")
    if not manifest["dry_run"]:
        raise SystemExit(
            f"{manifest['model']} is a real model: promote it with `make ml-promote` "
            "after `make eval-detection`, not with --promote"
        )


def import_bundle(
    source: Path, artifacts: Path = ARTIFACTS, promote: bool = False
) -> tuple[str, str]:
    """Returns (registered model name, version). `promote` also sets the alias `production`."""
    manifest = bundle.verify_bundle(source)
    if promote:
        check_promotable(manifest)
    for result in recheck_parity(source):
        log.info("local parity ok: max diff %.3g over %d rows", result.max_abs_diff, result.rows)
    model, dry = manifest["model"], manifest["dry_run"]
    name = f"dryrun-{model}" if dry else model
    target = artifacts / "_dryrun" / model if dry else artifacts / model
    if target.resolve() != source.resolve():
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)

    client = MlflowClient(tracking_uri=tracking_uri())
    found = client.get_experiment_by_name(EXPERIMENT)
    experiment = found.experiment_id if found else client.create_experiment(EXPERIMENT)
    run = client.create_run(
        experiment,
        run_name=f"{name}-{manifest['version_tag']}",
        tags={"model": name, "git_sha": manifest["git_sha"], "dry_run": str(dry).lower()},
    )
    run_id = run.info.run_id
    for key in ("version_tag", "created_at", "data_stats_sha256"):
        client.log_param(run_id, key, manifest[key])
    for key, value in manifest["env"].items():
        client.log_param(run_id, f"env.{key}", value)
    for key, value in flatten(read_json(target / "metrics.json")).items():
        if "history" not in key:
            client.log_metric(run_id, key.replace("(", "").replace(")", ""), value)
    client.log_artifacts(run_id, str(target), artifact_path="bundle")
    client.set_terminated(run_id)

    try:
        client.create_registered_model(name)
    except MlflowException as error:
        if error.error_code != "RESOURCE_ALREADY_EXISTS":
            raise
    version = client.create_model_version(
        name, source=f"{run.info.artifact_uri}/bundle", run_id=run_id
    )
    client.set_registered_model_alias(name, "candidate", version.version)
    log.info("registered %s version %s with alias candidate", name, version.version)
    if promote:
        client.set_registered_model_alias(name, "production", version.version)
        log.info("%s version %s is now production (stand-in)", name, version.version)
    return name, str(version.version)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MLflow registry for model bundles.")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("import")
    add.add_argument("bundle", type=Path)
    add.add_argument(
        "--promote", action="store_true", help="also set alias production (dry-run bundles only)"
    )
    promote = commands.add_parser("promote")
    promote.add_argument("model")
    promote.add_argument("version")
    args = parser.parse_args(argv)
    config.setup_logging()
    # MLflow prints an emoji with the run link, which a cp1252 Windows console cannot encode.
    os.environ.setdefault("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "true")
    if args.command == "import":
        import_bundle(args.bundle, promote=args.promote)
    else:
        client = MlflowClient(tracking_uri=tracking_uri())
        client.set_registered_model_alias(args.model, "production", args.version)
        log.info("%s version %s is now production", args.model, args.version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
