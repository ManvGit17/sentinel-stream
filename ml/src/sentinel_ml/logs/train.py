"""Fine-tune DistilBERT on unique log messages, export fp32 and int8 ONNX, check and bundle.

python -m sentinel_ml.logs.train    # DATA_DIR, OUT_DIR, DRY_RUN from the environment
"""

from __future__ import annotations

import logging
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import torch
from onnxruntime.quantization import QuantType, quantize_dynamic
from sklearn.metrics import f1_score
from torch import nn
from transformers import (
    AutoTokenizer,
    DataCollatorWithPadding,
    DistilBertConfig,
    DistilBertForSequenceClassification,
    EarlyStoppingCallback,
    Trainer,
    TrainingArguments,
)
from transformers.trainer_utils import get_last_checkpoint

from sentinel_ml import bundle, config
from sentinel_ml.export import parity
from sentinel_ml.logs import prepare, scoring
from sentinel_ml.stages import Stages, read_json, write_json

log = logging.getLogger("logs.train")

Array = np.ndarray[Any, Any]

LEARNING_RATE = 5e-5
EPOCHS = 3
BATCH = 64
WEIGHT_DECAY = 0.01
WARMUP_RATIO = 0.1
PARITY_ROWS = 512
INT8_MIN_AGREEMENT = 0.99
INT8_MAX_F1_GAP = 0.01
FP32_ATOL = 1e-4


class Messages(torch.utils.data.Dataset[dict[str, Any]]):
    def __init__(self, ids: list[list[int]], labels: list[int]) -> None:
        self.ids = ids
        self.labels = labels

    def __len__(self) -> int:
        return len(self.ids)

    def __getitem__(self, index: int) -> dict[str, Any]:
        return {"input_ids": self.ids[index], "labels": self.labels[index]}


