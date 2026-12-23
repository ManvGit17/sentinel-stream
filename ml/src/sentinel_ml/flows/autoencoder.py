"""Benign-only autoencoder. Preprocessing is part of the model, so the ONNX takes raw features."""

from __future__ import annotations

import itertools
import logging
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch import nn

log = logging.getLogger("flows.ae")

HIDDEN = (64, 32, 16)


class Autoencoder(nn.Module):
    mean: torch.Tensor
    std: torch.Tensor

    def __init__(self, features: int) -> None:
        super().__init__()
        sizes = (features, *HIDDEN)
        layers: list[nn.Module] = []
        for a, b in itertools.pairwise(sizes):
            layers += [nn.Linear(a, b), nn.ReLU()]
        back = sizes[::-1]
        for a, b in itertools.pairwise(back):
            layers += [nn.Linear(a, b), nn.ReLU()]
        self.net = nn.Sequential(*layers[:-1])  # no ReLU after the output layer
        self.register_buffer("mean", torch.zeros(features))
        self.register_buffer("std", torch.ones(features))

    @staticmethod
    def squash(x: torch.Tensor) -> torch.Tensor:
        """NaN to 0, then sign(x) * log1p(|x|)."""
        x = torch.nan_to_num(x, nan=0.0)
        squashed: torch.Tensor = torch.sign(x) * torch.log1p(torch.abs(x))
        return squashed

    def fit_scaler(self, x: torch.Tensor) -> None:
        total = torch.zeros(x.shape[1], dtype=torch.float64)
        squares = torch.zeros(x.shape[1], dtype=torch.float64)
        for chunk in torch.split(x, 65536):
            values = self.squash(chunk).double()
            total += values.sum(0)
            squares += (values * values).sum(0)
        mean = total / len(x)
        std = (squares / len(x) - mean * mean).clamp(min=0).sqrt()
        self.mean.copy_(mean.float())
        self.std.copy_(torch.where(std > 1e-6, std, torch.ones_like(std)).float())

    def standardise(self, x: torch.Tensor) -> torch.Tensor:
        scaled: torch.Tensor = (self.squash(x) - self.mean) / self.std
        return scaled

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        """Per-row reconstruction MSE in standardised space."""
        scaled = self.standardise(features)
        error: torch.Tensor = ((self.net(scaled) - scaled) ** 2).mean(dim=1)
        return error


@torch.no_grad()
def errors(model: Autoencoder, x: np.ndarray[Any, Any], batch: int = 8192) -> np.ndarray[Any, Any]:
    model.eval()
    parts = [model(torch.from_numpy(x[i : i + batch])) for i in range(0, len(x), batch)]
    return np.asarray(torch.cat(parts).numpy())


def _latest(work: Path) -> Path | None:
    found = sorted(work.glob("ae_epoch_*.pt"), key=lambda p: int(p.stem.rsplit("_", 1)[1]))
    return found[-1] if found else None


def train(
    x_train: np.ndarray[Any, Any],
    x_val: np.ndarray[Any, Any],
    work: Path,
    *,
    seed: int,
    max_epochs: int = 30,
    patience: int = 3,
    batch: int = 1024,
) -> tuple[Autoencoder, dict[str, Any]]:
    """Adam on benign train rows, early stopping on benign val MSE, a checkpoint every epoch."""
    torch.manual_seed(seed)
    data = torch.from_numpy(x_train)
    model = Autoencoder(data.shape[1])
    model.fit_scaler(data)
    optimiser = torch.optim.Adam(model.parameters(), lr=1e-3)
    state: dict[str, Any] = {"epoch": 0, "best": float("inf"), "bad": 0, "history": []}
    best_weights = {k: v.clone() for k, v in model.state_dict().items()}

    checkpoint = _latest(work)
    if checkpoint is not None:
        saved = torch.load(checkpoint, weights_only=True)
        model.load_state_dict(saved["model"])
        optimiser.load_state_dict(saved["optimiser"])
        state, best_weights = saved["state"], saved["best_weights"]
        log.info("resuming after epoch %d from %s", state["epoch"], checkpoint.name)

    while state["epoch"] < max_epochs and state["bad"] < patience:
        epoch = state["epoch"] + 1
        model.train()
        # Seeded per epoch, so a resumed run shuffles the same way.
        order = torch.randperm(len(data), generator=torch.Generator().manual_seed(seed + epoch))
        for index in torch.split(order, batch):
            optimiser.zero_grad()
            loss = model(data[index]).mean()
            loss.backward()
            optimiser.step()
        val = float(errors(model, x_val).mean())
        improved = val < state["best"]
        state["best"] = min(state["best"], val)
        state["bad"] = 0 if improved else state["bad"] + 1
        state["epoch"] = epoch
        state["history"].append(val)
        if improved:
            best_weights = {k: v.clone() for k, v in model.state_dict().items()}
        log.info("epoch %d: benign val MSE %.6f", epoch, val)
        torch.save(
            {
                "model": model.state_dict(),
                "optimiser": optimiser.state_dict(),
                "state": state,
                "best_weights": best_weights,
            },
            work / f"ae_epoch_{epoch}.pt",
        )
        for old in work.glob("ae_epoch_*.pt"):
            if int(old.stem.rsplit("_", 1)[1]) < epoch - 1:
                old.unlink()

    model.load_state_dict(best_weights)
    model.eval()
    return model, {"epochs": state["epoch"], "best_val_mse": state["best"]}


def export_onnx(model: Autoencoder, features: int, path: Path) -> None:
    model.eval()
    torch.onnx.export(
        model,
        (torch.zeros(2, features),),
        str(path),
        input_names=["features"],
        output_names=["recon_error"],
        dynamic_shapes={"features": {0: torch.export.Dim("batch")}},
        opset_version=18,
        dynamo=True,
        external_data=False,
    )
