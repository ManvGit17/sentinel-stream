from __future__ import annotations

import pytest
from sentinel_common.logmask import mask, normalize, strip_header

BGL = (
    "1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.363779 R02-M1-N0-C:J12-U11 "
    "RAS KERNEL INFO instruction cache parity error corrected"
)
SSH = "Dec 10 06:55:46 LabSZ sshd[24200]: Invalid user webmaster from 173.234.31.186"


def test_bgl_header_is_dropped() -> None:
    assert normalize("BGL", BGL) == "RAS KERNEL INFO instruction cache parity error corrected"


def test_openssh_timestamp_and_host_are_dropped() -> None:
    assert normalize("OpenSSH", SSH) == "sshd[<NUM>]: Invalid user webmaster from <IP>"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("from 10.0.0.1 port 22", "from <IP> port <NUM>"),
        ("peer 10.0.0.1:5000.", "peer <IP>."),
        ("node R02-M1-N0-C:J12-U11 down", "node <NODE> down"),
        ("address 0x1f and deadbeef01", "address <HEX> and <HEX>"),
        ("word deadbeefcafe stays", "word deadbeefcafe stays"),
        ("core.1234 took 5ms", "core.<NUM> took <NUM>ms"),
        ("  too   many\tspaces ", "too many spaces"),
    ],
)
def test_masks(text: str, expected: str) -> None:
    assert mask(text) == expected


def test_short_bgl_line_gives_an_empty_message() -> None:
    assert strip_header("BGL", "1 2 3") == ""


def test_unknown_dataset_is_an_error() -> None:
    with pytest.raises(ValueError, match="unknown log dataset"):
        strip_header("HDFS", "x")
