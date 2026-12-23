"""Turn a replayed log line into the text the log model sees.

Training and serving must call the same `normalize`: the model only ever sees masked messages, and
the scorer's template cache is keyed by them.
"""

from __future__ import annotations

import re

_BGL_HEADER_FIELDS = 5  # unix seconds, date, node, full timestamp, node (the label is already gone)
_SSH_HEADER = re.compile(r"^[A-Z][a-z]{2}\s+\d{1,2}\s+\d\d:\d\d:\d\d\s+\S+\s+")

# Applied in this order: later rules would otherwise eat parts of earlier matches.
_MASKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?!\d|\.\d)"), "<IP>"),
    (re.compile(r"\bR\d\d-M[0-9A-F]-N[0-9A-F](?:[-:]\w+)*"), "<NODE>"),
    (re.compile(r"\b0[xX][0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{8,}\b"), "<HEX>"),
    (re.compile(r"\d+"), "<NUM>"),
)
_SPACES = re.compile(r"\s+")


def strip_header(dataset: str, line: str) -> str:
    """Drop the fields that say when and where, keeping what happened."""
    if dataset == "BGL":
        parts = line.split(None, _BGL_HEADER_FIELDS)
        return parts[_BGL_HEADER_FIELDS] if len(parts) > _BGL_HEADER_FIELDS else ""
    if dataset == "OpenSSH":
        return _SSH_HEADER.sub("", line, count=1)
    raise ValueError(f"unknown log dataset {dataset!r}")


def mask(message: str) -> str:
    """Replace variable parts with placeholders and collapse whitespace."""
    for pattern, token in _MASKS:
        message = pattern.sub(token, message)
    return _SPACES.sub(" ", message).strip()


def normalize(dataset: str, line: str) -> str:
    """`dataset` is the replayer's dataset name ("BGL" or "OpenSSH"); `line` is its `line`."""
    return mask(strip_header(dataset, line))