class WeightedTrainer(Trainer):
    """Class-weighted cross-entropy."""

    def __init__(self, *args: Any, class_weights: torch.Tensor, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.class_weights = class_weights

    def compute_loss(
        self,
        model: nn.Module,
        inputs: dict[str, Any],
        return_outputs: bool = False,
        num_items_in_batch: Any = None,
    ) -> Any:
        labels = inputs["labels"]
        outputs = model(input_ids=inputs["input_ids"], attention_mask=inputs["attention_mask"])
        loss = nn.functional.cross_entropy(
            outputs.logits, labels, weight=self.class_weights.to(outputs.logits.device)
        )
        return (loss, outputs) if return_outputs else loss


class Logits(nn.Module):
    """The exported graph: token ids in, logits out."""

    def __init__(self, model: nn.Module) -> None:
        super().__init__()
        self.model = model

    def forward(self, input_ids: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
        logits: torch.Tensor = self.model(input_ids=input_ids, attention_mask=attention_mask).logits
        return logits


def tokenize(tokenizer: Any, messages: list[str], max_length: int) -> list[list[int]]:
    encoded = tokenizer(messages, truncation=True, max_length=max_length)["input_ids"]
    return list(encoded)


def batch_inputs(tokenizer: Any, messages: list[str], max_length: int) -> dict[str, Array]:
    """Right-padded int64 arrays, the ONNX inputs."""
    encoded = tokenizer(
        messages, truncation=True, max_length=max_length, padding=True, return_tensors="np"
    )
    return {
        "input_ids": encoded["input_ids"].astype(np.int64),
        "attention_mask": encoded["attention_mask"].astype(np.int64),
    }


def onnx_logits(path: Path, tokenizer: Any, messages: list[str], max_length: int) -> Array:
    size = scoring.BATCH_ROWS
    batches = [
        batch_inputs(tokenizer, messages[i : i + size], max_length)
        for i in range(0, len(messages), size)
    ]
    return parity.run_onnx_batches(path, batches, "logits")


@torch.no_grad()
def native_logits(model: nn.Module, tokenizer: Any, messages: list[str], max_length: int) -> Array:
    device = next(model.parameters()).device
    parts = []
    for start in range(0, len(messages), scoring.BATCH_ROWS):
        inputs = batch_inputs(tokenizer, messages[start : start + scoring.BATCH_ROWS], max_length)
        tensors = {k: torch.from_numpy(v).to(device) for k, v in inputs.items()}
        parts.append(model(**tensors).logits.float().cpu().numpy())
    return np.concatenate(parts)


def weighted_f1(labels: Array, logits: Array, counts: Array) -> float:
    return float(f1_score(labels, logits.argmax(1), sample_weight=counts, zero_division=0))


def build_model(tokenizer: Any, dry: bool) -> DistilBertForSequenceClassification:
    if dry:  # tiny random model: the base weights are not downloaded
        tiny = DistilBertConfig(
            vocab_size=len(tokenizer), dim=32, n_layers=2, n_heads=2, hidden_dim=64
        )
        tiny._attn_implementation = "eager"
        return DistilBertForSequenceClassification(tiny)
    return DistilBertForSequenceClassification.from_pretrained(
        prepare.BASE_MODEL,
        revision=prepare.BASE_REVISION,
        num_labels=2,
        attn_implementation="eager",
    )


def run(data: Path, out: Path, dry: bool) -> Stages:
    stats = read_json(data / "logs_stats.json")
    if stats["dry_run"] and not dry:
        raise SystemExit(f"{data} holds dry-run data; run `make ml-prepare` without DRY_RUN")
    if not dry and not torch.cuda.is_available():
        raise SystemExit("a full fine-tune needs a GPU; set DRY_RUN=1 to test on a CPU")
    max_length: int = stats["max_length"]
    work = out / "_work" / "logs"
    stages = Stages(work, {"dry_run": dry, "data": bundle.sha256(data / "logs_stats.json")})
    frames = {name: pl.read_parquet(data / f"{name}.parquet") for name in prepare.SPLITS}
    train, val, test = (frames[name] for name in prepare.SPLITS)
    unseen = scoring.unseen_mask(train, test)
    if dry:
        train = scoring.dry_rows(train, scoring.DRY_MESSAGES)
        val = scoring.dry_rows(val, scoring.DRY_MESSAGES)
        test, unseen = scoring.dry_test(test, unseen)
    tokenizer = AutoTokenizer.from_pretrained(prepare.BASE_MODEL, revision=prepare.BASE_REVISION)

    best = work / "best"
    onnx_fp32 = work / "model_fp32.onnx"
    onnx_int8 = work / "model_int8.onnx"

    def dataset(frame: pl.DataFrame) -> Messages:
        ids = tokenize(tokenizer, frame["message"].to_list(), max_length)
        return Messages(ids, frame["label"].to_list())

    def load_best() -> DistilBertForSequenceClassification:
        model = DistilBertForSequenceClassification.from_pretrained(
            best, attn_implementation="eager"
        )
        model.train(False)
        return model

    def finetune() -> None:
        torch.manual_seed(config.SEED)
        sizes = np.bincount(train["label"].to_numpy(), minlength=2)
        weights = torch.tensor(len(train) / (2 * np.maximum(sizes, 1)), dtype=torch.float32)
        val_labels, val_counts = val["label"].to_numpy(), val["count"].to_numpy()

        def compute_metrics(prediction: Any) -> dict[str, float]:
            return {"f1": weighted_f1(val_labels, prediction.predictions, val_counts)}

        checkpoints = work / "checkpoints"
        steps = -(-len(train) // BATCH) * (1 if dry else EPOCHS)
        arguments = TrainingArguments(
            output_dir=str(checkpoints),
            learning_rate=LEARNING_RATE,
            num_train_epochs=1 if dry else EPOCHS,
            per_device_train_batch_size=BATCH,
            per_device_eval_batch_size=256,
            weight_decay=WEIGHT_DECAY,
            warmup_steps=int(steps * WARMUP_RATIO),
            fp16=torch.cuda.is_available(),
            seed=config.SEED,
            eval_strategy="epoch",
            save_strategy="epoch",
            save_total_limit=2,
            load_best_model_at_end=True,
            metric_for_best_model="f1",
            greater_is_better=True,
            logging_strategy="epoch",
            report_to=[],
        )
        trainer = WeightedTrainer(
            model=build_model(tokenizer, dry),
            args=arguments,
            train_dataset=dataset(train),
            eval_dataset=dataset(val),
            data_collator=DataCollatorWithPadding(tokenizer),
            compute_metrics=compute_metrics,
            callbacks=[EarlyStoppingCallback(early_stopping_patience=1)],
            class_weights=weights,
        )
        last = None
        if checkpoints.is_dir():
            last = get_last_checkpoint(str(checkpoints))  # type: ignore[no-untyped-call]
        trainer.train(resume_from_checkpoint=last)
        shutil.rmtree(best, ignore_errors=True)
        trainer.save_model(str(best))
        write_json(
            work / "finetune.json",
            {
                "epochs": trainer.state.epoch,
                "best_val_f1": trainer.state.best_metric,
                "history": trainer.state.log_history,
                "max_length": max_length,
            },
        )

    def export_fp32() -> None:
        wrapper = Logits(load_best()).eval()
        example = batch_inputs(tokenizer, ["a b c", "a"], max_length)
        batch, sequence = torch.export.Dim("batch"), torch.export.Dim("sequence", max=512)
        torch.onnx.export(
            wrapper,
            (torch.from_numpy(example["input_ids"]), torch.from_numpy(example["attention_mask"])),
            str(onnx_fp32),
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
        write_json(work / "export.json", {"exporter": "dynamo", "opset": 18})

    def quantize() -> None:
        quantize_dynamic(onnx_fp32, onnx_int8, weight_type=QuantType.QInt8, per_channel=False)

    def check() -> None:
        messages = val["message"].to_list()
        labels, counts = val["label"].to_numpy(), val["count"].to_numpy()
        sample = messages[:PARITY_ROWS]
        model = load_best()
        inputs = batch_inputs(tokenizer, sample, max_length)
        size = scoring.BATCH_ROWS
        with torch.no_grad():
            expected = np.concatenate(
                [
                    model(**{k: torch.from_numpy(v[i : i + size]) for k, v in inputs.items()})
                    .logits.float()
                    .numpy()
                    for i in range(0, len(sample), size)
                ]
            )
        exported = parity.run_onnx(onnx_fp32, inputs, "logits", size)
        fp32 = parity.compare(expected, exported, FP32_ATOL)

        fp32_logits = onnx_logits(onnx_fp32, tokenizer, messages, max_length)
        int8_logits = onnx_logits(onnx_int8, tokenizer, messages, max_length)
        agreement = float((fp32_logits.argmax(1) == int8_logits.argmax(1)).mean())
        f1_fp32 = weighted_f1(labels, fp32_logits, counts)
        f1_int8 = weighted_f1(labels, int8_logits, counts)
        int8 = {
            "messages": len(messages),
            "prediction_agreement": agreement,
            "val_f1_fp32": f1_fp32,
            "val_f1_int8": f1_int8,
            "passed": agreement >= INT8_MIN_AGREEMENT and abs(f1_fp32 - f1_int8) <= INT8_MAX_F1_GAP,
        }
        result = {"fp32": fp32.to_dict(), "int8": int8, "passed": fp32.passed and int8["passed"]}
        write_json(work / "parity.json", result)
        arrays: dict[str, Any] = {"logits": expected, **inputs}
        np.savez_compressed(work / "parity_sample.npz", **arrays)
        log.info("parity: %s", result)
        if not result["passed"]:
            raise SystemExit(f"ONNX parity failed: {result}")

    def make_bundle() -> None:
        messages = test["message"].to_list()
        results = {}
        native = load_best().to("cuda" if torch.cuda.is_available() else "cpu")
        for name, logits in (
            ("fp32_native", native_logits(native, tokenizer, messages, max_length)),
            ("int8", onnx_logits(onnx_int8, tokenizer, messages, max_length)),
        ):
            score = scoring.anomaly_probability(logits)
            results[name] = scoring.evaluate(test, score, logits.argmax(1), unseen)
        folder = out / "log-clf"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        shutil.copyfile(onnx_fp32, folder / "model_fp32.onnx")
        shutil.copyfile(onnx_int8, folder / "model_int8.onnx")
        for name in ("parity.json", "parity_sample.npz"):
            shutil.copyfile(work / name, folder / name)
        tokenizer.save_pretrained(work / "tokenizer")
        shutil.copyfile(work / "tokenizer" / "tokenizer.json", folder / "tokenizer.json")
        write_json(
            folder / "preprocess.json",
            {
                "normalizer": "sentinel_common.logmask.normalize",
                "max_length": max_length,
                "pad_token_id": tokenizer.pad_token_id,
                "labels": ["normal", "anomaly"],
                "base_model": prepare.BASE_MODEL,
                "base_revision": prepare.BASE_REVISION,
            },
        )
        write_json(
            folder / "metrics.json",
            {
                "training": read_json(work / "finetune.json"),
                "export": read_json(work / "export.json"),
                "test": results,
            },
        )
        write_json(folder / "data_stats.json", stats)
        write_json(folder / "env.json", bundle.env_versions())
        bundle.write_manifest(folder, "log-clf", dry)

    stages.run("finetune", finetune)
    stages.run("export_fp32", export_fp32)
    stages.run("quantize", quantize)
    stages.run("parity", check)
    stages.run("bundle", make_bundle)
    return stages


def main() -> int:
    config.setup_logging()
    config.set_seeds()
    stages = run(config.data_dir() / "logs", config.out_dir(), config.dry_run())
    log.info(stages.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
