"""Class map for the corrected CIC-IDS2017 labels (ADR 0009)."""

from __future__ import annotations

from replayer.sources import cic_columns as cic

BENIGN = "BENIGN"

# Class order is the order of the model's `probabilities` output.
CLASSES: tuple[str, ...] = (
    BENIGN,
    "FTP-Patator",
    "SSH-Patator",
    "DoS Hulk",
    "DoS GoldenEye",
    "DoS Slowloris",
    "DoS Slowhttptest",
    "DDoS",
    "PortScan",
    "WebAttack",
    "Botnet",
)

# Too few rows to learn: test only, counted as "attack" in the binary metrics.
RARE_CLASSES: frozenset[str] = frozenset({"Heartbleed", "Infiltration"})

# Pre-registered "zero-day" family: left out of train and val for flow-clf-holdout.
HELD_OUT: tuple[str, ...] = ("DoS Slowloris", "DoS Slowhttptest")

_RENAMED = {
    "Portscan": "PortScan",
    "Infiltration - Portscan": "PortScan",
    "Web Attack - Brute Force": "WebAttack",
    "Web Attack - XSS": "WebAttack",
    "Web Attack - SQL Injection": "WebAttack",
}


def to_class(label: str) -> str:
    """Raw label to class name. "X - Attempted" is folded into X. Unknown labels are an error."""
    base = label.removesuffix(cic.ATTEMPTED_SUFFIX)
    name = _RENAMED.get(base, base)
    if name not in CLASSES and name not in RARE_CLASSES:
        raise ValueError(f"unknown CIC-IDS2017 label {label!r}")
    return name
