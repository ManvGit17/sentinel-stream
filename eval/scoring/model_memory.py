"""Peak memory of the scorers with full-size stand-in models (`make scorer-memory`).

  uv run --group ml python -m eval.scoring.model_memory build
  uv run python -m eval.scoring.model_memory measure

`build` writes bundles whose networks have the size of the real ones and random weights: the
DistilBERT of the log model, exported and quantised by training's own code, and a LightGBM flow
classifier with training's parameters. `measure` loads each in a throwaway container of the scorer
image, scores full batches, then loads a second copy while the first is still held (what a hot
reload does) and reads the container's peak. The Kafka consumer is not running, so its buffers are
not in the number. The models are random: nothing here says anything about their quality.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent  # not parents[2]: /probe.py has none
OUT = ROOT / "dist" / "scorer-memory"
DRY = ROOT / "ml" / "artifacts" / "_dryrun"
REPORT = Path(__file__).resolve().parent / "memory.md"
RESULT = Path(__file__).resolve().parent / "memory.json"
IMAGE = "sentinelstream/scorers:dev"
MAX_LENGTH = 128
SCORE_BATCH = 64  # BaseConsumer's max_batch
BATCHES = 4
CONTAINER_LIMIT = "3g"
FLOW_ROUNDS = 300  # training allows 3,000 and stops early; its real number is not known yet
HEADROOM = 1.25
ROUND_TO = 64  # MiB
MARK = "RESULT "


# ---- inside the container: only what the scorer image holds


def _peaks() -> dict[str, float]:
    status = Path("/proc/self/status").read_text(encoding="utf-8")
    hwm = next(line for line in status.splitlines() if line.startswith("VmHWM:"))
    cgroup = int(Path("/sys/fs/cgroup/memory.peak").read_text(encoding="utf-8"))
    return {
        "process_mib": round(int(hwm.split()[1]) / 1024, 1),
        "cgroup_mib": round(cgroup / 1024**2, 1),
    }


def _log_lines(rng: random.Random, count: int) -> list[tuple[str, str]]:
    """Unique BGL lines far longer than the model reads, so every row is MAX_LENGTH tokens."""
    words = ["error", "kernel", "cache", "memory", "link", "node", "card", "parity", "interrupt"]
    header = "- 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.675872 R02 RAS"
    return [
        ("BGL", f"{header} KERNEL INFO {' '.join(rng.choices(words, k=MAX_LENGTH * 2))}")
        for _ in range(count)
    ]


def _inside_log(folder: Path) -> list[dict[str, Any]]:
    import scorers.cli  # noqa: F401  (everything the service imports)
    from scorers import logs
    from scorers.reloader import Member

    steps = [{"step": "imports", **_peaks()}]
    members = {"log": Member("log-clf", "1", folder)}
    rng = random.Random(7)  # noqa: S311
    held = []
    for name in ("first model", "second model, first still held"):
        model = logs.load_model(members, "log", "model_int8.onnx", 2, logs.TemplateCache(50_000))
        held.append(model)
        steps.append({"step": f"{name}: loaded and checked", **_peaks()})
        for _ in range(BATCHES):
            model.score(_log_lines(rng, SCORE_BATCH))
        steps.append({"step": f"{name}: {BATCHES} batches of {SCORE_BATCH}", **_peaks()})
    return steps


def _inside_flow(folder: Path, check_batch: int | None) -> list[dict[str, Any]]:
    import numpy as np
    import scorers.cli  # noqa: F401  (everything the service imports)
    from scorers import bundle, flows
    from scorers.reloader import Member

    if check_batch is not None:
        bundle.BATCH = check_batch
    steps = [{"step": "imports", **_peaks()}]
    members = {
        "clf": Member("flow-clf", "1", folder / "flow-clf"),
        "ae": Member("flow-ae", "1", folder / "flow-ae"),
    }
    held = []
    for name in ("first pair", "second pair, first still held"):
        pair = flows.load_models(members, "clf", "ae", 2)
        held.append(pair)
        steps.append({"step": f"{name}: loaded and checked", **_peaks()})
        matrix = np.random.default_rng(7).random((SCORE_BATCH, len(pair.features)), np.float32)
        for _ in range(BATCHES):
            decision = pair.decide(matrix)
            pair.explain(matrix[:32], [pair.attack_class(p) for p in decision.probabilities[:32]])
        steps.append({"step": f"{name}: {BATCHES} batches of {SCORE_BATCH} and SHAP", **_peaks()})
    return steps


def inside(kind: str, folder: Path, check_batch: int | None) -> int:
    steps = _inside_log(folder) if kind == "log" else _inside_flow(folder, check_batch)
    print(MARK + json.dumps(steps))
    return 0


# ---- build (host, ml group)


def build_log(out: Path) -> dict[str, Any]:
    import shutil

    import numpy as np
    import torch
    from onnxruntime.quantization import QuantType, quantize_dynamic
    from sentinel_common.log_model import BATCH_ROWS
    from sentinel_ml import bundle
    from sentinel_ml.export import parity
    from sentinel_ml.logs import train
    from transformers import DistilBertConfig, DistilBertForSequenceClassification

    torch.manual_seed(7)
    settings = DistilBertConfig()  # the defaults are distilbert-base-uncased's sizes
    settings._attn_implementation = "eager"
    settings.num_labels = 2
    model = DistilBertForSequenceClassification(settings)
    model.train(False)
    with torch.no_grad():  # a clear winner, so int8 and fp32 agree on the class
        model.classifier.bias.copy_(torch.tensor([5.0, -5.0]))
    folder = out / "log-clf"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    fp32 = folder / "model_fp32.onnx"
    batch, sequence = torch.export.Dim("batch"), torch.export.Dim("sequence", max=512)
    ids = torch.randint(1000, 20000, (2, MAX_LENGTH))
    torch.onnx.export(
        train.Logits(model).train(False),
        (ids, torch.ones_like(ids)),
        str(fp32),
        input_names=["input_ids", "attention_mask"],
        output_names=["logits"],
        dynamic_shapes={
            "input_ids": {0: batch, 1: sequence},
            "attention_mask": {0: batch, 1: sequence},
        },
        opset_version=18,
        dynamo=True,
        external_data=False,
    )
    quantize_dynamic(fp32, folder / "model_int8.onnx", weight_type=QuantType.QInt8)
    rows = np.random.default_rng(7).integers(1000, 20000, (512, MAX_LENGTH), dtype=np.int64)
    sample: dict[str, Any] = {"input_ids": rows, "attention_mask": np.ones_like(rows)}
    logits = parity.run_onnx(fp32, sample, "logits", BATCH_ROWS)
    np.savez_compressed(folder / "parity_sample.npz", logits=logits, **sample)
    (folder / "parity.json").write_text(json.dumps({"fp32": {"atol": 1e-4}, "passed": True}))
    shutil.copyfile(DRY / "log-clf" / "tokenizer.json", folder / "tokenizer.json")
    (folder / "preprocess.json").write_text(
        json.dumps(
            {
                "normalizer": "sentinel_common.logmask.normalize",
                "max_length": MAX_LENGTH,
                "pad_token_id": 0,
                "labels": ["normal", "anomaly"],
            }
        )
    )
    sizes = {p.name: round(p.stat().st_size / 1024**2, 1) for p in sorted(folder.glob("*.onnx"))}
    bundle.write_manifest(folder, "log-clf", True)
    return {"parity_rows": 512, "max_length": MAX_LENGTH, "onnx_mib": sizes}


def build_flow(out: Path, rounds: int) -> dict[str, Any]:
    import shutil

    import lightgbm as lgb
    import numpy as np
    from sentinel_ml import bundle
    from sentinel_ml.export import parity
    from sentinel_ml.flows import train

    target = out / "flow"
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(DRY / "flow-ae", target / "flow-ae")  # its size does not depend on the data
    folder = target / "flow-clf"
    shutil.copytree(DRY / "flow-clf", folder)
    features = len(json.loads((folder / "feature_list.json").read_text()))
    classes = len(json.loads((folder / "classes.json").read_text()))
    rng = np.random.default_rng(7)
    x = rng.random((20_000, features), np.float32)
    y = rng.integers(0, classes, len(x))  # noise, so every tree grows all its leaves
    params = {**train.LGB_PARAMS, "num_class": classes, "num_threads": 4}
    booster = lgb.train(params, lgb.Dataset(x, label=y), num_boost_round=rounds)
    train.save_booster(booster, folder / "model.txt")
    train.export_booster(folder / "model.txt", features, folder / "model.onnx")
    sample = train.parity_rows(x)
    probabilities = parity.run_onnx(
        folder / "model.onnx", {"features": sample}, "probabilities", 4096
    )
    np.savez_compressed(folder / "parity_sample.npz", features=sample, probabilities=probabilities)
    (folder / "parity.json").write_text(
        json.dumps({"atol": 1e-5, "rtol": 1e-4, "fallback_used": False, "passed": True})
    )
    bundle.write_manifest(folder, "flow-clf", True)
    return {
        "rounds": rounds,
        "classes": classes,
        "features": features,
        "trees": booster.num_trees(),
        "model_onnx_mib": round((folder / "model.onnx").stat().st_size / 1024**2, 1),
        "model_txt_mib": round((folder / "model.txt").stat().st_size / 1024**2, 1),
    }


def build(rounds: int, only: str) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "built.json"
    built = json.loads(path.read_text()) if path.is_file() else {}
    if only in ("both", "log"):
        built["log"] = build_log(OUT)
    if only in ("both", "flow"):
        built["flow"] = build_flow(OUT, rounds)
    path.write_text(json.dumps(built, indent=2) + "\n")
    print(json.dumps(built, indent=2))
    return 0


# ---- measure (host)


def run_in_container(kind: str, check_batch: int | None = None) -> list[dict[str, Any]]:
    folder = OUT / ("log-clf" if kind == "log" else "flow")
    command = [
        "docker", "run", "--rm", "--memory", CONTAINER_LIMIT, "--network", "none",
        "-v", f"{folder}:/bundle:ro",
        "-v", f"{Path(__file__).resolve()}:/probe.py:ro",
        IMAGE, "python", "/probe.py", "inside", kind, "/bundle",
    ]  # fmt: skip
    if check_batch is not None:
        command += ["--check-batch", str(check_batch)]
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    done = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
    line = next((x for x in done.stdout.splitlines() if x.startswith(MARK)), None)
    if done.returncode or line is None:
        hint = " (137: killed, out of memory)" if done.returncode == 137 else ""
        raise SystemExit(f"probe {kind} exited {done.returncode}{hint}:\n{done.stderr[-2000:]}")
    steps: list[dict[str, Any]] = json.loads(line.removeprefix(MARK))
    return steps


def limit_mib(peak: float) -> int:
    """The measured peak plus 25%, rounded up."""
    return math.ceil(peak * HEADROOM / ROUND_TO) * ROUND_TO


def render(result: dict[str, Any]) -> str:
    built = result["built"]
    lines = [
        "# Scorer memory with full-size stand-in models",
        "",
        f"Measured {result['measured_at']} by `{result['command']}` in the `{IMAGE}` image.",
        "The models have the size of the real ones and random weights. The Kafka consumer was not",
        "running. Peaks are cumulative: each row is the highest value up to that step.",
        "",
        f"Log model: int8 {built['log']['onnx_mib']['model_int8.onnx']} MiB, "
        f"{built['log']['max_length']} tokens, {built['log']['parity_rows']}-row check.",
        f"Flow classifier: {built['flow']['rounds']} rounds, {built['flow']['trees']} trees, "
        f"{built['flow']['model_onnx_mib']} MiB ONNX. **The real number of rounds is not known "
        "yet** (training allows 3,000 and stops early).",
    ]
    for run in result["runs"]:
        lines += ["", f"## {run['name']}", "", "| Step | Process peak MiB | Container peak MiB |"]
        lines.append("| --- | --- | --- |")
        lines += [f"| {s['step']} | {s['process_mib']} | {s['cgroup_mib']} |" for s in run["steps"]]
    lines += ["", "## Limits", "", "Highest container peak plus 25%, rounded up to 64 MiB.", ""]
    lines += ["| Scorer | Peak MiB | Limit MiB |", "| --- | --- | --- |"]
    lines += [f"| {k} | {v['peak_mib']} | {v['limit_mib']} |" for k, v in result["limits"].items()]
    return "\n".join(lines) + "\n"


def measure() -> int:
    built = json.loads((OUT / "built.json").read_text())
    runs: list[dict[str, Any]] = [
        {"name": "log-scorer", "steps": run_in_container("log")},
        {"name": "flow-scorer, check in batches of 4096", "steps": run_in_container("flow")},
        {"name": "flow-scorer, check in batches of 16", "steps": run_in_container("flow", 16)},
    ]
    peaks = {
        "log-scorer": runs[0]["steps"][-1]["cgroup_mib"],
        "flow-scorer": runs[1]["steps"][-1]["cgroup_mib"],
    }
    result: dict[str, Any] = {
        "measured_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"),
        "command": "make scorer-memory",
        "built": built,
        "runs": runs,
        "limits": {k: {"peak_mib": v, "limit_mib": limit_mib(v)} for k, v in peaks.items()},
    }
    RESULT.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    REPORT.write_text(render(result), encoding="utf-8", newline="\n")
    print(render(result))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build")
    builder.add_argument("--rounds", type=int, default=FLOW_ROUNDS)
    builder.add_argument("--only", choices=["both", "log", "flow"], default="both")
    commands.add_parser("measure")
    probe = commands.add_parser("inside")
    probe.add_argument("kind", choices=["log", "flow"])
    probe.add_argument("folder", type=Path)
    probe.add_argument("--check-batch", type=int)
    args = parser.parse_args()
    if args.command == "build":
        return build(args.rounds, args.only)
    if args.command == "measure":
        return measure()
    return inside(args.kind, args.folder, args.check_batch)


if __name__ == "__main__":
    sys.exit(main())
