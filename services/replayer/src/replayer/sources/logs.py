"""Stream Loghub BGL and OpenSSH lines for one time window. Files are read line by line."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

MAX_LINE_CHARS = 8192  # the raw.logs contract's maxLength

_MONTHS = {
    name: number
    for number, name in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1
    )
}


@dataclass(frozen=True)
class LogRecord:
    orig_ts: datetime
    host: str
    line: str
    gt_label: str | None
    dataset: str
    row_index: int  # line number in the file, part of the event id


@dataclass
class ReadStats:
    truncated: int = 0
    skipped: int = 0  # lines that do not match the dataset's format


def _lines(path: Path) -> Iterator[tuple[int, str]]:
    with path.open(encoding="utf-8", errors="replace", newline="\n") as handle:
        for number, line in enumerate(handle):
            yield number, line.rstrip("\r\n")


def _clip(line: str, stats: ReadStats) -> str:
    if len(line) <= MAX_LINE_CHARS:
        return line
    stats.truncated += 1
    return line[:MAX_LINE_CHARS]


def read_bgl(
    path: Path, start: datetime, end: datetime, stats: ReadStats | None = None
) -> Iterator[LogRecord]:
    """BGL lines: <label> <unix seconds> <date> <node> ... The file is in time order.

    The first field is the ground-truth label ("-" = normal). It is removed from `line`, so that
    a scorer reading the text cannot see the answer.
    """
    stats = stats if stats is not None else ReadStats()
    start_s, end_s = start.timestamp(), end.timestamp()
    for number, line in _lines(path):
        fields = line.split(" ", 4)
        try:
            label, seconds, host = fields[0], int(fields[1]), fields[3]
        except (IndexError, ValueError):
            stats.skipped += 1
            continue
        if seconds >= end_s:
            return
        if seconds < start_s or not host:
            continue
        yield LogRecord(
            orig_ts=datetime.fromtimestamp(seconds, UTC),
            host=host[:255],
            line=_clip(line[len(label) + 1 :], stats),
            gt_label="normal" if label == "-" else "anomaly",
            dataset="BGL",
            row_index=number,
        )


def read_openssh(
    path: Path, start: datetime, end: datetime, year: int, stats: ReadStats | None = None
) -> Iterator[LogRecord]:
    """OpenSSH syslog lines: `Dec 10 06:55:46 LabSZ sshd[24200]: ...`. No year, no labels.

    Every line gets `year`. The file is not strictly in time order, so all of it is read.
    """
    stats = stats if stats is not None else ReadStats()
    for number, line in _lines(path):
        fields = line.split(None, 4)
        try:
            hour, minute, second = fields[2].split(":")
            moment = datetime(
                year,
                _MONTHS[fields[0]],
                int(fields[1]),
                int(hour),
                int(minute),
                int(second),
                tzinfo=UTC,
            )
            host = fields[3]
        except (IndexError, KeyError, ValueError):
            stats.skipped += 1
            continue
        if start <= moment < end:
            yield LogRecord(
                orig_ts=moment,
                host=host[:255],
                line=_clip(line, stats),
                gt_label=None,
                dataset="OpenSSH",
                row_index=number,
            )
