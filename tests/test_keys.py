import random
import re
from collections import Counter

from confluent_kafka import murmur2
from replayer.keys import flow_id, log_key


def test_flow_id_is_deterministic_hex_and_directional() -> None:
    a = flow_id("10.0.0.1", 1234, "10.0.0.2", 80, 6)
    assert a == flow_id("10.0.0.1", 1234, "10.0.0.2", 80, 6)
    assert re.fullmatch(r"[0-9a-f]{16}", a)
    assert a != flow_id("10.0.0.2", 80, "10.0.0.1", 1234, 6)


def test_log_key_depends_on_host_and_line() -> None:
    assert re.fullmatch(r"[0-9a-f]{16}", log_key("h", "line"))
    assert log_key("h", "line") != log_key("other", "line")


def test_flow_keys_spread_evenly_over_six_partitions() -> None:
    rng = random.Random(1)  # noqa: S311

    def ip() -> str:
        return ".".join(str(rng.randrange(256)) for _ in range(4))

    counts: Counter[int] = Counter()
    for _ in range(10_000):
        key = flow_id(ip(), rng.randrange(65536), ip(), rng.randrange(65536), 6)
        counts[murmur2(key.encode(), 6)] += 1
    assert len(counts) == 6
    assert max(counts.values()) <= 1.3 * (10_000 / 6)
