from datetime import UTC, datetime
from pathlib import Path

from replayer.envelope import log_message
from replayer.sources.logs import MAX_LINE_CHARS, ReadStats, read_bgl, read_openssh
from sentinel_common.contracts import validator

# 1117838570 = 2005-06-03T22:42:50Z
BGL = """\
- 1117838000 2005.06.03 R01-M0 2005-06-03-15.33.20.000001 R01-M0 RAS KERNEL INFO before window
- 1117838570 2005.06.03 R02-M1 2005-06-03-15.42.50.000001 R02-M1 RAS KERNEL INFO parity corrected
KERNDTLB 1117838571 2005.06.03 R02-M1 2005-06-03-15.42.51.000001 R02-M1 RAS KERNEL FATAL tlb error
not a BGL line
- 1117845000 2005.06.04 R02-M1 2005-06-03-17.30.00.000001 R02-M1 RAS KERNEL INFO after window
"""
SSH = (
    "Dec 10 06:55:46 LabSZ sshd[1]: Invalid user webmaster from 10.0.0.9\n"
    "garbage\n"
    "Jan  7 06:55:46 LabSZ sshd[2]: other month\n"
    "Dec 10 06:55:47 LabSZ sshd[3]: " + "x" * 9000 + "\n"
)


def test_bgl_labels_window_and_label_removed_from_the_line(tmp_path: Path) -> None:
    path = tmp_path / "BGL.log"
    path.write_text(BGL, encoding="utf-8")
    stats = ReadStats()
    records = list(
        read_bgl(
            path,
            datetime(2005, 6, 3, 22, 40, tzinfo=UTC),
            datetime(2005, 6, 3, 23, 40, tzinfo=UTC),
            stats,
        )
    )
    assert [r.gt_label for r in records] == ["normal", "anomaly"]
    assert [r.host for r in records] == ["R02-M1", "R02-M1"]
    assert records[1].line.startswith("1117838571 ")  # the KERNDTLB label is gone
    assert stats.skipped == 1
    for record in records:
        validator("raw.logs").validate(log_message(record, "run", record.orig_ts))


def test_openssh_takes_the_given_year_and_truncates(tmp_path: Path) -> None:
    path = tmp_path / "SSH.log"
    path.write_text(SSH, encoding="utf-8")
    stats = ReadStats()
    records = list(
        read_openssh(
            path,
            datetime(2017, 12, 10, 6, tzinfo=UTC),
            datetime(2017, 12, 10, 7, tzinfo=UTC),
            2017,
            stats,
        )
    )
    assert records[0].orig_ts == datetime(2017, 12, 10, 6, 55, 46, tzinfo=UTC)
    assert records[0].host == "LabSZ"
    assert records[0].gt_label is None
    assert len(records[1].line) == MAX_LINE_CHARS
    assert (stats.truncated, stats.skipped) == (1, 1)
    for record in records:
        validator("raw.logs").validate(log_message(record, "run", record.orig_ts))
