"""Print consumer lag for every group, from inside the kafka container (`make lag`)."""

from __future__ import annotations

import sys

from scripts.topics import BOOTSTRAP, KAFKA_BIN, kafka_exec


def main() -> int:
    command = f"{KAFKA_BIN}/kafka-consumer-groups.sh --bootstrap-server {BOOTSTRAP}"
    print(kafka_exec(f"{command} --describe --all-groups"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
